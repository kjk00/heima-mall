"""Redis session integration with isolated SQLite and an injectable async fake."""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import sqlite3
import time
import unittest
from unittest.mock import patch

from app.async_contract import SyncConnectionAdapter
from app.security import token_hash
from tests import test_session_persistence as persistence


COOKIES = persistence.COOKIES
IDENTIFIERS = persistence.IDENTIFIERS
PASSWORD = persistence.PASSWORD
LIFETIME = persistence.LIFETIME


class FakeSessionStore:
    """Retain injectable stale records and observe only synthetic session data."""
    mode = 'redis'

    def __init__(self, database):
        self.database = database
        self.entries = {}
        self.calls = []
        self.failures = set()
        self.failure_type = ConnectionError
        self.commit_observations = []
        self.stats = {'hits': 0, 'misses': 0, 'errors': 0}

    def record(self, operation, key, value=None):
        self.calls.append((operation, key, deepcopy(value)))
        if operation in self.failures:
            self.stats['errors'] += 1
            raise self.failure_type('Synthetic session cache unavailable')

    async def get(self, key):
        self.record('get', key)
        value = self.entries.get(key)
        self.stats['misses' if value is None else 'hits'] += 1
        return deepcopy(value)

    async def put(self, key, value):
        self.record('put', key, value)
        # A distinct connection sees only a durable registration/login/password
        # transaction, so a pre-commit cache publication remains observable.
        with self.database.connection() as connection:
            row = connection.execute(
                'SELECT user_id,client,expires_at FROM sessions WHERE token_hash=?',
                (key,)).fetchone()
        self.commit_observations.append((key, dict(row) if row else None, deepcopy(value)))
        self.entries[key] = deepcopy(value)

    async def delete(self, key):
        self.record('delete', key)
        self.entries.pop(key, None)

    async def close(self):
        self.calls.append(('close', None, None))


