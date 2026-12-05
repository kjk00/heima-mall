"""One browser keeps independent public, store, and super-admin sessions."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.database import Database
from app.security import hash_password
from app.server import MallApplication
from tests.client import Client

ASGI_AVAILABLE = all(importlib.util.find_spec(name) for name in
    ('fastapi', 'httpx', 'sqlalchemy', 'aiosqlite', 'greenlet'))
COOKIES = {'public': 'heima_session', 'store': 'heima_store_session',
           'super': 'heima_super_session'}
IDS = {'public': 1, 'store': 2, 'super': 3}
PASSWORD = 'synthetic-isolated-admin-password'


class _SessionIsolationContract:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'DATABASE_BACKEND': 'sqlite', 'COOKIE_SECURE': '0',
        }, clear=True))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-scope-'))
        self.path = Path(directory) / 'test.db'
        self.open_application()
        self.database = Database(self.path)
        encoded = hash_password(PASSWORD)
        with self.database.connection() as connection:
            for scope, user_id in IDS.items():
                connection.execute(
                    'INSERT INTO users(id,phone,name,password_hash,role,store_id,is_super_admin) '
                    'VALUES (?,?,?,?,?,?,?)',
                    (user_id, f'139{user_id:08d}', '合成会话测试', encoded,
                     'customer' if scope == 'public' else 'admin',
                     2 if scope == 'store' else None, int(scope == 'super')))

    def request(self, method, path, payload=None, *, scope=None, headers=None):
        raise NotImplementedError

    def cookie(self, name):
        return self.browser.cookies.get(name)

    def login(self, scope):
        captcha = self.request('GET', '/api/auth/captcha', scope=scope if scope != 'public' else None)['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                (captcha['captcha_id'],)).fetchone()[0]
        path = '/api/auth/login' if scope == 'public' else f'/api/admin/auth/{scope}-login'
        response = self.request('POST', path, {
            'phone': f'139{IDS[scope]:08d}', 'password': PASSWORD,
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        }, scope=scope if scope != 'public' else None)
        self.assertEqual(response['status'], 200, response)
        self.assertEqual(response['json']['id'], IDS[scope])
        if scope != 'public':
            cookies = [value for key, value in response['headers'] if key.lower() == 'set-cookie']
            self.assertEqual(len(cookies), 1)
            self.assertTrue(cookies[0].startswith(COOKIES[scope] + '='))
            self.assertIn('HttpOnly', cookies[0])
            self.assertIn('SameSite=lax', cookies[0])
        return response

    def identity(self, scope, status=200):
        result = self.request('GET', '/api/auth/me' if scope == 'public' else '/api/admin/auth/me',
            scope=scope if scope != 'public' else None)
        self.assertEqual(result['status'], status, result)
        if status == 200:
            self.assertEqual(result['json']['id'], IDS[scope])
        return result

    def all_logins(self):
        for scope in ('public', 'super', 'store'):
            self.login(scope)

    def test_interleaved_logins_keep_three_independent_identities(self):
        self.login('public')
        public_cookie = self.cookie(COOKIES['public'])
        self.login('super')
        self.identity('store', 401)
        super_cookie = self.cookie(COOKIES['super'])
        self.login('store')
        self.assertEqual(self.cookie(COOKIES['public']), public_cookie)
        self.assertEqual(self.cookie(COOKIES['super']), super_cookie)
        for scope in IDS:
            self.identity(scope)
        store_cookie = self.cookie(COOKIES['store'])
        self.login('super')
        self.assertEqual(self.cookie(COOKIES['public']), public_cookie)
        self.assertEqual(self.cookie(COOKIES['store']), store_cookie)
        for scope in IDS:
            self.identity(scope)

    def test_logout_removes_only_selected_scope_cookie_and_session(self):
        self.all_logins()
        for departing, remaining in (('store', ('public', 'super')), ('super', ('public',))):
            result = self.request('POST', '/api/auth/logout', scope=departing)
            self.assertEqual(result['status'], 200, result)
            cookies = [value for key, value in result['headers'] if key.lower() == 'set-cookie']
            self.assertEqual(len(cookies), 1)
            self.assertTrue(cookies[0].startswith(COOKIES[departing] + '='))
            self.assertIn('Max-Age=0', cookies[0])
            self.assertIsNone(self.cookie(COOKIES[departing]))
            self.identity(departing, 401)
            for scope in remaining:
                self.identity(scope)

    def test_public_logout_preserves_both_admin_scopes(self):
        self.all_logins()
        self.assertEqual(self.request('POST', '/api/auth/logout')['status'], 200)
        self.identity('public', 401)
        self.identity('store')
        self.identity('super')

    def test_scope_header_never_falls_back_to_other_cookies(self):
        self.login('public')
        self.identity('store', 401)
        self.identity('super', 401)
        self.login('store')
        self.identity('super', 401)
        result = self.request('GET', '/api/admin/users', scope='super')
        self.assertEqual(result['status'], 401, result)
        for scope in ('', 'customer', 'SUPER'):
            result = self.request('GET', '/api/admin/auth/me', headers={'X-Admin-Scope': scope})
            self.assertEqual(result['status'], 400, result)
        self.identity('public')
        self.identity('store')

    def test_cookie_token_cannot_be_replayed_or_logged_out_in_another_scope(self):
        self.all_logins()
        store_token = self.cookie(COOKIES['store'])
        forged = {'Cookie': 'heima_super_session=' + store_token}
        result = self.request('GET', '/api/admin/auth/me', scope='super', headers=forged)
        self.assertEqual(result['status'], 401, result)
        result = self.request('POST', '/api/auth/logout', scope='super', headers=forged)
        self.assertEqual(result['status'], 200, result)
        self.identity('store')
        self.identity('public')
        forged_public = {'Cookie': 'heima_session=' + store_token}
        result = self.request('GET', '/api/auth/me', headers=forged_public)
        self.assertEqual(result['status'], 401, result)
        result = self.request('POST', '/api/auth/logout', headers=forged_public)
        self.assertEqual(result['status'], 200, result)
        self.identity('store')

    def test_live_role_scope_and_disabled_status_are_rechecked(self):
        self.all_logins()
        for changes in (
                {'is_active': 0}, {'role': 'customer'},
                {'is_super_admin': 1}, {'store_id': None}):
            with self.subTest(changes=changes):
                with self.database.connection() as connection:
                    connection.execute(
                        "UPDATE users SET is_active=1,role='admin',is_super_admin=0,store_id=2 WHERE id=2")
                    assignments = ','.join(column + '=?' for column in changes)
                    connection.execute('UPDATE users SET ' + assignments + ' WHERE id=2', tuple(changes.values()))
                self.identity('store', 403)
                self.identity('super')
                self.identity('public')
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_super_admin=0,store_id=2 WHERE id=3')
        self.identity('super', 403)
        self.identity('public')

    def test_scoped_password_change_renews_only_its_own_cookie(self):
        self.all_logins()
        old_token = self.cookie(COOKIES['store'])
        result = self.request('POST', '/api/settings/password', {
            'old_password': PASSWORD, 'new_password': 'synthetic-new-store-password',
        }, scope='store')
        self.assertEqual(result['status'], 200, result)
        cookies = [value for key, value in result['headers'] if key.lower() == 'set-cookie']
        self.assertEqual(len(cookies), 1)
        self.assertTrue(cookies[0].startswith(COOKIES['store'] + '='))
        self.assertNotEqual(old_token, self.cookie(COOKIES['store']))
        for scope in IDS:
            self.identity(scope)
        expired = self.request('GET', '/api/admin/auth/me', scope='store',
            headers={'Cookie': COOKIES['store'] + '=' + old_token})
        self.assertEqual(expired['status'], 401, expired)
        with self.database.connection() as connection:
            sessions = connection.execute('SELECT client FROM sessions WHERE user_id=2').fetchall()
            self.assertEqual([row[0] for row in sessions], ['admin-store'])

    def test_endpoint_header_mismatch_fails_before_creating_a_session(self):
        captcha = self.request('GET', '/api/auth/captcha')['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                (captcha['captcha_id'],)).fetchone()[0]
        result = self.request('POST', '/api/admin/auth/store-login', {
            'phone': '13900000002', 'password': PASSWORD,
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        }, scope='super')
        self.assertEqual(result['status'], 400, result)
        self.assertFalse(any(key.lower() == 'set-cookie' for key, _ in result['headers']))
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)

    def test_scoped_login_preserves_existing_public_jwt_cookies(self):
        from app import auth_mvp
        headers = {'Cookie': 'heima_access=synthetic-access; heima_refresh=synthetic-refresh'}
        captcha = self.request('GET', '/api/auth/captcha')['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                (captcha['captcha_id'],)).fetchone()[0]
        result = self.request('POST', '/api/admin/auth/store-login', {
            'phone': '13900000002', 'password': PASSWORD,
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        }, scope='store', headers=headers)
        self.assertEqual(result['status'], 200, result)
        for key, value in result['headers']:
            if key.lower() == 'set-cookie':
                self.assertFalse(value.startswith(auth_mvp.ACCESS_COOKIE + '='))
                self.assertFalse(value.startswith(auth_mvp.REFRESH_COOKIE + '='))


class WSGIAdminSessionIsolationTests(_SessionIsolationContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)
        self.browser = Client(self.application)

    def request(self, method, path, payload=None, *, scope=None, headers=None):
        headers = dict(headers or {})
        if scope is not None:
            headers['X-Admin-Scope'] = scope
        return self.browser.request(method, path, payload, headers=headers)


@unittest.skipUnless(ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class FastAPIAdminSessionIsolationTests(_SessionIsolationContract, unittest.TestCase):
    def open_application(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.browser = self.enterContext(TestClient(self.application))

    def request(self, method, path, payload=None, *, scope=None, headers=None):
        headers = {'X-Requested-With': 'HeimaMall', **(headers or {})}
        if scope is not None:
            headers['X-Admin-Scope'] = scope
        response = self.browser.request(method, path, json=payload, headers=headers)
        return {'status': response.status_code, 'json': response.json(),
                'headers': response.headers.multi_items()}


if __name__ == '__main__':
    unittest.main()
