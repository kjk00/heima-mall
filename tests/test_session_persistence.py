"""Persistent password-session contract using synthetic accounts and temporary SQLite."""
from contextlib import ExitStack
from http.cookies import SimpleCookie
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.database import Database
from app.security import hash_password, token_hash
from app.server import MallApplication
from tests.client import Client


ASGI_AVAILABLE = all(importlib.util.find_spec(name) for name in
    ('fastapi', 'httpx', 'sqlalchemy', 'aiosqlite', 'greenlet'))
LIFETIME = 7 * 24 * 60 * 60
PASSWORD = 'synthetic-persistent-session-password'
COOKIES = {'public': 'heima_session', 'store': 'heima_store_session',
           'super': 'heima_super_session'}
IDENTIFIERS = {'public': 1, 'store': 2, 'super': 3}


class _PersistentSessionContract:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'DATABASE_BACKEND': 'sqlite', 'COOKIE_SECURE': '0',
        }, clear=True))
        self.enterContext(patch('app.mysql.MySQLDatabase.__init__',
            side_effect=AssertionError('MySQL is forbidden in isolated session tests')))
        self.enterContext(patch('socket.create_connection',
            side_effect=AssertionError('External connections are forbidden in session tests')))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-persistent-session-'))
        self.path = Path(directory) / 'synthetic.db'
        self.runtime = ExitStack()
        self.addCleanup(lambda: self.runtime.close())
        self.open_application()
        self.database = Database(self.path)
        encoded = hash_password(PASSWORD)
        with self.database.connection() as connection:
            for scope, user_id in IDENTIFIERS.items():
                connection.execute(
                    'INSERT INTO users(id,phone,name,password_hash,role,store_id,is_super_admin) '
                    'VALUES (?,?,?,?,?,?,?)',
                    (user_id, f'139{user_id:08d}', '合成持久会话用户', encoded,
                     'customer' if scope == 'public' else 'admin',
                     2 if scope == 'store' else None, int(scope == 'super')))

    def open_application(self):
        raise NotImplementedError

    def new_browser(self, cookies=None):
        raise NotImplementedError

    def request(self, method, path, payload=None, *, scope=None, browser=None, headers=None):
        raise NotImplementedError

    def restart(self):
        self.runtime.close()
        self.runtime = ExitStack()
        self.open_application()

    def login(self, scope):
        selected = None if scope == 'public' else scope
        response = self.request('GET', '/api/auth/captcha', scope=selected)
        self.assertEqual(response['status'], 200, response)
        captcha = response['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                      (captcha['captcha_id'],)).fetchone()[0]
        route = '/api/auth/login' if scope == 'public' else f'/api/admin/auth/{scope}-login'
        result = self.request('POST', route, {
            'phone': f'139{IDENTIFIERS[scope]:08d}', 'password': PASSWORD,
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        }, scope=selected)
        self.assertEqual(result['status'], 200, result)
        self.assertEqual(result['json']['id'], IDENTIFIERS[scope])
        return result

    def login_all(self):
        for scope in COOKIES:
            self.login(scope)
        return {name: self.browser.cookies.get(name) for name in COOKIES.values()}

    def identity(self, scope, *, browser=None, expected=200, headers=None):
        result = self.request('GET', '/api/auth/me' if scope == 'public' else '/api/admin/auth/me',
            scope=None if scope == 'public' else scope, browser=browser, headers=headers)
        self.assertEqual(result['status'], expected, result)
        if expected == 200:
            self.assertEqual(result['json']['id'], IDENTIFIERS[scope])
        return result

    def sessions(self):
        with self.database.connection() as connection:
            return {row['token_hash']: dict(row) for row in connection.execute(
                'SELECT token_hash,user_id,expires_at,kind,client FROM sessions').fetchall()}

    def response_cookie(self, response, name):
        matches = []
        for header, value in response['headers']:
            if header.lower() == 'set-cookie':
                parsed = SimpleCookie(value)
                if name in parsed:
                    matches.append(parsed[name])
        self.assertEqual(len(matches), 1, response['headers'])
        return matches[0]

    def test_login_sets_seven_day_httponly_cookie_and_persists_hashed_session(self):
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                before = int(time.time())
                response = self.login(scope)
                after = int(time.time())
                cookie = self.response_cookie(response, name)
                self.assertEqual(cookie['max-age'], str(LIFETIME))
                self.assertTrue(cookie['httponly'])
                self.assertEqual(cookie['samesite'].lower(), 'lax')
                self.assertEqual(cookie['path'], '/')
                self.assertTrue(cookie.value)
                self.assertEqual(self.browser.cookies.get(name), cookie.value)
                records = self.sessions()
                self.assertNotIn(cookie.value, records)
                record = records[token_hash(cookie.value)]
                self.assertEqual(record['user_id'], IDENTIFIERS[scope])
                self.assertEqual(record['kind'], 'legacy')
                self.assertEqual(record['client'], '' if scope == 'public' else 'admin-' + scope)
                self.assertGreaterEqual(record['expires_at'], before + LIFETIME)
                self.assertLessEqual(record['expires_at'], after + LIFETIME)

    def test_fresh_client_restores_all_identities_from_same_persistent_cookies(self):
        saved = self.login_all()
        fresh = self.new_browser()
        for scope in COOKIES:
            self.identity(scope, browser=fresh, expected=401)
        fresh.cookies.update(saved)
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                self.identity(scope, browser=fresh)
                self.assertEqual(fresh.cookies.get(name), saved[name])

    def test_application_restart_accepts_same_cookies_without_renewing_absolute_expiry(self):
        saved = self.login_all()
        records = self.sessions()
        original_application = self.application
        self.restart()
        self.assertIsNot(self.application, original_application)
        for scope in COOKIES:
            self.identity(scope, expected=401)
        restored = self.new_browser(saved)
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                self.identity(scope, browser=restored)
                self.assertEqual(restored.cookies.get(name), saved[name])
        self.assertEqual(self.sessions(), records)

    def test_expired_server_sessions_reject_saved_cookies_after_restart(self):
        saved = self.login_all()
        expired_at = int(time.time()) - 1
        with self.database.connection() as connection:
            connection.execute('UPDATE sessions SET expires_at=?', (expired_at,))
        self.restart()
        restored = self.new_browser(saved)
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                # Replay explicitly so rejection depends on the durable server
                # deadline, even if a browser still retains the cookie.
                self.identity(scope, browser=restored, expected=401,
                    headers={'Cookie': name + '=' + saved[name]})
        self.assertTrue(all(record['expires_at'] == expired_at
                            for record in self.sessions().values()))

    def test_logout_durably_revokes_saved_cookie_and_preserves_other_scopes(self):
        saved = self.login_all()
        remaining = set(COOKIES)
        for scope, name in COOKIES.items():
            with self.subTest(scope=scope):
                result = self.request('POST', '/api/auth/logout',
                    scope=None if scope == 'public' else scope)
                self.assertEqual(result['status'], 200, result)
                cookie = self.response_cookie(result, name)
                self.assertEqual(cookie['max-age'], '0')
                self.assertEqual(cookie['path'], '/')
                self.assertIsNone(self.browser.cookies.get(name))
                self.assertNotIn(token_hash(saved[name]), self.sessions())
                remaining.remove(scope)
                replay = self.new_browser(saved)
                for other in COOKIES:
                    self.identity(other, browser=replay, expected=200 if other in remaining else 401)
        self.restart()
        replay = self.new_browser(saved)
        for scope in COOKIES:
            self.identity(scope, browser=replay, expected=401)
        self.assertEqual(self.sessions(), {})

    def test_restored_client_never_falls_back_when_selected_scope_cookie_is_missing(self):
        saved = self.login_all()
        self.restart()
        for missing, name in COOKIES.items():
            with self.subTest(scope=missing):
                restored = self.new_browser({key: value for key, value in saved.items() if key != name})
                for scope in COOKIES:
                    self.identity(scope, browser=restored, expected=401 if scope == missing else 200)

    def test_restored_tokens_cannot_authenticate_or_revoke_another_scope(self):
        saved = self.login_all()
        self.restart()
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
                    self.assertEqual(self.sessions(), records)
        restored = self.new_browser(saved)
        for scope in COOKIES:
            self.identity(scope, browser=restored)


class WSGIPersistentSessionTests(_PersistentSessionContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.runtime.callback(self.application.state.photo_search.close)
        self.browser = self.new_browser()

    def new_browser(self, cookies=None):
        browser = Client(self.application)
        browser.cookies.update(cookies or {})
        return browser

    def request(self, method, path, payload=None, *, scope=None, browser=None, headers=None):
        headers = dict(headers or {})
        if scope is not None:
            headers['X-Admin-Scope'] = scope
        return (browser or self.browser).request(method, path, payload, headers=headers)


@unittest.skipUnless(ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class FastAPIPersistentSessionTests(_PersistentSessionContract, unittest.TestCase):
    def open_application(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.browser = self.runtime.enter_context(TestClient(self.application))

    def new_browser(self, cookies=None):
        from fastapi.testclient import TestClient
        # The application lifespan is already running in the original client;
        # this independent cookie jar must not start a second worker lifecycle.
        browser = TestClient(self.application)
        self.runtime.callback(browser.close)
        browser.cookies.update(cookies or {})
        return browser

    def request(self, method, path, payload=None, *, scope=None, browser=None, headers=None):
        headers = {'X-Requested-With': 'HeimaMall', **(headers or {})}
        if scope is not None:
            headers['X-Admin-Scope'] = scope
        response = (browser or self.browser).request(method, path, json=payload, headers=headers)
        return {'status': response.status_code, 'json': response.json(),
                'headers': response.headers.multi_items()}


if __name__ == '__main__':
    unittest.main()