class _RedisSessionContract:
    # Share the frozen SQLite/account fixture without inheriting its seven
    # already-covered persistence tests into this integration suite.
    login = persistence._PersistentSessionContract.login
    login_all = persistence._PersistentSessionContract.login_all
    identity = persistence._PersistentSessionContract.identity
    sessions = persistence._PersistentSessionContract.sessions
    response_cookie = persistence._PersistentSessionContract.response_cookie

    def setUp(self):
        persistence._PersistentSessionContract.setUp(self)
        self.assertTrue(hasattr(self.application.state, 'session_store'),
                        'The HTTP application must provide an injectable session store')
        self.store = FakeSessionStore(self.database)
        self.application.state.session_store = self.store

    def cached_session(self, scope, user_id=None):
        name = COOKIES[scope]
        token = self.browser.cookies.get(name)
        self.assertTrue(token)
        key = token_hash(token)
        self.assertIn(key, self.store.entries)
        entry = self.store.entries[key]
        record = self.sessions()[key]
        expected = {'user_id': user_id if user_id is not None else IDENTIFIERS[scope],
                    'client': '' if scope == 'public' else 'admin-' + scope,
                    'expires_at': record['expires_at']}
        for field, value in expected.items():
            self.assertEqual(entry[field], value)
        for secret in ('password_hash', 'password', 'phone', 'token'):
            self.assertNotIn(secret, entry)
        self.assertNotIn(token, self.store.entries)
        return key, deepcopy(entry)

    def assert_committed_publications(self):
        self.assertTrue(self.store.commit_observations)
        for key, observed, published in self.store.commit_observations:
            with self.subTest(key=key):
                self.assertIsNotNone(observed, 'Cache publication preceded the durable DB commit')
                self.assertEqual(observed, {field: published[field]
                    for field in ('user_id', 'client', 'expires_at')})

    def assert_cookie_retained(self, scope, token, response):
        self.assertEqual(self.browser.cookies.get(COOKIES[scope]), token)
        for header, value in response['headers']:
            if header.lower() == 'set-cookie' and value.startswith(COOKIES[scope] + '='):
                self.assertNotIn('Max-Age=0', value)

    @contextmanager
    def intercept_database_execute(self, inspect_query):
        adapters = [SyncConnectionAdapter]
        if persistence.ASGI_AVAILABLE:
            from app.async_database import AsyncConnection
            adapters.append(AsyncConnection)
        with ExitStack() as patches:
            for adapter in adapters:
                original = adapter.execute

                async def intercepted(connection, sql, parameters=(), *, original=original):
                    inspect_query(connection, sql, parameters)
                    return await original(connection, sql, parameters)

                patches.enter_context(patch.object(adapter, 'execute', intercepted))
            yield

    def test_registration_login_and_password_change_never_read_metadata_after_commit(self):
        observations = []

        def reject_postcommit_metadata(connection, sql, parameters):
            normalized = ' '.join(sql.lower().split())
            if normalized.startswith('select user_id,client,expires_at from sessions'):
                explicit = (connection.connection.in_transaction
                            if isinstance(connection, SyncConnectionAdapter) else connection.explicit)
                observations.append(bool(explicit))
                if not explicit:
                    raise sqlite3.OperationalError('Synthetic post-commit database failure')

        with self.intercept_database_execute(reject_postcommit_metadata):
            registered = self.request('POST', '/api/auth/register', {
                'phone': '13900000004', 'name': '合成提交后故障用户', 'password': PASSWORD,
            })
            self.assertEqual(registered['status'], 201, registered)
            registered_cookie = self.response_cookie(registered, COOKIES['public'])
            self.assertEqual(registered_cookie['max-age'], str(LIFETIME))
            self.assertTrue(registered_cookie['httponly'])
            self.cached_session('public', user_id=registered['json']['id'])
            saved = self.login_all()
            for scope, name in COOKIES.items():
                with self.subTest(operation='change_password', scope=scope):
                    changed = self.request('POST', '/api/settings/password', {
                        'old_password': PASSWORD,
                        'new_password': 'synthetic-postcommit-new-password',
                    }, scope=None if scope == 'public' else scope)
                    self.assertEqual(changed['status'], 200, changed)
                    cookie = self.response_cookie(changed, name)
                    self.assertNotEqual(cookie.value, saved[name])
                    self.assertEqual(cookie['max-age'], str(LIFETIME))
                    self.assertTrue(cookie['httponly'])
                    self.cached_session(scope)
                    self.identity(scope)
        self.assertEqual(len(observations), 7)
        self.assertTrue(all(observations))
        self.assert_committed_publications()

    def test_hot_redis_does_not_authorize_when_database_identity_validation_fails(self):
        saved = self.login_all()
        cached = deepcopy(self.store.entries)
        rejected = []

        def fail_authoritative_identity(connection, sql, parameters):
            normalized = ' '.join(sql.lower().split())
            if normalized.startswith('select u.') and 'from sessions s join users u' in normalized:
                rejected.append(parameters[0])
                raise sqlite3.OperationalError('Synthetic private database connection details')

        with self.intercept_database_execute(fail_authoritative_identity):
            for scope, name in COOKIES.items():
                with self.subTest(scope=scope):
                    result = self.identity(scope, expected=503)
                    self.assert_cookie_retained(scope, saved[name], result)
                    self.assertNotIn('id', result['json'])
                    self.assertNotIn('Synthetic private', str(result['json']))
                    self.assertIn(token_hash(saved[name]), rejected)
        self.assertEqual(self.store.entries, cached)
        self.assertGreaterEqual(self.store.stats['hits'], len(COOKIES))
        for scope in COOKIES:
            self.identity(scope)

    def test_three_logins_publish_committed_seven_day_sessions_using_only_hashed_keys(self):
        for scope in COOKIES:
            with self.subTest(scope=scope):
                before = int(time.time())
                response = self.login(scope)
                after = int(time.time())
                cookie = self.response_cookie(response, COOKIES[scope])
                self.assertEqual(cookie['max-age'], str(LIFETIME))
                self.assertTrue(cookie['httponly'])
                key, entry = self.cached_session(scope)
                self.assertTrue(any(operation == 'put' and called_key == key
                    for operation, called_key, _ in self.store.calls))
                self.assertGreaterEqual(entry['expires_at'], before + LIFETIME)
                self.assertLessEqual(entry['expires_at'], after + LIFETIME)
        self.assert_committed_publications()

    def test_registration_publishes_only_after_its_session_commit(self):
        result = self.request('POST', '/api/auth/register', {
            'phone': '13900000004', 'name': '合成Redis会话用户', 'password': PASSWORD,
        })
        self.assertEqual(result['status'], 201, result)
        self.cached_session('public', user_id=result['json']['id'])
        self.assert_committed_publications()
        current = self.request('GET', '/api/auth/me')
        self.assertEqual(current['status'], 200, current)
        self.assertEqual(current['json']['id'], result['json']['id'])

    def test_every_authenticated_scope_reads_redis_and_rechecks_live_database_profile(self):
        self.login_all()
        self.store.calls.clear()
        with self.database.connection() as connection:
            connection.execute("UPDATE users SET name='合成更新后的名称' WHERE id IN (1,2,3)")
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                result = self.identity(scope)
                self.assertEqual(result['json']['name'], '合成更新后的名称')
                key = token_hash(self.browser.cookies.get(name))
                self.assertTrue(any(operation == 'get' and called_key == key
                    for operation, called_key, _ in self.store.calls))

    def test_missing_redis_records_refill_from_db_without_extending_session_deadlines(self):
        saved = self.login_all()
        expected = deepcopy(self.store.entries)
        self.store.entries.clear()
        self.store.calls.clear()
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                result = self.identity(scope)
                self.assert_cookie_retained(scope, saved[name], result)
                key, entry = self.cached_session(scope)
                self.assertEqual(entry, expected[key])
                self.assertTrue(any(operation == 'put' and called_key == key
                    for operation, called_key, _ in self.store.calls))
        self.assert_committed_publications()

    def test_redis_read_and_write_failures_preserve_cookie_and_database_login(self):
        self.store.failures.update(('get', 'put'))
        saved = self.login_all()
        self.assertEqual(self.store.entries, {})
        for failure_type in (ConnectionError, TimeoutError, OSError):
            self.store.failure_type = failure_type
            for scope, name in COOKIES.items():
                with self.subTest(error=failure_type.__name__, scope=scope):
                    result = self.identity(scope)
                    self.assert_cookie_retained(scope, saved[name], result)
        self.store.failures.clear()
        for scope in COOKIES:
            self.identity(scope)
            self.cached_session(scope)

    def test_expired_database_session_rejects_future_dated_redis_entry(self):
        saved = self.login_all()
        self.assertTrue(all(entry['expires_at'] > time.time() for entry in self.store.entries.values()))
        with self.database.connection() as connection:
            connection.execute('UPDATE sessions SET expires_at=?', (int(time.time()) - 1,))
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                self.identity(scope, expected=401, headers={'Cookie': name + '=' + saved[name]})

    def test_stale_redis_expiration_cannot_discard_a_still_valid_database_session(self):
        saved = self.login_all()
        for entry in self.store.entries.values():
            entry['expires_at'] = int(time.time()) - 1
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                result = self.identity(scope)
                self.assert_cookie_retained(scope, saved[name], result)
                _, entry = self.cached_session(scope)
                self.assertGreater(entry['expires_at'], time.time())

    def test_logout_deletes_cache_and_stale_redis_replay_cannot_restore_authority(self):
        saved = self.login_all()
        stale = deepcopy(self.store.entries)
        remaining = set(COOKIES)
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                key = token_hash(saved[name])
                result = self.request('POST', '/api/auth/logout',
                    scope=None if scope == 'public' else scope)
                self.assertEqual(result['status'], 200, result)
                self.assertTrue(any(operation == 'delete' and called_key == key
                    for operation, called_key, _ in self.store.calls))
                self.assertNotIn(key, self.store.entries)
                self.assertNotIn(key, self.sessions())
                self.store.entries[key] = deepcopy(stale[key])
                remaining.remove(scope)
                replay = self.new_browser(saved)
                for other in COOKIES:
                    self.identity(other, browser=replay, expected=200 if other in remaining else 401)

    def test_failed_redis_delete_cannot_prevent_durable_logout_or_authorize_old_cookie(self):
        saved = self.login_all()
        self.store.failures.add('delete')
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                key = token_hash(saved[name])
                result = self.request('POST', '/api/auth/logout',
                    scope=None if scope == 'public' else scope)
                self.assertEqual(result['status'], 200, result)
                self.assertEqual(self.response_cookie(result, name)['max-age'], '0')
                self.assertNotIn(key, self.sessions())
                self.assertIn(key, self.store.entries)
                self.identity(scope, browser=self.new_browser(saved), expected=401)

    def test_password_change_publishes_replacement_and_rejects_stale_previous_session(self):
        saved = self.login_all()
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                old_key = token_hash(saved[name])
                stale = deepcopy(self.store.entries[old_key])
                result = self.request('POST', '/api/settings/password', {
                    'old_password': PASSWORD, 'new_password': 'synthetic-new-redis-password',
                }, scope=None if scope == 'public' else scope)
                self.assertEqual(result['status'], 200, result)
                self.assertNotEqual(self.browser.cookies.get(name), saved[name])
                self.cached_session(scope)
                self.assertNotIn(old_key, self.sessions())
                self.store.entries[old_key] = stale
                self.identity(scope, browser=self.new_browser(saved), expected=401)
                self.identity(scope)
        self.assert_committed_publications()

    def test_disabled_database_accounts_are_not_authorized_by_live_cached_sessions(self):
        self.login_all()
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_active=0 WHERE id IN (1,2,3)')
        for scope in COOKIES:
            with self.subTest(scope=scope):
                self.identity(scope, expected=403)

    def test_cached_admin_role_never_overrides_live_role_and_scope_changes(self):
        self.login_all()
        for changes in ({'role': 'customer'}, {'is_super_admin': 1}, {'store_id': None}):
            with self.subTest(changes=changes):
                with self.database.connection() as connection:
                    connection.execute("UPDATE users SET role='admin',is_super_admin=0,store_id=2 WHERE id=2")
                    assignments = ','.join(field + '=?' for field in changes)
                    connection.execute('UPDATE users SET ' + assignments + ' WHERE id=2', tuple(changes.values()))
                self.identity('store', expected=403)
                self.identity('public')
                self.identity('super')
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_super_admin=0,store_id=2 WHERE id=3')
        self.identity('super', expected=403)
        self.identity('public')

    def test_cross_scope_tokens_cannot_authenticate_or_delete_source_cache_entries(self):
        saved = self.login_all()
        expected = deepcopy(self.store.entries)
        records = self.sessions()
        for source, source_name in COOKIES.items():
            for target, target_name in COOKIES.items():
                if source == target:
                    continue
                with self.subTest(source=source, target=target):
                    forged = self.new_browser()
                    headers = {'Cookie': target_name + '=' + saved[source_name]}
                    self.identity(target, browser=forged, expected=401, headers=headers)
                    result = self.request('POST', '/api/auth/logout',
                        scope=None if target == 'public' else target, browser=forged, headers=headers)
                    self.assertEqual(result['status'], 200, result)
                    key = token_hash(saved[source_name])
                    self.assertEqual(self.store.entries.get(key), expected[key])
                    self.assertEqual(self.sessions(), records)
        for scope in COOKIES:
            self.identity(scope)

    def test_poisoned_cache_identity_and_scope_are_replaced_without_mutating_database(self):
        self.login_all()
        records = self.sessions()
        for scope, name in COOKIES.items():
            key = token_hash(self.browser.cookies.get(name))
            self.store.entries[key] = {'user_id': 3 if scope != 'super' else 1,
                'client': 'admin-super' if scope != 'super' else '',
                'expires_at': int(time.time()) + 10 * LIFETIME,
                'role': 'admin', 'is_super_admin': 1, 'is_active': 1}
        for scope in COOKIES:
            with self.subTest(scope=scope):
                result = self.identity(scope)
                self.assertEqual(result['json']['role'], 'customer' if scope == 'public' else 'admin')
                self.assertEqual(bool(result['json']['is_super_admin']), scope == 'super')
                self.cached_session(scope)
        self.assertEqual(self.sessions(), records)


class WSGIRedisSessionTests(_RedisSessionContract, unittest.TestCase):
    open_application = persistence.WSGIPersistentSessionTests.open_application
    new_browser = persistence.WSGIPersistentSessionTests.new_browser
    request = persistence.WSGIPersistentSessionTests.request


@unittest.skipUnless(persistence.ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class FastAPIRedisSessionTests(_RedisSessionContract, unittest.TestCase):
    open_application = persistence.FastAPIPersistentSessionTests.open_application
    new_browser = persistence.FastAPIPersistentSessionTests.new_browser
    request = persistence.FastAPIPersistentSessionTests.request


if __name__ == '__main__':
    unittest.main()
