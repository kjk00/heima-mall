"""真实 Elasticsearch + RabbitMQ 集成测试（独立临时SQLite，结束清理索引与队列）。

运行：SEARCH_INTEGRATION_TESTS=1 python -m unittest tests.test_search_integration -v
默认跳过；需要本地 ES(9200) 与 RabbitMQ(5672)，可用 ELASTICSEARCH_URL/RABBITMQ_URL 覆盖。
"""
import asyncio
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from tests import SEARCH_SERVICE_ENVIRONMENT
from tests.search_resources import drop_sync_resources

ENABLED = os.getenv('SEARCH_INTEGRATION_TESTS') == '1'


def search_integration_environment(path=None):
    defaults = {'ELASTICSEARCH_URL': 'http://127.0.0.1:9200',
                'RABBITMQ_URL': 'amqp://guest:guest@127.0.0.1:5672/'}
    if not ENABLED:
        return dict.fromkeys(defaults, '')
    from app.config import load_environment
    with patch.dict(os.environ):
        for key in defaults:
            os.environ.pop(key, None)
        os.environ.update(SEARCH_SERVICE_ENVIRONMENT)
        load_environment(path)
        settings = {key: os.environ.get(key, default).strip()
                    for key, default in defaults.items()}
    if not all(settings.values()):
        raise ValueError('SEARCH_INTEGRATION_TESTS=1 需要非空 ELASTICSEARCH_URL 和 RABBITMQ_URL；请检查已导出的环境变量或 .env 配置')
    return settings


ENV = search_integration_environment()
ES_URL = ENV['ELASTICSEARCH_URL']
MQ_URL = ENV['RABBITMQ_URL']
ENV = ENV | {'REDIS_URL': '',
       'SEARCH_SYNC_SECONDS': '0.3', 'SEARCH_RECONCILE_SECONDS': '3600'}


async def wait_for(check, timeout=30, interval=0.3):
    deadline = time.monotonic() + timeout
    result = None
    while time.monotonic() < deadline:
        result = await check()
        if result:
            return result
        await asyncio.sleep(interval)
    raise AssertionError(f'等待超时，最后结果：{result!r}')


