"""Redis session metadata tests use fake clients only; no external services."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from app.sessions import SessionStore, from_environment
from app.cache import RedisBackend

TOKEN_HASH = hashlib.sha256(b'synthetic-cookie-token').hexdigest()
PRIVATE_ERROR = 'redis://synthetic-user:private-pass@private-host:6379/2?token=' + TOKEN_HASH


class Clock:
    wall = 1_800_000_000.25
    monotonic = 10.0


class Memory:
    def __init__(self):
        self.values = {}
        self.calls = []
        self.failure = None
        self.closed = False
        self.put_result = True
        self.delete_result = None
        self.thread_ids = []

    def result(self, method, *arguments):
        if self.failure is not None:
            raise self.failure
        if method == 'get':
            row = self.values.get(arguments[0])
            return row[0] if row is not None else None
        if method == 'put':
            key, raw, ttl = arguments
            self.values[key] = (raw, ttl)
            return self.put_result
        if method == 'delete':
            removed = int(self.values.pop(arguments[0], None) is not None)
            return self.delete_result if self.delete_result is not None else removed
        if method == 'close':
            self.closed = True
            return None
        raise AssertionError('Unexpected fake command')


class SyncBackend(Memory):
    """Match RedisBackend: close is available on client, not backend."""
    def __init__(self):
        super().__init__()
        self.gate = None
        self.started = threading.Event()
        backend = self
        class Client:
            def close(self):
                return backend.invoke('close')
        self.client = Client()

    def invoke(self, method, *arguments):
        self.calls.append((method, arguments))
        self.thread_ids.append(threading.get_ident())
        self.started.set()
        if self.gate is not None:
            self.gate.wait(timeout=2)
        return self.result(method, *arguments)

    def get(self, key):
        return self.invoke('get', key)

    def put(self, key, raw, ttl):
        return self.invoke('put', key, raw, ttl)

    def command(self, method, *arguments):
        return self.invoke(method, *arguments)


class AsyncBackend(Memory):
    def __init__(self):
        super().__init__()
        self.gate = None
        self.started = asyncio.Event()

    async def invoke(self, method, *arguments):
        self.calls.append((method, arguments))
        self.thread_ids.append(threading.get_ident())
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        return self.result(method, *arguments)

    async def get(self, key):
        return await self.invoke('get', key)

    async def put(self, key, raw, ttl):
        return await self.invoke('put', key, raw, ttl)

    async def command(self, method, *arguments):
        return await self.invoke(method, *arguments)

    async def close(self):
        return await self.invoke('close')


class StoreContract:
    asynchronous = False
    backend_class = SyncBackend

    def setUp(self):
        self.clock = Clock()
        self.backend = self.backend_class()
        self.store = SessionStore('/private/tmp/synthetic-session.db', self.backend,
            asynchronous=self.asynchronous, clock=lambda:self.clock.wall,
            monotonic=lambda:self.clock.monotonic)
        self.metadata = dict(user_id=7, client='web', expires_at=1_800_000_060)
        self.key = self.store.namespace + ':' + TOKEN_HASH

    def envelope(self, **changes):
        return dict(v=1, kind='legacy', **self.metadata, **changes)

    async def asyncTearDown(self):
        self.backend.failure = None
        if self.backend.gate is not None:
            self.backend.gate.set()
        await self.store.close()

    async def test_round_trip_uses_only_minimal_metadata_and_no_plain_cookie(self):
        self.assertTrue(await self.store.put(TOKEN_HASH, self.metadata))
        raw, ttl = self.backend.values[self.key]
        self.assertEqual(json.loads(raw), self.envelope())
        self.assertLessEqual(len(raw.encode()), 1024)
        self.assertNotIn('synthetic-cookie-token', self.key + raw)
        self.assertNotIn(TOKEN_HASH, raw)
        self.assertEqual(ttl, 59)
        self.assertEqual(await self.store.get(TOKEN_HASH), self.metadata)
        self.assertEqual(self.store.snapshot(), dict(mode='redis', status='available',
            hits=1, misses=0, failures=0, writes=1))
        main_thread = threading.get_ident()
        self.assertTrue(all((value == main_thread) == self.asynchronous
                            for value in self.backend.thread_ids))

    async def test_ttl_uses_absolute_deadline_and_reads_do_not_extend_it(self):
        self.assertTrue(await self.store.put(TOKEN_HASH, self.metadata))
        self.clock.wall += 10
        self.assertEqual(await self.store.get(TOKEN_HASH), self.metadata)
        self.assertEqual(self.backend.values[self.key][1], 59)
        self.assertEqual([call[0] for call in self.backend.calls], ['put', 'get'])
        self.assertTrue(await self.store.put(TOKEN_HASH, self.metadata))
        raw, ttl = self.backend.values[self.key]
        self.assertEqual(ttl, 49)
        self.assertEqual(json.loads(raw)['expires_at'], self.metadata['expires_at'])

    async def test_less_than_one_remaining_second_is_not_rounded_up(self):
        self.clock.wall = self.metadata['expires_at'] - 0.75
        self.assertFalse(await self.store.put(TOKEN_HASH, self.metadata))
        self.assertFalse(self.backend.calls)

    async def test_expired_entries_are_rejected_even_if_redis_keeps_them(self):
        self.backend.values[self.key] = (json.dumps(self.envelope()), 99999)
        self.clock.wall = self.metadata['expires_at']
        self.assertIsNone(await self.store.get(TOKEN_HASH))
        self.assertFalse(await self.store.put(TOKEN_HASH, self.metadata))
        self.assertEqual(self.store.snapshot()['misses'], 1)

    async def test_all_existing_legacy_client_scopes_are_preserved(self):
        for client in ('', 'web', 'admin-store', 'admin-super'):
            with self.subTest(client=client):
                metadata = dict(self.metadata, client=client)
                self.assertTrue(await self.store.put(TOKEN_HASH, metadata))
                self.assertEqual(await self.store.get(TOKEN_HASH), metadata)

    async def test_invalid_keys_never_reach_redis(self):
        for token in (None, 1, [], {}, b'a' * 64, '', 'a' * 63, 'a' * 65,
                      'g' * 64, 'a' * 63 + ':', 'a' * 64 + '\n', 'raw-cookie-token'):
            with self.subTest(token_type=type(token).__name__):
                self.assertIsNone(await self.store.get(token))
                self.assertFalse(await self.store.put(token, self.metadata))
                self.assertFalse(await self.store.delete(token))
        self.assertFalse(self.backend.calls)

    async def test_uppercase_hex_canonicalizes_to_same_key(self):
        self.assertTrue(await self.store.put(TOKEN_HASH.upper(), self.metadata))
        self.assertEqual(await self.store.get(TOKEN_HASH), self.metadata)
        self.assertEqual(set(self.backend.values), {self.key})

    async def test_invalid_or_sensitive_metadata_is_never_written(self):
        invalid = [None, [], 'metadata', {}, dict(self.metadata, password='private'),
            dict(self.metadata, role='admin'), dict(self.metadata, phone='13900139000'),
            dict(self.metadata, token='raw-cookie'), dict(self.metadata, v=1),
            dict(self.metadata, kind='jwt')]
        for name, values in {'user_id':[True, False, 0, -1, 7.0, '7', 1 << 63],
                'expires_at':[True, 0, -1, 1.5, float('inf'), float('nan'), '99999', 10 ** 100],
                'client':[True, None, 1, [], {}, 'jwt', 'admin', 'x' * 1025]}.items():
            invalid.extend(dict(self.metadata, **{name:value}) for value in values)
        for value in invalid:
            self.assertFalse(await self.store.put(TOKEN_HASH, value))
        self.assertFalse(self.backend.calls)

    async def test_corrupt_oversized_and_extra_field_cache_values_are_misses(self):
        invalid = [None, {}, 4, b'\xff', '{not-json', 'null', '[]', 'true',
            ' ' * 1025, json.dumps(dict(self.envelope(), password='private')),
            json.dumps(dict(self.envelope(), role='admin')),
            json.dumps(dict(self.envelope(), v=True)),
            json.dumps(dict(self.envelope(), v=2)),
            json.dumps(dict(self.envelope(), kind='jwt')),
            json.dumps(dict(self.envelope(), user_id=True)),
            json.dumps(dict(self.envelope(), client='admin')),
            json.dumps(dict(self.envelope(), expires_at=1.5)),
            json.dumps(dict(self.envelope(), expires_at=10 ** 100)),
            '{"v":2,' + json.dumps(self.envelope())[1:]]
        for raw in invalid:
            self.backend.values[self.key] = (raw, 60)
            self.assertIsNone(await self.store.get(TOKEN_HASH))
        self.assertEqual(self.store.snapshot()['hits'], 0)
        self.assertEqual(self.store.snapshot()['failures'], 0)

    async def test_miss_and_returned_metadata_do_not_mutate_cached_values(self):
        self.assertIsNone(await self.store.get(TOKEN_HASH))
        await self.store.put(TOKEN_HASH, self.metadata)
        cached = await self.store.get(TOKEN_HASH)
        cached['user_id'] = 999
        self.assertEqual(await self.store.get(TOKEN_HASH), self.metadata)
        self.assertEqual(self.store.snapshot()['misses'], 1)

    async def test_delete_is_real_idempotent_and_scope_local(self):
        await self.store.put(TOKEN_HASH, self.metadata)
        other_hash = 'b' * 64
        await self.store.put(other_hash, dict(self.metadata, client='admin-store'))
        self.assertTrue(await self.store.delete(TOKEN_HASH))
        self.assertTrue(await self.store.delete(TOKEN_HASH))
        self.assertIsNone(await self.store.get(TOKEN_HASH))
        self.assertIsNotNone(await self.store.get(other_hash))
        self.assertEqual([call[0] for call in self.backend.calls].count('delete'), 2)

    async def test_exception_is_safe_no_retry_and_circuit_opens_for_thirty_seconds(self):
        self.backend.failure = RuntimeError(PRIVATE_ERROR)
        with self.assertLogs('app.sessions', level='WARNING') as captured:
            self.assertIsNone(await self.store.get(TOKEN_HASH))
            self.assertIsNone(await self.store.get(TOKEN_HASH))
            self.assertFalse(await self.store.put(TOKEN_HASH, self.metadata))
            self.assertFalse(await self.store.delete(TOKEN_HASH))
        self.assertEqual(len(self.backend.calls), 1)
        text = json.dumps(captured.output) + json.dumps(self.store.snapshot())
        for secret in (PRIVATE_ERROR, TOKEN_HASH, 'private-pass', 'private-host', 'synthetic-user'):
            self.assertNotIn(secret, text)
        self.assertEqual(self.store.snapshot()['failures'], 1)
        self.assertEqual(self.store.snapshot()['status'], 'degraded')
        self.clock.monotonic += 29.99
        self.assertIsNone(await self.store.get(TOKEN_HASH))
        self.assertEqual(len(self.backend.calls), 1)
        self.clock.monotonic += 0.02
        self.backend.failure = None
        self.assertTrue(await self.store.put(TOKEN_HASH, self.metadata))
        self.assertEqual(self.store.snapshot()['status'], 'available')

    async def test_write_and_delete_errors_fail_closed(self):
        self.backend.failure = OSError(PRIVATE_ERROR)
        with self.assertLogs('app.sessions', level='WARNING'):
            self.assertFalse(await self.store.put(TOKEN_HASH, self.metadata))
        self.clock.monotonic += 31
        with self.assertLogs('app.sessions', level='WARNING'):
            self.assertFalse(await self.store.delete(TOKEN_HASH))
        self.assertEqual(self.store.snapshot()['writes'], 0)
        self.assertEqual(self.store.snapshot()['failures'], 2)

    async def test_malformed_backend_write_results_are_not_reported_as_success(self):
        self.backend.put_result = False
        with self.assertLogs('app.sessions', level='WARNING'):
            self.assertFalse(await self.store.put(TOKEN_HASH, self.metadata))
        self.clock.monotonic += 31
        self.backend.delete_result = 'unexpected'
        with self.assertLogs('app.sessions', level='WARNING'):
            self.assertFalse(await self.store.delete(TOKEN_HASH))
        self.assertEqual(self.store.snapshot()['failures'], 2)

    async def test_cancelled_error_is_never_converted_to_a_cache_miss(self):
        self.backend.failure = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.store.get(TOKEN_HASH)
        self.assertEqual(self.store.snapshot()['failures'], 0)

    async def test_close_releases_backend_once_and_blocks_future_operations(self):
        await self.store.close()
        await self.store.close()
        self.assertTrue(self.backend.closed)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertIsNone(await self.store.get(TOKEN_HASH))
        self.assertFalse(await self.store.put(TOKEN_HASH, self.metadata))
        self.assertFalse(await self.store.delete(TOKEN_HASH))
        self.assertEqual(self.store.snapshot()['status'], 'closed')

    async def test_close_cancellation_propagates(self):
        self.backend.failure = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.store.close()
        self.assertEqual(self.store.snapshot()['failures'], 0)

    async def test_snapshot_is_a_copy_and_has_no_connection_details(self):
        snapshot = self.store.snapshot()
        self.assertEqual(set(snapshot), {'mode', 'status', 'hits', 'misses', 'failures', 'writes'})
        snapshot['hits'] = -100
        self.assertEqual(self.store.snapshot()['hits'], 0)


class SyncSessionStoreTests(StoreContract, unittest.IsolatedAsyncioTestCase):
    async def test_synchronous_stall_is_bounded_for_caller_and_does_not_retry(self):
        self.backend.gate = threading.Event()
        try:
            before = time.monotonic()
            with self.assertLogs('app.sessions', level='WARNING'):
                self.assertIsNone(await self.store.get(TOKEN_HASH))
            self.assertLess(time.monotonic() - before, 0.35)
            self.assertEqual(len(self.backend.calls), 1)
            self.assertIsNone(await self.store.get(TOKEN_HASH))
            self.assertEqual(len(self.backend.calls), 1)
        finally:
            self.backend.gate.set()


class AsyncSessionStoreTests(StoreContract, unittest.IsolatedAsyncioTestCase):
    asynchronous = True
    backend_class = AsyncBackend

    async def test_async_stall_is_cancelled_at_budget_without_retry(self):
        self.backend.gate = asyncio.Event()
        before = time.monotonic()
        with self.assertLogs('app.sessions', level='WARNING'):
            self.assertIsNone(await self.store.get(TOKEN_HASH))
        self.assertLess(time.monotonic() - before, 0.35)
        self.assertEqual(len(self.backend.calls), 1)
        self.assertIsNone(await self.store.get(TOKEN_HASH))
        self.assertEqual(len(self.backend.calls), 1)

    async def test_external_task_cancellation_is_not_counted_as_redis_failure(self):
        self.backend.gate = asyncio.Event()
        task = asyncio.create_task(self.store.get(TOKEN_HASH))
        await self.backend.started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.store.snapshot()['failures'], 0)


class SessionStoreConfigurationTests(unittest.TestCase):
    def test_wsgi_timeout_does_not_wait_for_default_executor_shutdown(self):
        backend = SyncBackend()
        clock = Clock()
        store = SessionStore('/private/tmp/synthetic-wsgi-stalled-session.db', backend,
            clock=lambda:clock.wall, monotonic=lambda:clock.monotonic)
        original = backend.get
        started = threading.Event()
        def stalled(key):
            started.set()
            time.sleep(0.6)
            return original(key)
        backend.get = stalled
        try:
            before = time.monotonic()
            with self.assertLogs('app.sessions', level='WARNING'):
                self.assertIsNone(asyncio.run(store.get(TOKEN_HASH)))
            self.assertTrue(started.is_set())
            self.assertLess(time.monotonic() - before, 0.35)
            self.assertIsNone(asyncio.run(store.get(TOKEN_HASH)))
            # A fresh loop can use the same store while the timed-out worker
            # is still finishing; it has no default-executor shutdown join.
            backend.get = original
            clock.monotonic += 31
            metadata = dict(user_id=7, client='web', expires_at=1_800_000_060)
            self.assertTrue(asyncio.run(store.put(TOKEN_HASH, metadata)))
            self.assertEqual(asyncio.run(store.get(TOKEN_HASH)), metadata)
        finally:
            asyncio.run(store.close())

    def test_wsgi_backend_survives_consecutive_independent_asyncio_run_calls(self):
        backend = SyncBackend()
        store = SessionStore('/private/tmp/synthetic-wsgi-session.db', backend)
        metadata = dict(user_id=7, client='web', expires_at=int(time.time()) + 60)
        try:
            for _ in range(4):
                self.assertTrue(asyncio.run(store.put(TOKEN_HASH, metadata)))
                self.assertEqual(asyncio.run(store.get(TOKEN_HASH)), metadata)
                self.assertTrue(asyncio.run(store.delete(TOKEN_HASH)))
                self.assertIsNone(asyncio.run(store.get(TOKEN_HASH)))
        finally:
            asyncio.run(store.close())
        self.assertTrue(backend.closed)
        self.assertEqual(store.snapshot()['hits'], 4)
        self.assertEqual(store.snapshot()['failures'], 0)

    def test_namespace_hashes_full_resolved_database_path_and_token_digest(self):
        path = Path('/private/tmp/synthetic-session.db')
        store = SessionStore(path)
        digest = hashlib.sha256(str(path.resolve()).encode()).hexdigest()
        self.assertEqual(store.namespace, 'heima:session:' + digest)
        self.assertEqual(store._key(TOKEN_HASH), 'heima:session:' + digest + ':' + TOKEN_HASH)
        self.assertEqual(SessionStore(path.parent / 'sub/../synthetic-session.db').namespace, store.namespace)
        self.assertNotEqual(SessionStore(path.with_name('another.db')).namespace, store.namespace)
        self.assertNotIn(str(path), store.namespace)
        self.assertNotIn('heima:catalog:', store.namespace)

    def test_explicit_empty_session_url_disables_catalog_redis_fallback(self):
        with (patch.dict('os.environ', {'SESSION_REDIS_URL':'  ', 'REDIS_URL':'redis://synthetic'}, clear=True),
                patch('app.sessions.RedisBackend') as backend):
            store = from_environment('/private/tmp/session.db')
        backend.assert_not_called()
        self.assertIsNone(store.backend)
        self.assertEqual(store.snapshot()['mode'], 'database')
        self.assertEqual(store.snapshot()['status'], 'disabled')

    def test_missing_session_url_uses_existing_redis_setting(self):
        fake = SyncBackend()
        with (patch.dict('os.environ', {'REDIS_URL':'redis://synthetic'}, clear=True),
                patch('app.sessions.RedisBackend', return_value=fake) as backend):
            store = SessionStore.from_environment('/private/tmp/session.db')
        backend.assert_called_once_with('redis://synthetic')
        self.assertIs(store.backend, fake)
        self.assertEqual(store.snapshot()['mode'], 'redis')

    def test_specific_session_url_wins_and_selects_async_backend(self):
        fake = AsyncBackend()
        with (patch.dict('os.environ', {'REDIS_URL':'redis://unused', 'SESSION_REDIS_URL':' redis://synthetic '}, clear=True),
                patch('app.async_cache.AsyncRedisBackend', return_value=fake) as backend,
                patch('app.sessions.RedisBackend') as sync_backend):
            store = from_environment('/private/tmp/session.db', asynchronous=True)
        backend.assert_called_once_with('redis://synthetic')
        sync_backend.assert_not_called()
        self.assertIs(store.backend, fake)
        self.assertTrue(store.asynchronous)

    def test_unset_redis_does_not_initialize_any_backend(self):
        with patch.dict('os.environ', {}, clear=True), patch('app.sessions.RedisBackend') as backend:
            store = from_environment('/private/tmp/session.db')
        backend.assert_not_called()
        self.assertEqual(store.snapshot()['status'], 'disabled')

    def test_bad_backend_configuration_is_logged_without_uri_or_exception_details(self):
        with (patch.dict('os.environ', {'SESSION_REDIS_URL':PRIVATE_ERROR}, clear=True),
                patch('app.sessions.RedisBackend', side_effect=ValueError(PRIVATE_ERROR)),
                self.assertLogs('app.sessions', level='WARNING') as captured):
            store = from_environment('/private/tmp/session.db')
        text = json.dumps(captured.output) + json.dumps(store.snapshot())
        self.assertNotIn(PRIVATE_ERROR, text)
        self.assertNotIn('private-pass', text)
        self.assertEqual(store.snapshot()['status'], 'degraded')
        self.assertEqual(store.snapshot()['failures'], 1)


@unittest.skipUnless(os.getenv('SESSION_STORE_REDIS_TEST_URL'),
    'Set SESSION_STORE_REDIS_TEST_URL explicitly for isolated real Redis smoke tests')
class RealRedisSessionStoreTests(unittest.TestCase):
    """Optional live checks touch two unique keys, never scan or flush Redis.

    Example: SESSION_STORE_REDIS_TEST_URL=redis://127.0.0.1:6379/15 \
      .venv/bin/python -m pytest -q tests/test_session_store.py
    The setting is deliberately independent of production REDIS_URL.
    """

    def synthetic_case(self):
        path = '/private/tmp/heima-session-smoke-' + uuid.uuid4().hex + '.db'
        digest = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
        metadata = dict(user_id=7, client='web', expires_at=int(time.time()) + 45)
        return path, digest, metadata

    def test_sync_redis_get_ttl_delete_across_wsgi_event_loops(self):
        path, digest, metadata = self.synthetic_case()
        backend = RedisBackend(os.environ['SESSION_STORE_REDIS_TEST_URL'])
        store = SessionStore(path, backend)
        key = store.namespace + ':' + digest
        try:
            for _ in range(3):
                self.assertTrue(asyncio.run(store.put(digest, metadata)))
                self.assertEqual(asyncio.run(store.get(digest)), metadata)
                checked_at = int(time.time())
                ttl = backend.command('ttl', key)
                self.assertGreater(ttl, 0)
                self.assertLessEqual(ttl, metadata['expires_at'] - checked_at)
            self.assertTrue(asyncio.run(store.delete(digest)))
            self.assertIsNone(asyncio.run(store.get(digest)))
            self.assertEqual(backend.command('ttl', key), -2)
        finally:
            try:
                backend.command('delete', key)
            finally:
                asyncio.run(store.close())

    def test_native_async_redis_get_ttl_delete(self):
        from app.async_cache import AsyncRedisBackend
        async def exercise():
            path, digest, metadata = self.synthetic_case()
            backend = AsyncRedisBackend(os.environ['SESSION_STORE_REDIS_TEST_URL'])
            store = SessionStore(path, backend, asynchronous=True)
            key = store.namespace + ':' + digest
            try:
                self.assertTrue(await store.put(digest, metadata))
                self.assertEqual(await store.get(digest), metadata)
                checked_at = int(time.time())
                ttl = await backend.command('ttl', key)
                self.assertGreater(ttl, 0)
                self.assertLessEqual(ttl, metadata['expires_at'] - checked_at)
                self.assertTrue(await store.delete(digest))
                self.assertIsNone(await store.get(digest))
                self.assertEqual(await backend.command('ttl', key), -2)
            finally:
                try:
                    await backend.command('delete', key)
                finally:
                    await store.close()
        asyncio.run(exercise())


if __name__ == '__main__':
    unittest.main()
