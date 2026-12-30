"""Asynchronous MySQL/SQLite -> Elasticsearch product sync.

Reliability chain: product writes fire triggers into product_sync_outbox inside
the SAME transaction; a relay publishes drained ids to a durable RabbitMQ queue
with publisher confirms and only then deletes outbox rows; a consumer re-reads
current rows and bulk-writes ES, acking after success. Invalid payloads are
copied to a durable quarantine queue before acking the original. A periodic
reconcile checks totals and walks product IDs and versions in bounded batches.
Drift is repaired by rebuilding the index behind an atomic alias swap.
"""
import asyncio
import hashlib
import json
import logging
import os
import random
import secrets
import stat
import time
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from itertools import zip_longest

from app.config import ROOT
from app.json_utils import unique_object
from app.search import document, index_alias, index_body, sync_queue

LOGGER = logging.getLogger(__name__)
RELAY_BATCH = 1000
BULK_BATCH = 1000
PUBLISH_TIMEOUT_SECONDS = 5
# Elasticsearch refreshes the product index on a one-second cadence by default.
# Wait through one refresh before treating the same observed drift as persistent.
RECONCILE_CONFIRM_DELAY = 1.0
REINDEX_LOCK_DIR = ROOT / '.local' / 'search-reindex-locks'


def invalid_queue_name(queue_name):
    return f'{queue_name}.invalid'


def settings():
    interval = float(os.getenv('SEARCH_SYNC_SECONDS', '2'))
    reconcile = float(os.getenv('SEARCH_RECONCILE_SECONDS', '300'))
    if not 0 < interval <= 60 or not 0 < reconcile <= 86400:
        raise ValueError('SEARCH_SYNC_SECONDS/SEARCH_RECONCILE_SECONDS配置无效')
    return interval, reconcile


async def params_for_rows(rows, path):
    """Index parameters consistent with each SQL row, repairing MongoDB drift."""
    from app import mongodb
    return await mongodb.read_many_params(rows, path)


async def fetch_documents(connection, product_ids):
    """Current DB state wins: existing rows upsert, vanished rows delete."""
    if not product_ids:
        return [], []
    placeholders = ','.join('?' for _ in product_ids)
    rows = (await connection.execute(
        f'SELECT * FROM products WHERE id IN ({placeholders})', tuple(product_ids))).fetchall()
    found = {row['id'] for row in rows}
    params = await params_for_rows(rows, getattr(connection, 'path', None))
    return [document(row, params[row['id']]) for row in rows], [i for i in product_ids if i not in found]


async def bulk_apply(es, alias, documents, deletes, *, require_alias=False):
    operations = []
    expected = []
    for doc in documents:
        operations.append({'index': {'_index': alias, '_id': doc['id']}})
        operations.append(doc)
        expected.append(('index', str(doc['id'])))
    for product_id in deletes:
        operations.append({'delete': {'_index': alias, '_id': product_id}})
        expected.append(('delete', str(product_id)))
    if not operations:
        return
    response = await es.bulk(operations=operations, require_alias=require_alias)
    items = response.get('items')
    if response.get('errors') is not False or not isinstance(items, list) or len(items) != len(expected):
        raise RuntimeError('ES批量写入失败或结果不完整')
    for (action, product_id), item in zip(expected, items):
        result = item.get(action) if isinstance(item, dict) and len(item) == 1 else None
        if not isinstance(result, dict) or result.get('_id') != product_id or 'error' in result:
            raise RuntimeError('ES批量写入结果与请求不符')
        status = result.get('status')
        # A redelivered delete may already have removed the document.
        if action == 'delete' and status == 404 and result.get('result') == 'not_found':
            continue
        if status != 200 and not (action == 'index' and status == 201):
            raise RuntimeError('ES批量写入未确认成功')