@unittest.skipUnless(ENABLED, '未设置SEARCH_INTEGRATION_TESTS=1；需要本地Elasticsearch与RabbitMQ')
class SearchPipelineIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'search.db'
        self.enterContext(patch('app.search_sync.REINDEX_LOCK_DIR', self.path.parent / 'locks'))
        self.environment = patch.dict(os.environ, ENV)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        # Keep clients, worker tasks and their cleanup on the same event loop.
        self.runner = self.enterContext(asyncio.Runner())
        from app.async_database import AsyncDatabase
        from app.search import SearchEngine, index_alias, sync_queue
        self.database = AsyncDatabase(self.path)
        self.addCleanup(lambda: self.runner.run(self.database.close()))
        self.alias, self.queue_name = index_alias(self.path), sync_queue(self.path)
        self.engine = SearchEngine.from_environment(self.path)
        self.addCleanup(lambda: self.runner.run(self.engine.close()))
        self.addCleanup(lambda: self.runner.run(drop_sync_resources(self.path)))
        self.arguments = dict(q='', category='', sort='recommended', page=1, page_size=12, on_sale=False, store_id=None)
        self.task = None

    def tearDown(self):
        async def cleanup():
            if self.task is not None:
                self.task.cancel()
                try:
                    await self.task
                except asyncio.CancelledError:
                    pass
        self.runner.run(cleanup())

    async def start_worker(self):
        from app.search_sync import run_search_sync
        await self.database.initialize()
        self.task = asyncio.create_task(run_search_sync(self.database))

    async def search(self, **overrides):
        async with self.database.connection() as connection:
            return await self.engine.read(connection, self.arguments | overrides)

    async def insert(self, product_id, name):
        async with self.database.connection() as connection:
            await connection.execute(
                'INSERT INTO products(id,name,subtitle,category,price,original_price,stock,image,badge,color,description,sales,is_active,version,store_id) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (product_id, name, '集成测试副标题', '数码科技', 19900, 59900, 10,
                 '/static/images/headphones.svg', '', '#224466', '集成测试商品', 0, 1, 1, 2))

    def test_incremental_insert_update_delete_reaches_es(self):
        async def scenario():
            await self.start_worker()
            await self.insert(9001, '集成验证耳机 ABC')
            await wait_for(lambda: self.has_hit('集成验证', 9001))
            async with self.database.connection() as connection:
                await connection.execute("UPDATE products SET name='集成验证音箱 XYZ',version=version+1 WHERE id=9001")
            await wait_for(lambda: self.has_hit('音箱 XYZ', 9001))
            result = await self.search(q='耳机 ABC')
            self.assertNotIn(9001, result['ids'])
            async with self.database.connection() as connection:
                await connection.execute('DELETE FROM products WHERE id=9001')
            await wait_for(lambda: self.gone('集成验证', 9001))
            async with self.database.connection() as connection:
                row = (await connection.execute('SELECT COUNT(*) FROM product_sync_outbox')).fetchone()
            self.assertEqual(row[0], 0)
        self.runner.run(scenario())

    async def has_hit(self, keyword, product_id):
        result = await self.search(q=keyword)
        return result is not None and product_id in result['ids']

    async def gone(self, keyword, product_id):
        result = await self.search(q=keyword)
        return result is not None and product_id not in result['ids']

    def test_worker_resubscribes_after_consumer_returns_and_indexes_later_products(self):
        async def scenario():
            from app import search_sync

            consumer_loop = search_sync.consumer_loop
            subscriptions = []
            restarted = asyncio.Event()

            async def exit_first_subscription(queue, *args, **kwargs):
                subscriptions.append(queue)
                if len(subscriptions) == 1:
                    return
                restarted.set()
                await consumer_loop(queue, *args, **kwargs)

            with patch.object(search_sync, 'consumer_loop', exit_first_subscription):
                await self.start_worker()
                await asyncio.wait_for(restarted.wait(), timeout=10)
                await self.insert(9001, '恢复订阅商品')
                await wait_for(lambda: self.has_hit('恢复订阅商品', 9001))
            self.assertEqual(len(subscriptions), 2)
            self.assertIsNot(subscriptions[0], subscriptions[1])
        self.runner.run(scenario())

    def test_worker_isolates_malformed_message_then_indexes_next_product(self):
        async def scenario():
            import aio_pika
            await self.start_worker()
            await self.insert(9001, '隔离前验证商品')
            await wait_for(lambda: self.has_hit('隔离前验证', 9001))
            broker = await aio_pika.connect_robust(MQ_URL)
            try:
                channel = await broker.channel(publisher_confirms=True, on_return_raises=True)
                invalid = await channel.declare_queue(self.queue_name + '.invalid', durable=True, passive=True)
                body = b'\xffmalformed-sync-message'
                await channel.default_exchange.publish(
                    aio_pika.Message(body), routing_key=self.queue_name, mandatory=True, timeout=5)
                isolated = await wait_for(lambda: invalid.get(fail=False, timeout=5))
                self.assertEqual(isolated.body, body)
                self.assertEqual(isolated.delivery_mode, aio_pika.DeliveryMode.PERSISTENT)
                await isolated.ack()
                await self.insert(9002, '隔离后验证商品')
                await wait_for(lambda: self.has_hit('隔离后验证', 9002))
                self.assertIsNone(await invalid.get(fail=False, timeout=5))
            finally:
                await broker.close()
        self.runner.run(scenario())

    def test_reconcile_repairs_missing_documents(self):
        async def scenario():
            await self.start_worker()
            await self.insert(9001, '对账验证商品')
            await wait_for(lambda: self.has_hit('对账验证', 9001))
            from elasticsearch import AsyncElasticsearch
            from app.search_sync import reconcile_once
            es = AsyncElasticsearch(ES_URL, request_timeout=10)
            try:
                await es.delete(index=self.alias, id=9001, refresh=True)
                repaired = await reconcile_once(self.database, es, self.alias)
                self.assertTrue(repaired)
            finally:
                await es.close()
            await wait_for(lambda: self.has_hit('对账验证', 9001))
        self.runner.run(scenario())

    def test_reconcile_repairs_same_version_replacement_without_consumer(self):
        async def scenario():
            from elasticsearch import AsyncElasticsearch
            from app import search_sync

            await self.database.initialize()
            await self.insert(9001, '对账旧商品')
            es = AsyncElasticsearch(ES_URL, request_timeout=10)
            try:
                await search_sync.full_reindex(self.database, es, self.alias)
                self.assertTrue(await self.has_hit('对账旧商品', 9001))
                async with self.database.connection() as connection:
                    await connection.execute('DELETE FROM products WHERE id=9001')
                await self.insert(9002, '对账新商品')
                with patch.object(search_sync, 'BULK_BATCH', 5):
                    self.assertTrue(await search_sync.reconcile_once(self.database, es, self.alias))
                    self.assertFalse(await search_sync.reconcile_once(self.database, es, self.alias))
                self.assertTrue(await self.has_hit('对账新商品', 9002))
                self.assertTrue(await self.gone('对账旧商品', 9001))
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_incremental_write_keeps_missing_alias_available_for_rebuild(self):
        async def scenario():
            from types import SimpleNamespace
            from elasticsearch import AsyncElasticsearch
            from app import search_sync

            await self.database.initialize()
            await self.insert(9001, '别名恢复商品')
            # Keep even an auto-created concrete index within the fixture cleanup prefix.
            alias = self.alias + '-missing'
            message = SimpleNamespace(body=b'{"product_ids":[9001]}')
            es = AsyncElasticsearch(ES_URL, request_timeout=10)
            try:
                with self.assertRaises(RuntimeError):
                    await search_sync.consume_once(message, self.database, es, alias)
                self.assertFalse(await es.indices.exists(index=alias))
                self.assertTrue(await search_sync.reconcile_once(self.database, es, alias))
                async with self.database.connection() as connection:
                    await connection.execute("UPDATE products SET name='恢复后重放',version=version+1 WHERE id=9001")
                await search_sync.consume_once(message, self.database, es, alias)
                await es.indices.refresh(index=alias)
                result = await es.search(index=alias, query={'term': {'id': 9001}})
                hit, = result['hits']['hits']
                self.assertEqual(hit['_source']['name'], '恢复后重放')
                self.assertTrue(await es.indices.exists_alias(name=alias))
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_mixed_write_replay_accepts_already_deleted_product(self):
        async def scenario():
            from elasticsearch import AsyncElasticsearch
            from app.search_sync import bulk_apply, fetch_documents, full_reindex

            await self.database.initialize()
            await self.insert(9001, '重复删除商品')
            es = AsyncElasticsearch(ES_URL, request_timeout=10)
            try:
                await full_reindex(self.database, es, self.alias)
                await self.insert(9002, '重放写入商品')
                async with self.database.connection() as connection:
                    await connection.execute('DELETE FROM products WHERE id=9001')
                    documents, deletes = await fetch_documents(connection, [9001, 9002])
                for _ in range(2):
                    await bulk_apply(es, self.alias, documents, deletes)
                await es.indices.refresh(index=self.alias)
                self.assertTrue(await self.gone('重复删除商品', 9001))
                self.assertTrue(await self.has_hit('重放写入商品', 9002))
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_full_reindex_swaps_alias_and_drops_old_index(self):
        async def scenario():
            await self.database.initialize()
            from elasticsearch import AsyncElasticsearch
            from app.search_sync import full_reindex
            es = AsyncElasticsearch(ES_URL, request_timeout=30)
            try:
                first = await full_reindex(self.database, es, self.alias)
                second = await full_reindex(self.database, es, self.alias)
                self.assertNotEqual(first, second)
                self.assertFalse(await es.indices.exists(index=first))
                mapping = await es.indices.get_alias(name=self.alias)
                self.assertEqual(list(mapping.keys()), [second])
                async with self.database.connection() as connection:
                    total = (await connection.execute('SELECT COUNT(*) FROM products')).fetchone()[0]
                count = await es.count(index=self.alias, query={'match_all': {}})
                self.assertEqual(count['count'], total)
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_overlapping_reindex_keeps_one_target_and_one_live_alias(self):
        async def scenario():
            from elasticsearch import AsyncElasticsearch
            from app.search_sync import ReindexInProgress, full_reindex, reconcile_once
            await self.database.initialize()
            es = AsyncElasticsearch(ES_URL, request_timeout=30)
            try:
                previous = await full_reindex(self.database, es, self.alias)
                update = es.indices.update_aliases

                async def compete_before_swap(*, actions):
                    with patch.object(es.indices, 'create', side_effect=AssertionError('duplicate index creation')), \
                            self.assertRaises(ReindexInProgress):
                        await full_reindex(self.database, es, self.alias)
                    self.assertEqual(list((await es.indices.get_alias(name=self.alias)).keys()), [previous])
                    return await update(actions=actions)

                with patch.object(es.indices, 'update_aliases', side_effect=compete_before_swap):
                    target = await full_reindex(self.database, es, self.alias)
                self.assertFalse(await reconcile_once(self.database, es, self.alias))
                self.assertEqual(list((await es.indices.get_alias(name=self.alias)).keys()), [target])
                indices = await es.indices.get_alias(index=self.alias + '-*')
                self.assertEqual(list(indices.keys()), [target])
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_changes_during_rebuild_reach_new_index_even_when_checksum_matches(self):
        async def scenario():
            from elasticsearch import AsyncElasticsearch
            from app import search_sync
            from app.async_contract import transaction

            es = AsyncElasticsearch(ES_URL, request_timeout=10)
            swap = es.indices.update_aliases
            consume = search_sync.consume_once
            baseline = asyncio.Event()
            delivered = asyncio.Event()

            async def observe_delivery(message, *args, **kwargs):
                ids = search_sync.parse_product_ids(message.body)
                if 9002 in ids:
                    delivered.set()
                await consume(message, *args, **kwargs)
                if 9001 in ids:
                    baseline.set()

            async def change_before_swap(*, actions):
                # The new index has already been refreshed. Replace a version-1
                # product with another so count and SUM(version) cannot help.
                async with self.database.connection() as connection, transaction(connection):
                    await connection.execute(
                        'INSERT INTO products(id,name,subtitle,category,price,original_price,stock,image,color,'
                        'description,version,store_id) '
                        "SELECT 9002,'切换后商品',subtitle,category,price,original_price,stock,image,color,"
                        'description,version,store_id '
                        'FROM products WHERE id=9001')
                    await connection.execute('DELETE FROM products WHERE id=9001')
                await asyncio.wait_for(delivered.wait(), timeout=10)
                return await swap(actions=actions)

            try:
                with patch.object(search_sync, 'consume_once', observe_delivery):
                    await self.start_worker()
                    await self.insert(9001, '切换前商品')
                    await asyncio.wait_for(baseline.wait(), timeout=10)
                    with patch.object(es.indices, 'update_aliases', change_before_swap):
                        target = await search_sync.full_reindex(self.database, es, self.alias)
                await wait_for(lambda: self.has_hit('切换后商品', 9002))
                self.assertTrue(await self.gone('切换前商品', 9001))
                self.assertEqual(list((await es.indices.get_alias(name=self.alias)).keys()), [target])
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_unroutable_publication_keeps_outbox_then_recovers_after_queue_declaration(self):
        async def scenario():
            import aio_pika
            from app.search_sync import relay_once
            await self.database.initialize()
            async with self.database.connection() as connection:
                await connection.execute('DELETE FROM product_sync_outbox')
            await self.insert(9001, '发布确认验证商品')
            broker = await aio_pika.connect_robust(MQ_URL)
            try:
                channel = await broker.channel(publisher_confirms=True, on_return_raises=True)
                with self.assertRaises(aio_pika.exceptions.DeliveryError):
                    await relay_once(self.database, channel, self.queue_name)
                async with self.database.connection() as connection:
                    self.assertEqual((await connection.execute('SELECT COUNT(*) FROM product_sync_outbox')).fetchone()[0], 1)
                queue = await channel.declare_queue(self.queue_name, durable=True)
                self.assertEqual(await relay_once(self.database, channel, self.queue_name), 1)
                message = await queue.get(timeout=5)
                import json
                self.assertEqual(json.loads(message.body), {'product_ids': [9001]})
                await message.ack()
                async with self.database.connection() as connection:
                    self.assertEqual((await connection.execute('SELECT COUNT(*) FROM product_sync_outbox')).fetchone()[0], 0)
            finally:
                await broker.close()
        self.runner.run(scenario())

    def test_old_index_cleanup_failure_keeps_rebuilt_alias_searchable(self):
        async def scenario():
            from elasticsearch import AsyncElasticsearch
            from app.search_sync import full_reindex
            await self.database.initialize()
            es = AsyncElasticsearch(ES_URL, request_timeout=30)
            try:
                previous = await full_reindex(self.database, es, self.alias)
                remove = es.indices.delete
                async def failed_old_cleanup(*, index):
                    if index == previous:
                        raise RuntimeError('fixture cleanup failure')
                    return await remove(index=index)
                with patch.object(es.indices, 'delete', side_effect=failed_old_cleanup):
                    target = await full_reindex(self.database, es, self.alias)
                self.assertEqual(list((await es.indices.get_alias(name=self.alias)).keys()), [target])
                self.assertTrue(await es.indices.exists(index=previous))
                self.assertGreater((await es.count(index=self.alias))['count'], 0)
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_alias_applied_before_client_timeout_preserves_live_target(self):
        async def scenario():
            from elasticsearch import AsyncElasticsearch
            from app.search_sync import full_reindex
            await self.database.initialize()
            es = AsyncElasticsearch(ES_URL, request_timeout=30)
            try:
                previous = await full_reindex(self.database, es, self.alias)
                update = es.indices.update_aliases
                async def applied_then_timeout(*, actions):
                    await update(actions=actions)
                    raise TimeoutError('fixture lost acknowledgement')
                with patch.object(es.indices, 'update_aliases', side_effect=applied_then_timeout):
                    with self.assertRaises(TimeoutError):
                        await full_reindex(self.database, es, self.alias)
                target, = (await es.indices.get_alias(name=self.alias)).keys()
                self.assertNotEqual(target, previous)
                self.assertTrue(await es.indices.exists(index=previous))
                self.assertGreater((await es.count(index=self.alias))['count'], 0)
            finally:
                await es.close()
        self.runner.run(scenario())

    def test_stdlib_http_search_uses_sync_es_client(self):
        from app.server import MallApplication
        from app.search_sync import legacy_search_sync_worker
        from tests.client import Client
        application = MallApplication(self.path)
        self.addCleanup(application.close)
        with legacy_search_sync_worker(application.state.database):
            client = Client(application)
            with application.state.database.connection() as connection:
                connection.execute(
                    'INSERT INTO products(id,name,subtitle,category,price,original_price,stock,image,badge,color,description,sales,is_active,version,store_id) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (9001, '标准库验证耳机 ABC', '集成测试副标题', '数码科技', 19900, 59900, 10,
                     '/static/images/headphones.svg', '', '#224466', '集成测试商品', 0, 1, 1, 2))
            deadline = time.monotonic() + 30
            response = None
            while time.monotonic() < deadline:
                response = client.get('/api/products?q=标准库验证')
                if response['status'] == 200 and response['json']['total'] == 1:
                    break
                time.sleep(0.3)
            self.assertEqual(response['status'], 200)
            self.assertEqual(response['json']['total'], 1)
            self.assertEqual(response['json']['items'][0]['id'], 9001)
            self.assertIsNotNone(application.state.search_engine._sync_client)
            self.assertIsNone(application.state.search_engine._async_client)
            from elasticsearch import Elasticsearch
            es = Elasticsearch(ES_URL, request_timeout=10)
            try:
                deadline = time.monotonic() + 30
                document = None
                while time.monotonic() < deadline:
                    try:
                        document = es.get(index=application.state.search_engine.alias, id=9001)
                        break
                    except Exception:
                        time.sleep(0.3)
                self.assertIsNotNone(document, '同步线程未把商品写入ES')
                self.assertEqual(document['_source']['name'], '标准库验证耳机 ABC')
            finally:
                es.close()

    def test_fastapi_http_search_uses_async_es_client(self):
        import httpx
        from app.main import create_app
        application = create_app(self.path)
        async def scenario():
            async with application.router.lifespan_context(application):
                await self.insert(9001, '异步验证耳机 ABC')
                transport = httpx.ASGITransport(app=application)
                async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
                    async def check():
                        response = await client.get('/api/products', params={'q': '异步验证'},
                                                    headers={'X-Requested-With': 'HeimaMall'})
                        return response if response.status_code == 200 and response.json()['total'] == 1 else None
                    response = await wait_for(check)
                self.assertEqual(response.json()['items'][0]['id'], 9001)
                self.assertIsNotNone(application.state.search_engine._async_client)
        self.runner.run(scenario())


if __name__ == '__main__':
    unittest.main()
