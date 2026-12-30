"""Outbox delivery and alias swaps preserve recoverability at failure boundaries."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app import search_sync
from app.async_contract import SyncDatabaseAdapter
from app.database import Database
from tests.test_search import FakeAioPika, FakeBasic, SYNC_ENV


def fake_broker_modules():
    return patch.dict(sys.modules, {'aio_pika': FakeAioPika('aio_pika'),
                                   'pamqp.commands': SimpleNamespace(Basic=FakeBasic)})


class _OutboxReliabilityContract:
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, SYNC_ENV))
        self.enterContext(fake_broker_modules())
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-outbox-'))
        self.path = Path(directory) / 'outbox.db'
        self.raw_database = Database(self.path)
        self.raw_database.initialize()
        with self.raw_database.connection() as connection:
            connection.execute('DELETE FROM product_sync_outbox')
            connection.executemany('INSERT INTO product_sync_outbox(seq,product_id) VALUES (?,?)',
                                   [(20, 9001), (30, 9001)])
        await self.open_database()
        self.published = []

    def sequences(self):
        with self.raw_database.connection() as connection:
            return [row[0] for row in connection.execute('SELECT seq FROM product_sync_outbox ORDER BY seq')]

    def channel(self, action=None):
        async def publish(message, routing_key, *, mandatory, timeout):
            self.assertTrue(mandatory)
            self.assertEqual(timeout, 5)
            self.assertEqual(routing_key, 'fixture-queue')
            self.assertEqual(message.delivery_mode, 2)
            self.published.append(json.loads(message.body))
            if action is not None:
                return await action()
            return FakeBasic.Ack()
        return SimpleNamespace(default_exchange=SimpleNamespace(publish=publish))

    async def test_late_lower_and_higher_sequences_survive_acknowledgement(self):
        async def commit_late():
            with self.raw_database.connection() as connection:
                connection.executemany('INSERT INTO product_sync_outbox(seq,product_id) VALUES (?,?)',
                                       [(10, 9002), (40, 9003)])
            return FakeBasic.Ack()
        self.assertEqual(await search_sync.relay_once(self.database, self.channel(commit_late), 'fixture-queue'), 2)
        self.assertEqual(self.published, [{'product_ids': [9001]}])
        self.assertEqual(self.sequences(), [10, 40])
        self.assertEqual(await search_sync.relay_once(self.database, self.channel(), 'fixture-queue'), 2)
        self.assertEqual(self.published[-1], {'product_ids': [9002, 9003]})
        self.assertEqual(self.sequences(), [])

    async def test_missing_negative_or_returned_confirmation_preserves_outbox(self):
        for result in (None, False, True, SimpleNamespace(returned=True)):
            with self.subTest(result=result):
                async def unconfirmed():
                    return result
                with self.assertRaises(RuntimeError):
                    await search_sync.relay_once(self.database, self.channel(unconfirmed), 'fixture-queue')
                self.assertEqual(self.sequences(), [20, 30])

    async def test_publish_failure_timeout_and_cancellation_preserve_outbox(self):
        for error in (RuntimeError('broker'), TimeoutError(), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__):
                async def failed():
                    raise error
                with self.assertRaises(type(error)):
                    await search_sync.relay_once(self.database, self.channel(failed), 'fixture-queue')
                self.assertEqual(self.sequences(), [20, 30])

    async def test_delete_failure_after_ack_allows_safe_duplicate_republish(self):
        with self.raw_database.connection() as connection:
            connection.execute("CREATE TRIGGER fail_outbox_delete BEFORE DELETE ON product_sync_outbox "
                               "BEGIN SELECT RAISE(ABORT,'fixture deletion failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            await search_sync.relay_once(self.database, self.channel(), 'fixture-queue')
        self.assertEqual(self.sequences(), [20, 30])
        with self.raw_database.connection() as connection:
            connection.execute('DROP TRIGGER fail_outbox_delete')
        await search_sync.relay_once(self.database, self.channel(), 'fixture-queue')
        self.assertEqual(self.published, [{'product_ids': [9001]}, {'product_ids': [9001]}])
        self.assertEqual(self.sequences(), [])

    async def test_empty_outbox_never_publishes(self):
        with self.raw_database.connection() as connection:
            connection.execute('DELETE FROM product_sync_outbox')
        self.assertEqual(await search_sync.relay_once(self.database, self.channel(), 'fixture-queue'), 0)
        self.assertEqual(self.published, [])


class SyncOutboxReliabilityTests(_OutboxReliabilityContract, unittest.IsolatedAsyncioTestCase):
    async def open_database(self):
        self.database = SyncDatabaseAdapter(self.raw_database)


class AsyncOutboxReliabilityTests(_OutboxReliabilityContract, unittest.IsolatedAsyncioTestCase):
    async def open_database(self):
        from app.async_database import AsyncDatabase
        self.database = AsyncDatabase(self.path)
        self.addAsyncCleanup(self.database.close)


class SearchWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.resilience import RuntimeHealth

        self.enterContext(patch.dict(os.environ, SYNC_ENV))
        self.enterContext(fake_broker_modules())
        self.database = SimpleNamespace(path=Path('worker-test.db'))
        self.health = RuntimeHealth()
        self.health.declare('search_sync')
        self.health.declare('search_consumer')
        self.broker = AsyncMock()
        self.connect = AsyncMock(return_value=self.broker)
        sys.modules['aio_pika'].connect_robust = self.connect
        self.es = AsyncMock()
        self.enterContext(patch('elasticsearch.AsyncElasticsearch', return_value=self.es))
        self.enterContext(patch.object(search_sync._Reconciler, 'step', return_value=False))
        self.enterContext(patch.object(search_sync, 'settings', return_value=(0.01, 300)))
        self.relay = self.enterContext(patch.object(search_sync, 'relay_once', return_value=0))

    async def test_unexpected_consumer_exit_reconnects_and_restores_health(self):
        for failure in (None, RuntimeError('queue closed'), asyncio.CancelledError()):
            with self.subTest(failure=failure):
                self.connect.reset_mock()
                self.broker.reset_mock()
                self.es.reset_mock()
                self.relay.reset_mock()
                recovered = asyncio.Event()
                states = []

                async def consume(*args, **kwargs):
                    if self.connect.await_count == 1:
                        if failure is not None:
                            raise failure
                        return
                    recovered.set()
                    await asyncio.Event().wait()

                async def reconnect(*args, **kwargs):
                    if self.connect.await_count == 2:
                        states.append(self.health.snapshot()['workers']['search_consumer']['status'])
                    return self.broker

                self.connect.side_effect = reconnect
                with patch.object(search_sync, 'consumer_loop', consume):
                    await asyncio.wait_for(search_sync.run_search_sync(
                        self.database, should_stop=recovered.is_set, health=self.health), timeout=1)
                self.assertEqual(states, ['degraded'])
                self.assertEqual(self.health.snapshot()['workers']['search_consumer']['status'], 'ok')
                self.assertEqual(self.relay.await_count, 2)
                self.assertEqual(self.broker.close.await_count, 2)
                self.assertEqual(self.es.close.await_count, 2)

    async def test_parent_cancellation_closes_clients_without_reconnecting(self):
        started = asyncio.Event()

        async def consume(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        with patch.object(search_sync, 'consumer_loop', consume):
            task = asyncio.create_task(search_sync.run_search_sync(self.database, health=self.health))
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
        self.connect.assert_awaited_once()
        self.broker.close.assert_awaited_once()
        self.es.close.assert_awaited_once()


class FakeIndexCluster:
    def __init__(self):
        self.indices = self
        self.existing = {'fixture-old-a', 'fixture-old-b'}
        self.aliases = set(self.existing)
        self.deleted = []
        self.target = None
        self.bulk_error = None
        self.refresh_error = None
        self.swap_error = None
        self.acknowledged = True
        self.cleanup_error = None
        self.swaps = 0

    async def create(self, index, **kwargs):
        self.existing.add(index)
        self.target = index

    async def bulk(self, operations, *, require_alias):
        if require_alias:
            raise AssertionError('Full rebuild writes to a new concrete index')
        if self.bulk_error is not None:
            raise self.bulk_error
        items = [{'index': {'_id': str(action['index']['_id']), 'status': 201}}
                 for action in operations[::2]]
        return {'errors': False, 'items': items}

    async def refresh(self, index):
        if self.refresh_error is not None:
            raise self.refresh_error
        return {'_shards': {'total': 1, 'successful': 1, 'failed': 0}}

    async def exists_alias(self, name):
        return bool(self.aliases)

    async def get_alias(self, name):
        return dict.fromkeys(self.aliases, {})

    async def update_aliases(self, actions):
        self.swaps += 1
        for action in actions:
            if 'add' in action:
                self.aliases.add(action['add']['index'])
            if 'remove' in action:
                self.aliases.discard(action['remove']['index'])
        if self.swap_error is not None:
            raise self.swap_error
        return {'acknowledged': self.acknowledged}

    async def delete(self, index):
        if self.cleanup_error is not None and index == 'fixture-old-a':
            raise self.cleanup_error
        self.deleted.append(index)
        self.existing.discard(index)
        self.aliases.discard(index)


class ReindexReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-reindex-'))
        self.path = Path(directory) / 'reindex.db'
        self.enterContext(patch.object(search_sync, 'REINDEX_LOCK_DIR', self.path.parent / 'locks'))

        async def documents(*args):
            yield {'id': 1, 'name': 'fixture'}
        self.enterContext(patch.object(search_sync, 'iter_product_documents', documents))
        self.es = FakeIndexCluster()

    async def test_competing_reindex_touches_no_es_and_other_alias_can_finish(self):
        started, release = asyncio.Event(), asyncio.Event()
        delete = self.es.delete

        async def hold_cleanup(index):
            started.set()
            await release.wait()
            await delete(index=index)

        with patch.object(self.es, 'delete', side_effect=hold_cleanup):
            active = asyncio.create_task(search_sync.full_reindex(None, self.es, 'fixture-alias'))
            try:
                await asyncio.wait_for(started.wait(), 2)
                competitor = Mock()
                with self.assertRaises(search_sync.ReindexInProgress):
                    await search_sync.full_reindex(None, competitor, 'fixture-alias')
                self.assertEqual(competitor.mock_calls, [])
                other = FakeIndexCluster()
                target = await search_sync.full_reindex(None, other, 'independent-alias')
                self.assertEqual(other.aliases, {target})
            finally:
                release.set()
                first = await asyncio.wait_for(active, 2)
        second = await search_sync.full_reindex(None, self.es, 'fixture-alias')
        self.assertNotEqual(first, second)
        self.assertEqual(self.es.existing, {second})

    async def test_cancelled_startup_wait_never_starts_consumer_or_relay(self):
        self.enterContext(patch.dict(os.environ, SYNC_ENV))
        self.enterContext(fake_broker_modules())
        broker = AsyncMock()
        sys.modules['aio_pika'].connect_robust = AsyncMock(return_value=broker)
        es = AsyncMock()
        waiting = asyncio.Event()

        async def backoff(delay):
            waiting.set()
            await asyncio.Event().wait()

        database = SimpleNamespace(path=self.path)
        alias = search_sync.index_alias(self.path)
        with search_sync.reindex_lock(alias), patch('elasticsearch.AsyncElasticsearch', return_value=es), \
                patch('asyncio.sleep', backoff), patch.object(search_sync, 'consumer_loop') as consume, \
                patch.object(search_sync, 'relay_once') as relay:
            task = asyncio.create_task(search_sync.run_search_sync(database))
            await asyncio.wait_for(waiting.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            es.indices.exists_alias.assert_not_called()
            broker.channel.return_value.set_qos.assert_awaited_once_with(prefetch_count=1)
            consume.assert_not_called()
            relay.assert_not_called()
            broker.close.assert_awaited_once()
            es.close.assert_awaited_once()

    async def test_success_swaps_then_removes_all_previous_indices(self):
        target = await search_sync.full_reindex(None, self.es, 'fixture-alias')
        self.assertEqual(self.es.existing, {target})
        self.assertEqual(self.es.aliases, {target})
        self.assertEqual(set(self.es.deleted), {'fixture-old-a', 'fixture-old-b'})

    async def test_old_cleanup_failure_keeps_live_target_and_continues_cleanup(self):
        self.es.cleanup_error = RuntimeError('fixture')
        with self.assertLogs(search_sync.LOGGER, level='WARNING') as logs:
            target = await search_sync.full_reindex(None, self.es, 'fixture-alias')
        self.assertEqual(self.es.aliases, {target})
        self.assertEqual(self.es.existing, {target, 'fixture-old-a'})
        self.assertIn('fixture-old-b', self.es.deleted)
        self.assertNotIn(target, self.es.deleted)
        self.assertIn('error_type=RuntimeError', logs.output[0])

    async def test_build_failure_or_cancellation_cleans_unpublished_target_only(self):
        for error in (RuntimeError('fixture'), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__):
                self.es = FakeIndexCluster()
                self.es.bulk_error = error
                with self.assertRaises(type(error)):
                    await search_sync.full_reindex(None, self.es, 'fixture-alias')
                self.assertEqual(self.es.aliases, {'fixture-old-a', 'fixture-old-b'})
                self.assertEqual(self.es.deleted, [self.es.target])
                self.assertEqual(self.es.swaps, 0)
                self.es.bulk_error = None
                retry = await search_sync.full_reindex(None, self.es, 'fixture-alias')
                self.assertEqual(self.es.aliases, {retry})

    async def test_refresh_failure_cleans_unpublished_target(self):
        self.es.refresh_error = RuntimeError('fixture')
        with self.assertRaises(RuntimeError):
            await search_sync.full_reindex(None, self.es, 'fixture-alias')
        self.assertEqual(self.es.deleted, [self.es.target])
        self.assertEqual(self.es.swaps, 0)

    async def test_incomplete_full_or_tail_bulk_never_publishes(self):
        for batch in (1, 2):
            es = FakeIndexCluster()
            with self.subTest(batch=batch), patch.object(search_sync, 'BULK_BATCH', batch), \
                    patch.object(es, 'bulk', return_value={'errors': False, 'items': []}):
                with self.assertRaises(RuntimeError):
                    await search_sync.full_reindex(None, es, 'fixture-alias')
                self.assertEqual(es.deleted, [es.target])
                self.assertEqual(es.swaps, 0)

    async def test_partial_refresh_keeps_live_alias_and_allows_retry(self):
        for shards in ({}, {'total': 1, 'successful': 0, 'failed': 1},
                       {'total': 2, 'successful': 1, 'failed': 0},
                       {'total': 0, 'successful': 0, 'failed': 0}):
            with self.subTest(shards=shards):
                es = FakeIndexCluster()
                with patch.object(es, 'refresh', return_value={'_shards': shards}), self.assertRaises(RuntimeError):
                    await search_sync.full_reindex(None, es, 'fixture-alias')
                self.assertEqual(es.swaps, 0)
                self.assertEqual(es.aliases, {'fixture-old-a', 'fixture-old-b'})
                self.assertEqual(es.deleted, [es.target])
                retry = await search_sync.full_reindex(None, es, 'fixture-alias')
                self.assertEqual(es.existing, {retry})

    async def test_partial_alias_update_preserves_all_indices_for_inspection(self):
        with patch.object(self.es, 'update_aliases', return_value={'acknowledged': True, 'errors': True}):
            with self.assertRaises(RuntimeError):
                await search_sync.full_reindex(None, self.es, 'fixture-alias')
        self.assertEqual(self.es.existing, {'fixture-old-a', 'fixture-old-b', self.es.target})
        self.assertEqual(self.es.deleted, [])

    async def test_swap_timeout_or_cancellation_after_server_applied_never_deletes_target(self):
        for error in (TimeoutError(), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__):
                self.es = FakeIndexCluster()
                self.es.swap_error = error
                with self.assertRaises(type(error)):
                    await search_sync.full_reindex(None, self.es, 'fixture-alias')
                self.assertEqual(self.es.aliases, {self.es.target})
                self.assertIn(self.es.target, self.es.existing)
                self.assertEqual(self.es.deleted, [])

    async def test_unacknowledged_swap_keeps_both_old_and_new_indices(self):
        self.es.acknowledged = False
        with self.assertRaises(RuntimeError):
            await search_sync.full_reindex(None, self.es, 'fixture-alias')
        self.assertEqual(self.es.existing, {'fixture-old-a', 'fixture-old-b', self.es.target})
        self.assertEqual(self.es.deleted, [])

    async def test_cancellation_during_old_cleanup_preserves_new_index(self):
        self.es.cleanup_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await search_sync.full_reindex(None, self.es, 'fixture-alias')
        self.assertEqual(self.es.aliases, {self.es.target})
        self.assertIn(self.es.target, self.es.existing)
        self.assertNotIn(self.es.target, self.es.deleted)


class ReindexCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_competing_process_gets_cli_busy_message_and_crashed_owner_releases_lock(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='heima-reindex-cli-')))
        database = directory / 'cli.db'
        locks = directory / '.local' / 'search-reindex-locks'
        alias = search_sync.index_alias(database)
        env = os.environ | {'DATABASE_BACKEND': 'sqlite', 'DATABASE_PATH': str(database),
                            'ELASTICSEARCH_URL': 'http://127.0.0.1:1'}
        setup = '''
import asyncio, os, sys
from pathlib import Path
from app import config
config.ROOT = Path(sys.argv[1])
'''

        async def invoke(code):
            return await asyncio.to_thread(
                subprocess.run, [sys.executable, '-c', setup + code, str(directory), alias],
                cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=15)

        with patch.object(search_sync, 'REINDEX_LOCK_DIR', locks):
            with search_sync.reindex_lock(alias):
                busy = await invoke('from scripts.reindex_search import main\nasyncio.run(main())')
                self.assertEqual(busy.returncode, 1, busy.stderr)
                self.assertIn(alias, busy.stderr)
                self.assertIn('稍后重试', busy.stderr)
                self.assertNotIn('Traceback', busy.stderr)
                self.assertFalse(database.exists())
            crash = await invoke('from app.search_sync import reindex_lock\nwith reindex_lock(sys.argv[2]): os._exit(23)')
            self.assertEqual(crash.returncode, 23, crash.stderr)
            with search_sync.reindex_lock(alias):
                self.assertEqual(len(list(locks.glob('*.lock'))), 1)

    async def test_command_uses_async_database_without_initialization_and_always_closes(self):
        from scripts import reindex_search
        for failure in (None, RuntimeError('fixture')):
            with self.subTest(failure=failure):
                database = SimpleNamespace(path=Path('/tmp/fixture-reindex'), close=AsyncMock(), initialize=AsyncMock())
                es = SimpleNamespace(count=AsyncMock(return_value={'count': 12}), close=AsyncMock())
                reindex = AsyncMock(return_value='fixture-index', side_effect=failure)
                with patch.object(reindex_search, 'load_environment'), \
                        patch.dict(os.environ, {'ELASTICSEARCH_URL': 'http://fixture.invalid'}), \
                        patch('app.async_database.AsyncDatabase', return_value=database), \
                        patch('elasticsearch.AsyncElasticsearch', return_value=es), \
                        patch.object(search_sync, 'full_reindex', reindex), patch('builtins.print'):
                    if failure:
                        with self.assertRaises(RuntimeError):
                            await reindex_search.main()
                    else:
                        await reindex_search.main()
                database.initialize.assert_not_awaited()
                database.close.assert_awaited_once()
                es.close.assert_awaited_once()
                self.assertIs(reindex.await_args.args[0], database)


@unittest.skipUnless(os.getenv('MYSQL_SEARCH_SYNC_TESTS') == '1', 'Set MYSQL_SEARCH_SYNC_TESTS=1 for a real out-of-order MySQL commit')
class MySQLOutboxCommitOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_unpublished_earlier_transaction_survives_later_sequence_ack(self):
        from app.config import load_environment
        from app.mysql import MySQLDatabase
        load_environment()
        name = 'heima_outbox_test_' + secrets.token_hex(8)
        self.enterContext(patch.dict(os.environ, SYNC_ENV | {'MYSQL_DATABASE': name, 'DATABASE_BACKEND': 'mysql'}))
        self.enterContext(fake_broker_modules())
        database = MySQLDatabase()
        def cleanup():
            if database.name != name or not name.startswith('heima_outbox_test_'):
                raise AssertionError('Refusing to delete a non-fixture database')
            with database.connection(include_database=False) as connection:
                connection.execute(f'DROP DATABASE IF EXISTS `{name}`')
        self.addCleanup(cleanup)
        await asyncio.to_thread(database.initialize, seed=False, create_schema=True)
        earlier = self.enterContext(database.connection())
        earlier.begin_transaction(serialized=False)
        first = earlier.execute('INSERT INTO product_sync_outbox(product_id) VALUES (9001)').lastrowid
        with database.connection() as later:
            second = later.execute('INSERT INTO product_sync_outbox(product_id) VALUES (9002)').lastrowid
        self.assertLess(first, second)
        published = []
        async def publish(message, **kwargs):
            published.append(json.loads(message.body))
            if earlier.in_transaction:
                earlier.execute('COMMIT')
            return FakeBasic.Ack()
        channel = SimpleNamespace(default_exchange=SimpleNamespace(publish=publish))
        adapted = SyncDatabaseAdapter(database)
        self.assertEqual(await search_sync.relay_once(adapted, channel, 'fixture-queue'), 1)
        with database.connection() as connection:
            remaining = connection.execute('SELECT seq FROM product_sync_outbox ORDER BY seq').fetchall()
        self.assertEqual([row['seq'] for row in remaining], [first])
        self.assertEqual(published, [{'product_ids': [9002]}])
        self.assertEqual(await search_sync.relay_once(adapted, channel, 'fixture-queue'), 1)
        self.assertEqual(published, [{'product_ids': [9002]}, {'product_ids': [9001]}])
        with database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM product_sync_outbox').fetchone()[0], 0)