async def publish_confirmed(channel, queue_name, body):
    import aio_pika
    from pamqp.commands import Basic
    confirmation = await channel.default_exchange.publish(
        aio_pika.Message(body, delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
        routing_key=queue_name, mandatory=True, timeout=PUBLISH_TIMEOUT_SECONDS)
    if not isinstance(confirmation, Basic.Ack):
        raise RuntimeError('商品同步消息未获得发布确认，保留待同步事件')


async def relay_once(database, channel, queue_name):
    async with database.connection() as connection:
        rows = (await connection.execute(
            'SELECT seq,product_id FROM product_sync_outbox ORDER BY seq LIMIT ?', (RELAY_BATCH,))).fetchall()
        if not rows:
            return 0
        # One message per drained batch; the consumer re-reads current state, so
        # coalescing repeated edits of one product is safe and order-free.
        product_ids = list(dict.fromkeys(row['product_id'] for row in rows))
        await publish_confirmed(channel, queue_name, json.dumps({'product_ids': product_ids}).encode())
        # AUTO_INCREMENT allocation order is not commit order: an earlier seq
        # may commit while publish is in flight. Delete only the rows sent.
        sequences = tuple(row['seq'] for row in rows)
        placeholders = ','.join('?' for _ in sequences)
        await connection.execute(f'DELETE FROM product_sync_outbox WHERE seq IN ({placeholders})', sequences)
        return len(rows)


class InvalidSyncMessage(ValueError):
    """Permanent wire format error, detected before accessing SQL or ES."""


def _reject_json_constant(value):
    raise ValueError('JSON 数值无效')


def parse_product_ids(body):
    try:
        payload = json.loads(body.decode('utf-8'), parse_constant=_reject_json_constant,
                             object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise InvalidSyncMessage('商品同步消息 JSON 无效') from None
    product_ids = payload.get('product_ids') if isinstance(payload, dict) else None
    if not isinstance(product_ids, list) or not product_ids:
        raise InvalidSyncMessage('商品编号列表无效')
    if any(type(product_id) is not int or not 1 <= product_id < 2**63 for product_id in product_ids):
        raise InvalidSyncMessage('商品编号无效')
    return list(dict.fromkeys(product_ids))


async def consume_once(message, database, es, alias, *, channel=None, invalid_queue=None):
    try:
        product_ids = parse_product_ids(message.body)
    except InvalidSyncMessage as error:
        if channel is None or not invalid_queue:
            raise
        await publish_confirmed(channel, invalid_queue, message.body)
        LOGGER.warning('商品同步消息已隔离 queue=%s reason=%s', invalid_queue, error)
        return

    # Read SQL only after any active rebuild has published its new target.
    async with wait_for_reindex_lock(alias):
        # A queued batch can predate the current SQL placeholder budget.
        for offset in range(0, len(product_ids), RELAY_BATCH):
            batch = product_ids[offset:offset + RELAY_BATCH]
            async with database.connection() as connection:
                documents, deletes = await fetch_documents(connection, batch)
            # Auto-creating a concrete index here would block the next alias swap.
            await bulk_apply(es, alias, documents, deletes, require_alias=True)


async def consumer_loop(queue, database, es, alias, health=None, *, channel=None, invalid_queue=None):
    async with queue.iterator() as messages:
        async for message in messages:
            try:
                await consume_once(message, database, es, alias, channel=channel, invalid_queue=invalid_queue)
            except Exception:
                if health is not None:
                    health.failure('search_consumer')
                LOGGER.warning('商品同步消费失败，消息将重新入队')
                await asyncio.sleep(1)
                await message.nack(requeue=True)
            else:
                await message.ack()
                if health is not None:
                    health.success('search_consumer')


async def iter_product_documents(database, batch=BULK_BATCH):
    last_id = 0
    while True:
        async with database.connection() as connection:
            rows = (await connection.execute(
                'SELECT * FROM products WHERE id>? ORDER BY id LIMIT ?', (last_id, batch))).fetchall()
            path = getattr(connection, 'path', None)
        if not rows:
            return
        params = await params_for_rows(rows, path)
        for row in rows:
            yield document(row, params[row['id']])
        last_id = rows[-1]['id']


class ReindexInProgress(RuntimeError):
    """Another local index operation owns the alias lock."""


@contextmanager
def reindex_lock(alias):
    """Serialize local writers sharing this checkout. Never unlink a lock inode."""
    import fcntl
    filename = hashlib.sha256(alias.encode()).hexdigest() + '.lock'
    REINDEX_LOCK_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as stack:
        directory = os.open(REINDEX_LOCK_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        descriptor = os.open(filename, flags, 0o600, dir_fd=directory)
        stack.callback(os.close, descriptor)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError('搜索索引重建锁必须是普通文件')
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReindexInProgress(f'搜索索引正在同步、对账或重建：{alias}') from None
        yield


@asynccontextmanager
async def wait_for_reindex_lock(alias):
    """Retry contention without blocking the worker's event loop."""
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(reindex_lock(alias))
                break
            except ReindexInProgress:
                await asyncio.sleep(0.2)
        yield


async def full_reindex(database, es, alias):
    with reindex_lock(alias):
        return await _reindex_locked(database, es, alias)


async def _reindex_locked(database, es, alias):
    """Build a fresh index, then swap the alias atomically and drop old indices."""
    target = f'{alias}-{secrets.token_hex(6)}'
    await es.indices.create(index=target, **index_body())
    swap_started = False
    try:
        documents = []
        async for doc in iter_product_documents(database):
            documents.append(doc)
            if len(documents) >= BULK_BATCH:
                await bulk_apply(es, target, documents, [])
                documents = []
        if documents:
            await bulk_apply(es, target, documents, [])
        refresh = await es.indices.refresh(index=target)
        shards = refresh.get('_shards', {})
        total = shards.get('total')
        if type(total) is not int or total < 1 or shards.get('successful') != total or shards.get('failed') != 0:
            raise RuntimeError('ES重建索引分片刷新不完整')
        previous = []
        if await es.indices.exists_alias(name=alias):
            previous = list((await es.indices.get_alias(name=alias)).keys())
        actions = [{'add': {'index': target, 'alias': alias}}]
        actions += [{'remove': {'index': old, 'alias': alias}} for old in previous]
        # After submission a timeout/cancellation cannot prove the alias did
        # not move. Keep the target rather than risk deleting the live index.
        swap_started = True
        response = await es.indices.update_aliases(actions=actions)
        if response.get('acknowledged') is not True or response.get('errors', False) is not False:
            raise RuntimeError('搜索索引别名切换结果未确认，保留新索引以供核对')
    except BaseException:
        if not swap_started:
            with suppress(Exception):
                await es.indices.delete(index=target)
        raise
    for old in previous:
        try:
            await es.indices.delete(index=old)
        except Exception as error:
            LOGGER.warning('搜索索引已切换，旧索引清理失败 index=%s error_type=%s', old, type(error).__name__)
    LOGGER.info('商品搜索索引重建完成：%s', target)
    return target


async def _search_for_reconciliation(es, alias, **options):
    response = await es.search(index=alias, allow_partial_search_results=False, **options)
    if (response.get('timed_out') is not False or response.get('terminated_early')
            or response.get('_shards', {}).get('failed') != 0):
        raise RuntimeError('商品搜索对账结果不完整')
    return response


async def _compare_totals(database, es, alias):
    async with database.connection() as connection:
        row = (await connection.execute(
            'SELECT COUNT(*) AS total,COALESCE(SUM(version),0) AS checksum,'
            'COALESCE(MAX(id),0) AS upper_id FROM products')).fetchone()
    response = await _search_for_reconciliation(
        es, alias, size=0, aggs={'checksum': {'sum': {'field': 'version'}}}, track_total_hits=True)
    total = response['hits']['total']
    if total['relation'] != 'eq':
        raise RuntimeError('商品搜索对账总数不精确')
    # Unrelated edits applied on both sides must not reset a pending discrepancy.
    count_gap = row['total'] - total['value']
    # ES sums use doubles. Above the exact integer range rely on the per-ID pass.
    checksum = response['aggregations']['checksum']['value']
    version_gap = int(row['checksum']) - checksum if row['checksum'] < 2**53 else 0
    if count_gap or version_gap:
        return ('totals', count_gap, version_gap), None
    return None, row['upper_id']


async def _compare_versions(database, es, alias, after_id, upper_id):
    """Return the first differing pair or the next SQL cursor. Fetch only numeric doc values."""
    async with database.connection() as connection:
        rows = (await connection.execute(
            'SELECT id,version FROM products WHERE id>? AND id<=? ORDER BY id LIMIT ?',
            (after_id, upper_id, BULK_BATCH))).fetchall()
    response = await _search_for_reconciliation(
        es, alias, query={'range': {'id': {'gt': after_id, 'lte': upper_id}}},
        sort=[{'id': 'asc'}], size=BULK_BATCH,
        source=False, docvalue_fields=[{'field': 'id'}, {'field': 'version'}], track_total_hits=False)
    hits = response['hits']['hits']
    for row, hit in zip_longest(rows, hits):
        expected = (str(row['id']), [row['id']], [row['version']]) if row is not None else None
        actual = None
        if hit is not None:
            fields = hit.get('fields', {})
            actual = (hit['_id'], fields.get('id'), fields.get('version'))
        if expected != actual:
            return ('versions', expected, actual), None
    next_id = rows[-1]['id'] if len(rows) == BULK_BATCH and rows[-1]['id'] < upper_id else None
    return None, next_id


class _Reconciler:
    """Keep one scan cursor per worker, including across global checks."""

    def __init__(self, database, es, alias):
        self.database, self.es, self.alias = database, es, alias
        self.after_id = None
        self.upper_id = None
        self.pending_drift = None
        self.recheck_at = 0

    @property
    def in_progress(self):
        return self.after_id is not None or self.pending_drift is not None

    async def _check(self, check_totals):
        upper_id = self.upper_id
        if check_totals or upper_id is None or (self.pending_drift and self.pending_drift[0] == 'totals'):
            drift, max_id = await _compare_totals(self.database, self.es, self.alias)
            if drift:
                return drift
            # New products above this pass's high-water mark belong to the next pass.
            if upper_id is None:
                upper_id = max_id
        drift, next_id = await _compare_versions(self.database, self.es, self.alias, self.after_id or 0, upper_id)
        if not drift:
            self.after_id = next_id
        self.upper_id = upper_id if drift or next_id is not None else None
        return drift

    async def step(self, *, check_totals=True, defer_rebuild=False):
        # Recheck after acquiring the swap lock. Never advance a failed page.
        async with wait_for_reindex_lock(self.alias):
            if await self.es.indices.exists_alias(name=self.alias):
                drift = await self._check(check_totals)
                # Allow the consumer and the ES refresh cycle to catch up between ticks.
                if drift is None or (defer_rebuild and self.pending_drift != drift):
                    self.pending_drift = drift
                    self.recheck_at = time.monotonic() + RECONCILE_CONFIRM_DELAY if drift else 0
                    return False
                LOGGER.warning('商品搜索索引与数据库不一致，触发重建 alias=%s reason=%s', self.alias, drift[0])
            # A missing alias must be created before starting the consumer.
            await _reindex_locked(self.database, self.es, self.alias)
            self.after_id = None
            self.upper_id = None
            self.pending_drift = None
            self.recheck_at = 0
            return True


async def reconcile_once(database, es, alias):
    """Complete one pass, releasing the alias lock between pages."""
    scan = _Reconciler(database, es, alias)
    rebuilt = await scan.step()
    while scan.in_progress:
        rebuilt = await scan.step(check_totals=False)
    return rebuilt


async def run_search_sync(database, should_stop=lambda: False, health=None):
    """Long-running worker; safe to cancel. Retries setup while ES/MQ are down."""
    import aio_pika
    from elasticsearch import AsyncElasticsearch
    url = os.environ['ELASTICSEARCH_URL'].strip()
    broker = os.environ['RABBITMQ_URL'].strip()
    alias, queue_name = index_alias(database.path), sync_queue(database.path)
    invalid_queue = invalid_queue_name(queue_name)
    interval, reconcile_interval = settings()
    retry_delay = interval
    while not should_stop():
        es = AsyncElasticsearch(url, request_timeout=30, max_retries=1, retry_on_timeout=True)
        connection = None
        try:
            connection = await aio_pika.connect_robust(broker, timeout=5)
            channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
            await channel.set_qos(prefetch_count=1)
            queue = await channel.declare_queue(queue_name, durable=True)
            await channel.declare_queue(invalid_queue, durable=True)
            scan = _Reconciler(database, es, alias)
            await scan.step(defer_rebuild=True)
            retry_delay = interval
            if health is not None:
                health.success('search_consumer')
            consumer = asyncio.create_task(consumer_loop(
                queue, database, es, alias, health=health, channel=channel, invalid_queue=invalid_queue))
            last_reconcile = None
            try:
                while not should_stop():
                    if consumer.done():
                        # An exhausted iterator or a cancelled child also needs a new subscription.
                        if health is not None:
                            health.failure('search_consumer')
                        raise RuntimeError('商品同步消费者意外退出')
                    try:
                        relayed = await relay_once(database, channel, queue_name)
                        now = time.monotonic()
                        if last_reconcile is None:
                            # Startup already checked a page. Give the first delivery a
                            # refresh cycle even if the relay itself was slow.
                            last_reconcile = now
                            if scan.pending_drift:
                                scan.recheck_at = now + RECONCILE_CONFIRM_DELAY
                        elif now >= scan.recheck_at:
                            due = now - last_reconcile >= reconcile_interval
                            if due or scan.in_progress:
                                await scan.step(check_totals=due, defer_rebuild=True)
                            if due:
                                last_reconcile = time.monotonic()
                        if health is not None:
                            health.success('search_sync', relayed=relayed)
                            # An idle consumer is healthy; preserve actual consume failures.
                            if not consumer.done() and not health.workers['search_consumer']['consecutive_failures']:
                                health.success('search_consumer')
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        if health is not None:
                            health.failure('search_sync')
                        LOGGER.warning('商品同步中继暂时失败，将在下一轮重试')
                    await asyncio.sleep(interval)
            finally:
                consumer.cancel()
                # Collect child cancellation as a result, while preserving cancellation of this worker.
                cleanup = asyncio.gather(consumer, return_exceptions=True)
                with suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(cleanup), timeout=5)
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            if health is not None:
                health.failure('search_sync')
            delay = min(60, retry_delay * random.uniform(0.8, 1.2))
            LOGGER.warning('Elasticsearch/RabbitMQ连接失败，稍后重试')
        finally:
            if connection is not None:
                with suppress(Exception, TimeoutError):
                    await asyncio.wait_for(connection.close(), timeout=5)
            with suppress(Exception, TimeoutError):
                await asyncio.wait_for(es.close(), timeout=5)
        await asyncio.sleep(delay)
        retry_delay = min(60, retry_delay * 2)


@contextmanager
def legacy_search_sync_worker(database):
    """Dedicated thread with one persistent loop for the legacy WSGI server."""
    import threading
    from app.async_contract import SyncDatabaseAdapter
    database = SyncDatabaseAdapter(database)
    stopped = threading.Event()

    def work():
        async def runner():
            # Use a single shutdown signal. A second cancellation during the
            # worker's finally block can interrupt the broker and ES close calls.
            task = asyncio.create_task(run_search_sync(database))
            while not stopped.is_set():
                await asyncio.sleep(0.5)
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        try:
            asyncio.run(runner())
        except Exception:
            LOGGER.exception('商品搜索同步线程异常退出')

    worker = threading.Thread(target=work, name='search-sync', daemon=True)
    worker.start()
    try:
        yield
    finally:
        stopped.set()
        worker.join(timeout=30)
