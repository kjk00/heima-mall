"""ES搜索路由与outbox同步链路单元测试：全部使用可控stub，不依赖真实ES/RabbitMQ。"""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app import logic, search, search_sync
from app.async_contract import SyncConnectionAdapter, SyncDatabaseAdapter
from app.database import Database

SYNC_ENV = {'ELASTICSEARCH_URL': 'http://127.0.0.1:9200', 'RABBITMQ_URL': 'amqp://guest:guest@127.0.0.1:5672/'}
PRODUCT_COLUMNS = ('name,subtitle,category,price,original_price,stock,image,badge,color,description,sales,is_active,version,store_id')


def run(coroutine):
    return asyncio.run(coroutine)


def LegacyDatabase(path):
    return SyncDatabaseAdapter(Database(path))


def insert_product(connection, product_id, name, store_id=1):
    connection.execute(f'INSERT INTO products(id,{PRODUCT_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (product_id, name, '副标题', '数码科技', 19900, 59900, 10,
                        '/static/images/headphones.svg', '', '#224466', '描述', 0, 1, 1, store_id))


class SearchArgumentsTests(unittest.TestCase):
    def arguments(self, **overrides):
        base = dict(q='', category='', sort='recommended', page=1, page_size=12, on_sale=False, store_id=None)
        return base | overrides

    def test_filters_sort_and_pagination_mirror_sql(self):
        body = search.search_arguments(self.arguments(category='数码科技', sort='price_desc', on_sale=True,
                                                      store_id=2, page=3, page_size=20), [1, 2, 3], [])
        filters = body['query']['bool']['filter']
        self.assertIn({'term': {'is_active': True}}, filters)
        self.assertIn({'terms': {'store_id': [1, 2, 3]}}, filters)
        self.assertIn({'term': {'store_id': 2}}, filters)
        self.assertIn({'term': {'on_sale': True}}, filters)
        self.assertIn({'term': {'category': '数码科技'}}, filters)
        self.assertEqual(body['sort'], [{'price': 'desc'}, {'id': 'asc'}])
        self.assertEqual(body['from_'], 40)
        self.assertEqual(body['size'], 20)
        self.assertTrue(body['track_total_hits'])
        self.assertEqual(body['source'], ['id'])
        self.assertNotIn('must', body['query']['bool'])

    def test_keyword_wildcards_escape_special_characters(self):
        body = search.search_arguments(self.arguments(q='a*b?c\\d'), [1], [])
        should = body['query']['bool']['must'][0]['bool']['should']
        self.assertEqual(should[0]['wildcard']['name']['value'], '*a\\*b\\?c\\\\d*')
        self.assertTrue(should[0]['wildcard']['name']['case_insensitive'])
        self.assertEqual(should[1]['wildcard']['subtitle']['value'], '*a\\*b\\?c\\\\d*')
        self.assertEqual(body['query']['bool']['must'][0]['bool']['minimum_should_match'], 1)
        self.assertEqual(len(should), 5)
        for index, field in ((2, 'description'), (3, 'detail_text'), (4, 'params_text')):
            self.assertEqual(should[index]['wildcard'][field]['value'], '*a\\*b\\?c\\\\d*')

    def test_store_name_matches_join_as_should_clause(self):
        body = search.search_arguments(self.arguments(q='黑马'), [1, 2], [2])
        should = body['query']['bool']['must'][0]['bool']['should']
        self.assertIn({'terms': {'store_id': [2]}}, should)

    def test_document_computes_sale_and_boolean_flags(self):
        row = {'id': 1, 'name': 'n', 'subtitle': 's', 'category': 'c', 'store_id': 2, 'price': 100,
               'original_price': 200, 'sales': 3, 'version': 4, 'is_active': 1}
        doc = search.document(row)
        self.assertTrue(doc['on_sale'])
        self.assertIs(doc['is_active'], True)
        self.assertEqual(doc['version'], 4)
        row['original_price'] = 100
        self.assertFalse(search.document(row)['on_sale'])

    def test_photo_search_uses_active_catalog_filters_and_bounded_index_hits(self):
        body = search.photo_search_arguments(['耳机', '音箱'], [1, 2, 3], '数码科技', 2)
        filters = body['query']['bool']['filter']
        self.assertIn({'term': {'is_active': True}}, filters)
        self.assertIn({'terms': {'store_id': [1, 2, 3]}}, filters)
        self.assertIn({'term': {'category': '数码科技'}}, filters)
        self.assertIn({'term': {'store_id': 2}}, filters)
        clauses = body['query']['bool']['must'][0]['bool']['should']
        self.assertEqual(len(clauses), 6)
        self.assertEqual(body['size'], 13)
        self.assertFalse(body['track_total_hits'])
        self.assertEqual(body['sort'], [{'sales': 'desc'}, {'id': 'asc'}])


class OutboxTriggerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'outbox.db'

    def test_enabled_writes_enqueue_insert_update_delete(self):
        with patch.dict(os.environ, SYNC_ENV):
            database = Database(self.path)
            database.initialize()
            with database.connection() as connection:
                connection.execute('DELETE FROM product_sync_outbox')
                insert_product(connection, 9001, '同步商品')
                connection.execute("UPDATE products SET name='改名商品' WHERE id=9001")
                connection.execute('DELETE FROM products WHERE id=9001')
                rows = connection.execute('SELECT seq,product_id FROM product_sync_outbox ORDER BY seq').fetchall()
            self.assertEqual([row['product_id'] for row in rows], [9001, 9001, 9001])
            self.assertEqual([row['seq'] for row in rows], sorted(row['seq'] for row in rows))

    def test_disabled_drops_triggers_and_clears_outbox(self):
        with patch.dict(os.environ, SYNC_ENV):
            Database(self.path).initialize()
            with Database(self.path).connection() as connection:
                insert_product(connection, 9001, '同步商品')
        with patch.dict(os.environ, {'ELASTICSEARCH_URL': '', 'RABBITMQ_URL': ''}):
            Database(self.path).initialize()
            with Database(self.path).connection() as connection:
                triggers = connection.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'product_sync_%'").fetchall()
                self.assertEqual(triggers, [])
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM product_sync_outbox').fetchone()[0], 0)
                insert_product(connection, 9002, '普通商品')
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM product_sync_outbox').fetchone()[0], 0)


class FakeExchange:
    def __init__(self, fail=False):
        self.published, self.fail = [], fail

    async def publish(self, message, routing_key, *, mandatory=True, timeout=None):
        if self.fail:
            raise RuntimeError('broker不可用')
        self.published.append((json.loads(message.body), routing_key, message.delivery_mode))
        return FakeBasic.Ack()


class FakeChannel:
    def __init__(self, fail=False):
        self.default_exchange = FakeExchange(fail)


class FakeES:
    def __init__(self, errors=False):
        self.operations, self.errors = [], errors

    async def bulk(self, operations, *, require_alias):
        self.require_alias = require_alias
        self.operations.append(operations)
        if self.errors:
            return {'errors': True, 'items': [{'index': {'error': {'type': 'mapper_parsing_exception'}}}]}
        items = []
        for operation in operations:
            if 'index' in operation:
                items.append({'index': {'_id': str(operation['index']['_id']), 'status': 201}})
            elif 'delete' in operation:
                items.append({'delete': {'_id': str(operation['delete']['_id']), 'status': 404,
                                         'result': 'not_found'}})
        return {'errors': False, 'items': items}


class FakeDeliveryMode:
    PERSISTENT = 2


class FakeBasic:
    class Ack:
        pass

    class Nack:
        pass


class FakeQueue:
    def __init__(self, *messages):
        self.messages = messages

    @asynccontextmanager
    async def iterator(self):
        yield self

    async def __aiter__(self):
        for message in self.messages:
            yield message


def incoming_message(body):
    return types.SimpleNamespace(body=body, ack=AsyncMock(), nack=AsyncMock())


@asynccontextmanager
async def hold_alias_until_waiting(operation):
    """Pause the first lock retry so the test controls when the owner finishes."""
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def backoff(delay):
        waiting.set()
        await resume.wait()

    with search_sync.reindex_lock('alias-test'), patch('asyncio.sleep', backoff):
        task = asyncio.create_task(operation)
        await asyncio.wait_for(waiting.wait(), 2)
        yield task
    resume.set()


class FakeAioPika(types.ModuleType):
    DeliveryMode = FakeDeliveryMode

    class Message:
        def __init__(self, body, delivery_mode=None):
            self.body, self.delivery_mode = body, delivery_mode


class RelayAndConsumerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'relay.db'
        self.enterContext(patch.object(search_sync, 'REINDEX_LOCK_DIR', self.path.parent / 'locks'))
        self.environment = patch.dict(os.environ, SYNC_ENV)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        commands = types.ModuleType('pamqp.commands')
        commands.Basic = FakeBasic
        self.modules = patch.dict(sys.modules, {'aio_pika': FakeAioPika('aio_pika'), 'pamqp.commands': commands})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.database = LegacyDatabase(self.path)
        self.database.database.initialize()
        with self.database.database.connection() as connection:
            connection.execute('DELETE FROM product_sync_outbox')

    def test_relay_drains_coalesces_and_deletes_only_after_publish(self):
        with self.database.database.connection() as connection:
            insert_product(connection, 9001, '甲')
            insert_product(connection, 9002, '乙')
            connection.execute("UPDATE products SET name='甲改' WHERE id=9001")
        channel = FakeChannel()
        drained = run(search_sync.relay_once(self.database, channel, 'queue-test'))
        self.assertEqual(drained, 3)
        self.assertEqual(len(channel.default_exchange.published), 1)
        payload, routing_key, delivery_mode = channel.default_exchange.published[0]
        self.assertEqual(payload['product_ids'], [9001, 9002])
        self.assertEqual(routing_key, 'queue-test')
        self.assertEqual(delivery_mode, FakeDeliveryMode.PERSISTENT)
        with self.database.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM product_sync_outbox').fetchone()[0], 0)
        self.assertEqual(run(search_sync.relay_once(self.database, channel, 'queue-test')), 0)
        self.assertEqual(len(channel.default_exchange.published), 1)

    def test_relay_keeps_outbox_when_publish_fails(self):
        with self.database.database.connection() as connection:
            insert_product(connection, 9001, '甲')
        with self.assertRaises(RuntimeError):
            run(search_sync.relay_once(self.database, FakeChannel(fail=True), 'queue-test'))
        with self.database.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM product_sync_outbox').fetchone()[0], 1)

    def test_fetch_documents_upserts_current_state_and_deletes_vanished(self):
        with self.database.database.connection() as connection:
            insert_product(connection, 9001, '甲')
            connection.execute("UPDATE products SET name='最新名字',version=7 WHERE id=9001")
        async def scenario():
            async with self.database.connection() as connection:
                return await search_sync.fetch_documents(connection, [9001, 9999])
        documents, deletes = run(scenario())
        self.assertEqual(documents[0]['name'], '最新名字')
        self.assertEqual(documents[0]['version'], 7)
        self.assertEqual(deletes, [9999])

    def test_bulk_apply_builds_index_and_delete_actions(self):
        es = FakeES()
        run(search_sync.bulk_apply(es, 'alias-test', [{'id': 1, 'name': 'n'}], [2]))
        self.assertEqual(es.operations[0], [
            {'index': {'_index': 'alias-test', '_id': 1}}, {'id': 1, 'name': 'n'},
            {'delete': {'_index': 'alias-test', '_id': 2}}])
        with self.assertRaises(RuntimeError):
            run(search_sync.bulk_apply(FakeES(errors=True), 'alias-test', [{'id': 1}], []))

    def test_consume_once_writes_current_rows(self):
        with self.database.database.connection() as connection:
            insert_product(connection, 9001, '甲')
        es = FakeES()
        message = type('Message', (), {'body': json.dumps({'product_ids': [9001, 9999]}).encode()})()
        run(search_sync.consume_once(message, self.database, es, 'alias-test'))
        self.assertTrue(es.require_alias)
        actions = es.operations[0]
        self.assertEqual(actions[0], {'index': {'_index': 'alias-test', '_id': 9001}})
        self.assertEqual(actions[1]['name'], '甲')
        self.assertEqual(actions[2], {'delete': {'_index': 'alias-test', '_id': 9999}})

    def test_consumer_requeues_incomplete_or_mismatched_writes_and_accepts_replay(self):
        with self.database.database.connection() as connection:
            insert_product(connection, 9001, '甲')
        indexed = {'index': {'_id': '9001', 'status': 200}}
        missing = {'delete': {'_id': '9999', 'status': 404, 'result': 'not_found'}}
        success = {'errors': False, 'items': [indexed, missing]}
        failures = [
            {}, {'items': [indexed, missing]}, {'errors': False},
            {'errors': False, 'items': [indexed]},
            {'errors': False, 'items': [missing, indexed]},
            {'errors': False, 'items': [indexed, {'delete': {'_id': '9998', 'status': 200}}]},
            {'errors': False, 'items': [indexed, {'delete': {'_id': '9999', 'status': 404}}]},
            {'errors': False, 'items': [{'index': {'_id': '9001', 'status': 429}}, missing]},
            {'errors': False, 'items': [{'index': {'_id': '9001', 'status': 200, 'error': {}}}, missing]},
        ]
        for response in failures:
            with self.subTest(response=response), patch('asyncio.sleep'):
                original = incoming_message(b'{"product_ids":[9001,9999]}')
                replay = incoming_message(original.body)
                es = types.SimpleNamespace(bulk=AsyncMock(side_effect=[response, success]))
                run(search_sync.consumer_loop(FakeQueue(original, replay), self.database, es, 'alias-test'))
                original.nack.assert_awaited_once_with(requeue=True)
                original.ack.assert_not_awaited()
                replay.ack.assert_awaited_once_with()
                replay.nack.assert_not_awaited()

    def test_consumer_loop_acks_success_and_nacks_failure(self):
        good = incoming_message(b'{"product_ids":[9001]}')
        bad = incoming_message(good.body)
        es = FakeES()
        run(search_sync.consumer_loop(FakeQueue(good), self.database, es, 'alias-test'))
        good.ack.assert_awaited_once_with()
        with patch.object(search_sync, 'consume_once', side_effect=RuntimeError('ES故障')), patch('asyncio.sleep'):
            run(search_sync.consumer_loop(FakeQueue(bad), self.database, es, 'alias-test'))
        bad.nack.assert_awaited_once_with(requeue=True)
        bad.ack.assert_not_awaited()

    def test_consumer_waits_for_reindex_then_reads_latest_sql_before_ack(self):
        with self.database.database.connection() as connection:
            insert_product(connection, 9001, '重建前商品')
        malformed = incoming_message(b'{}')
        message = incoming_message(b'{"product_ids":[9001]}')
        channel = FakeChannel()

        async def write_while_locked(operations, *, require_alias):
            message.ack.assert_not_awaited()
            with self.assertRaises(search_sync.ReindexInProgress):
                await search_sync.full_reindex(None, None, 'alias-test')
            return await FakeES().bulk(operations, require_alias=require_alias)

        es = types.SimpleNamespace(bulk=AsyncMock(side_effect=write_while_locked))

        async def scenario():
            consume = search_sync.consumer_loop(FakeQueue(malformed, message), self.database, es, 'alias-test',
                                                channel=channel, invalid_queue='fixture.invalid')
            with patch.object(self.database, 'connection', wraps=self.database.connection) as connect:
                async with hold_alias_until_waiting(consume) as task:
                    malformed.ack.assert_awaited_once_with()
                    self.assertEqual(channel.default_exchange.published, [({}, 'fixture.invalid', 2)])
                    connect.assert_not_called()
                    message.ack.assert_not_awaited()
                    es.bulk.assert_not_awaited()
                    with self.database.database.connection() as connection:
                        connection.execute("UPDATE products SET name='最新商品', version=7 WHERE id=9001")
                await asyncio.wait_for(task, 2)

        run(scenario())
        message.ack.assert_awaited_once_with()
        message.nack.assert_not_awaited()
        es.bulk.assert_awaited_once()
        document = es.bulk.await_args.kwargs['operations'][1]
        self.assertEqual(document['name'], '最新商品')
        self.assertEqual(document['version'], 7)

    def test_invalid_payload_is_rejected_before_database_access(self):
        bodies = [
            b'\xff', b'{', b'[]', b'null', b'{}', b'{"product_ids":[1],"extra":NaN}',
            b'[' * 5000 + b']' * 5000, b'{"product_ids":[' + b'9' * 5000 + b']}',
            '{"product_ids":[1]}'.encode('utf-16'), b'{"product_ids":[5],"product_ids":[6]}',
        ]
        for ids in (None, [], '1', 1, {}, [1, None], [True], [False], [1.0], ['1'], [0], [-1], [2**63]):
            bodies.append(json.dumps({'product_ids': ids}).encode())
        with patch.object(self.database, 'connection') as connect:
            for body in bodies:
                with self.subTest(body=body[:45]), self.assertRaises(search_sync.InvalidSyncMessage):
                    run(search_sync.consume_once(incoming_message(body), self.database, FakeES(), 'alias-test'))
            connect.assert_not_called()

    def test_legacy_large_batch_is_processed_in_full_with_duplicate_ids_coalesced(self):
        ids = list(range(9001, 9001 + search_sync.RELAY_BATCH)) + [2**63 - 1]
        message = incoming_message(json.dumps({'product_ids': ids + [9001], 'extra': True}).encode())
        es = FakeES()
        run(search_sync.consume_once(message, self.database, es, 'alias-test'))
        self.assertGreater(len(es.operations), 1)
        self.assertEqual([op['delete']['_id'] for batch in es.operations for op in batch], ids)

    def test_isolation_is_confirmed_before_ack_and_next_message_reaches_index(self):
        with self.database.database.connection() as connection:
            insert_product(connection, 9001, '后续商品')
        malformed = incoming_message(b'\xffprivate-fixture')
        valid = incoming_message(b'{"product_ids":[9001]}')
        channel = FakeChannel()
        es = FakeES()

        async def publish(message, routing_key, *, mandatory, timeout):
            malformed.ack.assert_not_awaited()
            self.assertEqual(routing_key, 'fixture.invalid')
            self.assertEqual(message.body, malformed.body)
            self.assertEqual(message.delivery_mode, FakeDeliveryMode.PERSISTENT)
            self.assertTrue(mandatory)
            self.assertEqual(timeout, 5)
            return FakeBasic.Ack()

        channel.default_exchange.publish = AsyncMock(side_effect=publish)
        with self.assertLogs(search_sync.LOGGER, level='WARNING') as logs:
            run(search_sync.consumer_loop(FakeQueue(malformed, valid), self.database, es, 'alias-test',
                                          channel=channel, invalid_queue='fixture.invalid'))
        self.assertNotIn('private-fixture', str(logs.output))
        channel.default_exchange.publish.assert_awaited_once()
        for message in (malformed, valid):
            message.ack.assert_awaited_once_with()
            message.nack.assert_not_awaited()
        self.assertEqual(len(es.operations), 1)
        self.assertEqual(es.operations[0][1]['name'], '后续商品')

    def test_unconfirmed_isolation_requeues_original_and_records_failure(self):
        for outcome in (FakeBasic.Nack(), None, True, TimeoutError(), RuntimeError('private-fixture')):
            with self.subTest(outcome=outcome), patch('asyncio.sleep'):
                channel = FakeChannel()
                channel.default_exchange.publish = AsyncMock(side_effect=[outcome])
                health = Mock()
                message = incoming_message(b'{"product_ids":["private-fixture"]}')
                with self.assertLogs(search_sync.LOGGER, level='WARNING') as logs:
                    run(search_sync.consumer_loop(FakeQueue(message), self.database, FakeES(), 'alias-test',
                                                  health, channel=channel, invalid_queue='fixture.invalid'))
                self.assertNotIn('private-fixture', str(logs.output))
                channel.default_exchange.publish.assert_awaited_once()
                message.nack.assert_awaited_once_with(requeue=True)
                message.ack.assert_not_awaited()
                health.failure.assert_called_once_with('search_consumer')
                health.success.assert_not_called()

    def test_cancelled_isolation_leaves_original_unacknowledged(self):
        channel = FakeChannel()
        channel.default_exchange.publish = AsyncMock(side_effect=asyncio.CancelledError())
        message = incoming_message(b'{}')
        with self.assertRaises(asyncio.CancelledError):
            run(search_sync.consumer_loop(FakeQueue(message), self.database, FakeES(), 'alias-test',
                                          channel=channel, invalid_queue='fixture.invalid'))
        message.ack.assert_not_awaited()
        message.nack.assert_not_awaited()

    def test_downstream_value_errors_retry_without_isolation(self):
        channel = FakeChannel()
        channel.default_exchange.publish = AsyncMock()
        for operation in ('fetch_documents', 'bulk_apply'):
            message = incoming_message(b'{"product_ids":[9001]}')
            with self.subTest(operation=operation), patch('asyncio.sleep'), \
                    patch.object(search_sync, operation, side_effect=ValueError('downstream')):
                run(search_sync.consumer_loop(FakeQueue(message), self.database, FakeES(), 'alias-test',
                                              channel=channel, invalid_queue='fixture.invalid'))
                message.nack.assert_awaited_once_with(requeue=True)
                message.ack.assert_not_awaited()
        channel.default_exchange.publish.assert_not_awaited()


class SearchEngineReadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'engine.db'
        self.database = LegacyDatabase(self.path)
        self.database.database.initialize()
        self.engine = search.SearchEngine('http://unused', 'alias-test')
        self.arguments = dict(q='', category='', sort='recommended', page=1, page_size=12, on_sale=False, store_id=None)

    def stub_client(self, response=None, error=None):
        calls = []

        class Client:
            async def search(self, **kwargs):
                calls.append(kwargs)
                if error is not None:
                    raise error
                return response

        client = Client()
        self.engine._client = lambda connection: (client, False)
        return calls

    def test_read_returns_total_and_ids_in_order(self):
        calls = self.stub_client(response={'hits': {'total': {'value': 7}, 'hits': [
            {'_source': {'id': 5}}, {'_source': {'id': 3}}]}})
        async def scenario():
            async with self.database.connection() as connection:
                return await self.engine.read(connection, self.arguments)
        result = run(scenario())
        self.assertEqual(result, {'total': 7, 'ids': [5, 3]})
        self.assertEqual(calls[0]['index'], 'alias-test')
        self.assertTrue(calls[0]['track_total_hits'])

    def test_failure_trips_breaker_and_falls_back(self):
        calls = self.stub_client(error=RuntimeError('连接失败'))
        async def scenario():
            async with self.database.connection() as connection:
                first = await self.engine.read(connection, self.arguments)
                second = await self.engine.read(connection, self.arguments)
                return first, second
        first, second = run(scenario())
        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(len(calls), 1)

    def test_deep_page_beyond_window_uses_sql_without_calling_es(self):
        calls = self.stub_client(response={'hits': {'total': {'value': 0}, 'hits': []}})
        async def scenario():
            async with self.database.connection() as connection:
                return await self.engine.read(connection, self.arguments | {'page': 201, 'page_size': 50})
        self.assertIsNone(run(scenario()))
        self.assertEqual(calls, [])

    def test_keyword_resolves_store_names_from_live_database(self):
        calls = self.stub_client(response={'hits': {'total': {'value': 0}, 'hits': []}})
        async def scenario():
            async with self.database.connection() as connection:
                return await self.engine.read(connection, self.arguments | {'q': '黑马'})
        run(scenario())
        should = calls[0]['query']['bool']['must'][0]['bool']['should']
        store_clause = [clause for clause in should if 'terms' in clause]
        self.assertEqual(len(store_clause), 1)
        self.assertEqual(sorted(store_clause[0]['terms']['store_id']), [1, 2])

    def test_read_accepts_integer_total_from_older_elasticsearch(self):
        self.stub_client(response={'hits': {'total': 4, 'hits': [{'_source': {'id': 2}}]}})
        async def scenario():
            async with self.database.connection() as connection:
                return await self.engine.read(connection, self.arguments)
        self.assertEqual(run(scenario()), {'total': 4, 'ids': [2]})

    def test_read_photo_returns_bounded_ids_without_total_count_query(self):
        hits = [{'_source': {'id': item_id}} for item_id in range(13)]
        calls = self.stub_client(response={'hits': {'hits': hits}})
        async def scenario():
            async with self.database.connection() as connection:
                return await self.engine.read_photo(connection, ['耳机', '数码科技'], '数码科技', 2)
        self.assertEqual(run(scenario()), {'ids': list(range(13))})
        self.assertEqual(calls[0]['size'], 13)
        self.assertFalse(calls[0]['track_total_hits'])
        filters = calls[0]['query']['bool']['filter']
        self.assertIn({'term': {'category': '数码科技'}}, filters)
        self.assertIn({'term': {'store_id': 2}}, filters)
        fields = [next(iter(clause['wildcard'])) for clause in
                  calls[0]['query']['bool']['must'][0]['bool']['should']]
        self.assertEqual(fields, ['name', 'subtitle', 'category'] * 2)


class ProductsRoutingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'routing.db'
        self.database = LegacyDatabase(self.path)
        self.database.database.initialize()

    def test_es_order_and_total_are_used_with_fresh_rows(self):
        class FakeSearch:
            async def read(self, connection, arguments):
                return {'total': 2, 'ids': [2, 1]}
        async def scenario():
            async with self.database.connection() as connection:
                return await logic.products(connection, search=FakeSearch())
        result = run(scenario())
        self.assertEqual([item['id'] for item in result['items']], [2, 1])
        self.assertEqual(result['total'], 2)
        self.assertIn('store_name', result['items'][0])

    def test_real_search_engine_result_contract_reaches_products(self):
        engine = search.SearchEngine('http://unused', 'alias-test')
        class Client:
            async def search(self, **kwargs):
                return {'hits': {'total': {'value': 7}, 'hits': [
                    {'_source': {'id': 5}}, {'_source': {'id': 3}}]}}
        engine._client = lambda connection: (Client(), False)
        async def scenario():
            async with self.database.connection() as connection:
                return await logic.products(connection, search=engine)
        result = run(scenario())
        self.assertEqual([item['id'] for item in result['items']], [5, 3])
        self.assertEqual(result['total'], 7)

    def test_inactive_rows_are_filtered_from_stale_es_hits(self):
        with self.database.database.connection() as connection:
            connection.execute('UPDATE products SET is_active=0 WHERE id=2')
        class FakeSearch:
            async def read(self, connection, arguments):
                return {'total': 2, 'ids': [2, 1]}
        async def scenario():
            async with self.database.connection() as connection:
                return await logic.products(connection, search=FakeSearch())
        result = run(scenario())
        self.assertEqual([item['id'] for item in result['items']], [1])
        self.assertEqual(result['total'], 2)

    def test_none_result_falls_back_to_sql(self):
        class FakeSearch:
            async def read(self, connection, arguments):
                return None
        async def scenario():
            async with self.database.connection() as connection:
                routed = await logic.products(connection, q='耳机', search=FakeSearch())
                direct = await logic.products(connection, q='耳机')
                return routed, direct
        routed, direct = run(scenario())
        self.assertEqual(routed, direct)
        self.assertGreater(routed['total'], 0)


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'reconcile.db'
        self.enterContext(patch.object(search_sync, 'REINDEX_LOCK_DIR', self.path.parent / 'locks'))
        self.database = LegacyDatabase(self.path)
        self.database.database.initialize()

    class FakeES:
        def __init__(self, alias_exists, count, checksum):
            self.alias_exists, self.count_value, self.checksum = alias_exists, count, checksum
            self.indices = self
            self.products = []
            self.pages = []
            self.close = AsyncMock()

        async def exists_alias(self, name):
            return self.alias_exists

        async def search(self, **kwargs):
            status = {'timed_out': False, '_shards': {'failed': 0}}
            if 'aggs' in kwargs:
                return status | {'hits': {'total': {'value': self.count_value, 'relation': 'eq'}},
                                 'aggregations': {'checksum': {'value': float(self.checksum)}}}
            bounds = kwargs['query']['range']['id']
            self.pages.append((bounds['gt'], kwargs['size']))
            hits = [{'_id': str(key), 'fields': {'id': [key], 'version': [version]}}
                    for key, version in self.products if bounds['gt'] < key <= bounds['lte']]
            return status | {'hits': {'hits': hits[:kwargs['size']]}}

    def matching_index(self):
        with self.database.database.connection() as connection:
            products = [tuple(row) for row in connection.execute('SELECT id,version FROM products ORDER BY id')]
        es = self.FakeES(True, len(products), sum(version for _, version in products))
        es.products = products
        return es

    def test_matching_count_and_checksum_skip_reindex(self):
        es = self.matching_index()
        with patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertFalse(run(search_sync.reconcile_once(self.database, es, 'alias-test')))
            reindex.assert_not_called()

    def test_same_version_replacement_in_later_batch_rebuilds(self):
        es = self.matching_index()
        last_id, version = es.products[-1]
        es.products[-1] = (last_id + 1, version)
        with patch.object(search_sync, 'BULK_BATCH', 5), patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertTrue(run(search_sync.reconcile_once(self.database, es, 'alias-test')))
            reindex.assert_awaited_once_with(self.database, es, 'alias-test')
        self.assertEqual(es.pages, [(0, 5), (5, 5), (10, 5), (15, 5)])

    def test_one_pass_stops_at_original_highest_id_even_if_new_rows_arrive(self):
        es = self.matching_index()
        scan = search_sync._Reconciler(self.database, es, 'alias-test')
        batch = len(es.products) // 2
        with patch.object(search_sync, 'BULK_BATCH', batch), patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertFalse(run(scan.step()))
            self.assertTrue(scan.in_progress)
            with self.database.database.connection() as connection:
                insert_product(connection, 9001, '新到商品')
            es.products.append((9001, 1))
            es.count_value += 1
            es.checksum += 1
            self.assertFalse(run(scan.step()))
            self.assertFalse(scan.in_progress)
            reindex.assert_not_called()
            # The next pass must include the new ID despite matching aggregate totals.
            es.products[-1] = (9002, 1)
            self.assertFalse(run(scan.step()))
            self.assertFalse(run(scan.step(check_totals=False)))
            self.assertTrue(run(scan.step(check_totals=False)))
            reindex.assert_awaited_once()

    def run_worker(self, es, *, ticks, on_tick=None):
        """Run the real scheduler on a virtual clock with one relay per half second."""
        alias = search_sync.index_alias(self.path)
        sleep = asyncio.sleep
        history = []
        broker = AsyncMock()
        pika = types.SimpleNamespace(connect_robust=AsyncMock(return_value=broker))
        clock = types.SimpleNamespace(monotonic=lambda: len(history) * 0.5)

        async def idle_consumer(*args, **kwargs):
            await asyncio.Event().wait()

        async def tick(delay):
            with search_sync.reindex_lock(alias):
                history.append((delay, len(es.pages), reindex.await_count))
                if on_tick:
                    on_tick(len(history))
            await sleep(0)

        with (
            patch.dict(os.environ, SYNC_ENV),
            patch.dict(sys.modules, {'aio_pika': pika}),
            patch('elasticsearch.AsyncElasticsearch', return_value=es),
            patch('asyncio.sleep', tick),
            patch.object(search_sync, 'settings', return_value=(0.5, 300)),
            patch.object(search_sync, 'time', clock),
            patch.object(search_sync, 'consumer_loop', idle_consumer),
            patch.object(search_sync, '_reindex_locked') as reindex,
            patch.object(search_sync, 'relay_once', wraps=search_sync.relay_once) as relay,
        ):
            run(search_sync.run_search_sync(self.database, should_stop=lambda: len(history) >= ticks))
            self.assertEqual(relay.await_count, ticks)
            self.assertEqual([delay for delay, _, _ in history], [0.5] * ticks)
            es.close.assert_awaited_once()
            broker.close.assert_awaited_once()
        return [(pages, rebuilds) for _, pages, rebuilds in history]

    def test_worker_gives_startup_drift_time_to_resolve_while_relay_runs(self):
        es = self.matching_index()
        es.count_value -= 1

        def catch_up(tick):
            if tick == 2:
                es.count_value += 1

        history = self.run_worker(es, ticks=4, on_tick=catch_up)
        self.assertEqual(history, [(0, 0), (0, 0), (1, 0), (1, 0)])

    def test_worker_requires_the_same_product_to_differ_twice(self):
        with self.database.database.connection() as connection:
            connection.execute('UPDATE products SET version=2 WHERE id=2')
        es = self.matching_index()
        clean = es.products.copy()
        es.products[:2] = [(1, 2), (2, 1)]

        def refresh(tick):
            if tick == 2:
                es.products[0] = clean[0]
                es.products[2] = (3, 2)
            if tick == 4:
                es.products[:] = clean

        history = self.run_worker(es, ticks=6, on_tick=refresh)
        self.assertGreaterEqual(len(es.pages), 3)
        self.assertEqual(history[-1][1], 0)

    def test_worker_confirms_persistent_gap_despite_unrelated_updates(self):
        es = self.matching_index()
        es.products.pop()
        es.count_value -= 1
        es.checksum -= 1

        def update_other_product(tick):
            with self.database.database.connection() as connection:
                connection.execute('UPDATE products SET version=version+1 WHERE id=1')
            es.products[0] = (1, tick + 1)
            es.checksum += 1

        history = self.run_worker(es, ticks=4, on_tick=update_other_product)
        self.assertEqual(history, [(0, 0), (0, 0), (0, 1), (0, 1)])

    def test_worker_walks_later_pages_and_confirms_drift_before_rebuild(self):
        es = self.matching_index()
        es.products[-1] = (9001, 1)
        with patch.object(search_sync, 'BULK_BATCH', 5):
            history = self.run_worker(es, ticks=8)
        self.assertEqual(es.pages, [(0, 5), (5, 5), (10, 5), (15, 5), (15, 5)])
        self.assertEqual(history[:6], [(1, 0), (2, 0), (3, 0), (4, 0), (4, 0), (5, 1)])
        self.assertEqual(history[-1], (5, 1))

    def test_partial_pages_are_retried_without_advancing_or_rebuilding(self):
        es = self.matching_index()
        scan = search_sync._Reconciler(self.database, es, 'alias-test')
        search_page = es.search

        async def incomplete(**kwargs):
            return await search_page(**kwargs) | fault

        with patch.object(search_sync, 'BULK_BATCH', 5), patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertFalse(run(scan.step()))
            for fault in ({'timed_out': True}, {'_shards': {'failed': 1}}, {'terminated_early': True}):
                with self.subTest(fault=fault), patch.object(es, 'search', incomplete), self.assertRaises(RuntimeError):
                    run(scan.step(check_totals=False))
                with search_sync.reindex_lock('alias-test'):
                    self.assertTrue(scan.in_progress)
            self.assertFalse(run(scan.step(check_totals=False)))
            self.assertEqual(es.pages, [(0, 5)] + [(5, 5)] * 4)
            reindex.assert_not_called()

    def test_inexact_total_does_not_trigger_rebuild(self):
        es = self.matching_index()
        response = run(es.search(aggs={}))
        response['hits']['total'] = {'value': 1, 'relation': 'gte'}
        with patch.object(es, 'search', return_value=response), patch.object(search_sync, '_reindex_locked') as reindex:
            with self.assertRaises(RuntimeError):
                run(search_sync.reconcile_once(self.database, es, 'alias-test'))
            reindex.assert_not_called()

    def test_rounded_sum_does_not_hide_exact_version_drift(self):
        with self.database.database.connection() as connection:
            connection.execute('UPDATE products SET version=? WHERE id=1', (2**53,))
        es = self.matching_index()
        self.assertNotEqual(float(es.checksum), es.checksum)
        with patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertFalse(run(search_sync.reconcile_once(self.database, es, 'alias-test')))
            es.products[0] = (1, 2**53 + 1)
            self.assertTrue(run(search_sync.reconcile_once(self.database, es, 'alias-test')))
            reindex.assert_awaited_once()

    def test_balanced_version_drift_rebuilds(self):
        with self.database.database.connection() as connection:
            connection.execute('UPDATE products SET version=version+1 WHERE id=1')
        es = self.matching_index()
        (first, high), (second, low) = es.products[:2]
        self.assertNotEqual(high, low)
        es.products[:2] = [(first, low), (second, high)]
        with patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertTrue(run(search_sync.reconcile_once(self.database, es, 'alias-test')))
            reindex.assert_awaited_once()

    def test_checksum_drift_triggers_reindex(self):
        with self.database.database.connection() as connection:
            total, checksum = connection.execute('SELECT COUNT(*),COALESCE(SUM(version),0) FROM products').fetchone()
        es = self.FakeES(True, total, checksum + 1)
        with patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertTrue(run(search_sync.reconcile_once(self.database, es, 'alias-test')))
            reindex.assert_awaited_once_with(self.database, es, 'alias-test')

    def test_missing_alias_triggers_reindex(self):
        es = self.FakeES(False, 0, 0)
        with patch.object(search_sync, '_reindex_locked') as reindex:
            self.assertTrue(run(search_sync.reconcile_once(self.database, es, 'alias-test')))
            reindex.assert_awaited_once_with(self.database, es, 'alias-test')

    def test_reconcile_rechecks_after_competing_rebuild_instead_of_swapping_twice(self):
        es = self.matching_index()
        es.alias_exists = False

        async def scenario():
            reconcile = search_sync.reconcile_once(self.database, es, 'alias-test')
            with patch.object(es, 'exists_alias', wraps=es.exists_alias) as exists:
                async with hold_alias_until_waiting(reconcile) as task:
                    self.assertFalse(task.done())
                    exists.assert_not_called()
                    es.alias_exists = True
                self.assertFalse(await asyncio.wait_for(task, 2))
                exists.assert_awaited_once()

        run(scenario())


if __name__ == '__main__':
    unittest.main()
