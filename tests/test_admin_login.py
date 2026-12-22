"""Scoped administrator login pages and real auth through both HTTP adapters."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.database import Database
from app.server import MallApplication
from manage_admin import assign_admin
from tests.client import Client

ASGI_AVAILABLE = all(importlib.util.find_spec(name) for name in
    ('fastapi', 'httpx', 'sqlalchemy', 'aiomysql', 'aiosqlite', 'greenlet'))
ENDPOINTS = {'store': '/api/admin/auth/store-login', 'super': '/api/admin/auth/super-login'}


class _AdminLoginContract:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'COOKIE_SECURE': '0', 'TRUSTED_PROXY_NETWORKS': '', 'AUTH_JWT_SECRET': '',
            'SMS_GATEWAY_URL': '', 'SMS_GATEWAY_TOKEN': '', 'WECHAT_APP_ID': '',
            'WECHAT_APP_SECRET': '', 'WECHAT_REDIRECT_URI': '', 'REDIS_URL': '',
            'ELASTICSEARCH_URL': '', 'RABBITMQ_URL': '', 'PHOTO_SEARCH_API_KEY': '',
            'MONGODB_URL': '', 'OSS_ENDPOINT': '',
        }))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-admin-login-'))
        self.path = Path(directory) / 'login.db'
        self.database = Database(self.path)
        self.sequence = 0
        self.open_application()

    def ok(self, response, status=200):
        self.assertEqual(response['status'], status, response)
        return response['json']

    def actor(self, role='customer', *, active=True):
        self.sequence += 1
        credentials = {'name': '独立登录测试', 'phone': f'139{self.sequence:08d}',
                       'password': 'isolated-admin-login-password'}
        client = self.new_client()
        user = self.ok(self.request(client, 'POST', '/api/auth/register', credentials), 201)
        if role != 'customer':
            with self.database.connection() as connection:
                if role == 'unbound':
                    connection.execute("UPDATE users SET role='admin' WHERE id=?", (user['id'],))
                else:
                    assign_admin(connection, credentials['phone'],
                                 store_id=2 if role == 'store' else None,
                                 super_admin=role == 'super')
        if not active:
            with self.database.connection() as connection:
                connection.execute('UPDATE users SET is_active=0 WHERE id=?', (user['id'],))
        return client, credentials, user['id']

    def captcha_payload(self, client, credentials):
        captcha = self.ok(self.request(client, 'GET', '/api/auth/captcha'))
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                      (captcha['captcha_id'],)).fetchone()['code']
        return {'phone': credentials['phone'], 'password': credentials['password'],
                'captcha_id': captcha['captcha_id'], 'captcha_code': code}

    def sessions(self):
        with self.database.connection() as connection:
            return [tuple(row) for row in connection.execute('SELECT * FROM sessions ORDER BY token_hash')]

    def assert_no_cookie(self, result):
        self.assertFalse(any(key.lower() == 'set-cookie' for key, _ in result['headers']), result)

    def test_both_public_login_pages_and_slash_aliases_support_get_and_head(self):
        client = self.new_client()
        for path, scope in (('/admin/login', 'store'), ('/admin/super-login', 'super')):
            for suffix in ('', '/'):
                with self.subTest(path=path + suffix):
                    result = self.request(client, 'GET', path + suffix)
                    self.assertEqual(result['status'], 200, result)
                    text = result['body'].decode()
                    self.assertIn(f'data-login-scope="{scope}"', text)
                    for value in ('admin-login-form', 'admin-login-phone', 'admin-login-password',
                                  'admin-login-captcha-code', '/static/admin_login.js', '/static/admin_login.css'):
                        self.assertIn(value, text)
                    self.assertNotIn('/static/admin.js', text)
                    self.assert_no_cookie(result)
                    head = self.request(client, 'HEAD', path + suffix)
                    self.assertEqual(head['status'], 200, head)
                    self.assertEqual(head['body'], b'')
                    self.assertIn('text/html', dict((k.lower(), v) for k, v in head['headers'])['content-type'])
                    self.assert_no_cookie(head)

    def test_login_page_does_not_reflect_unsafe_next_or_embed_account_credentials(self):
        client = self.new_client()
        for path in ('/admin/login', '/admin/super-login'):
            result = self.request(client, 'GET', path + '?next=https%3A%2F%2Fevil.example%2F%22%3E%3Cscript%3E')
            self.assertEqual(result['status'], 200, result)
            text = result['body'].decode()
            self.assertNotIn('evil.example', text)
            self.assertNotRegex(text, r'type="password"[^>]*\bvalue="[^"]+')
            self.assertNotIn('isolated-admin-login-password', text)

    def test_dedicated_static_assets_are_available_with_head_support(self):
        client = self.new_client()
        for path in ('/static/admin_login.js', '/static/admin_login.css'):
            result = self.request(client, 'GET', path)
            self.assertEqual(result['status'], 200, result)
            self.assertTrue(result['body'])
            self.assertEqual(self.request(client, 'HEAD', path)['body'], b'')

    def test_store_login_creates_only_a_scoped_administrator_session(self):
        _, credentials, user_id = self.actor('store')
        client = self.new_client()
        result = self.request(client, 'POST', ENDPOINTS['store'], self.captcha_payload(client, credentials))
        user = self.ok(result)
        self.assertEqual(user['id'], user_id)
        self.assertEqual(user['store_id'], 2)
        self.assertFalse(user['is_super_admin'])
        self.assertNotIn('password_hash', user)
        self.assertNotIn('password', user)
        cookies = [value for key, value in result['headers'] if key.lower() == 'set-cookie' and 'heima_store_session=' in value]
        self.assertTrue(any('HttpOnly' in value and 'SameSite=lax' in value for value in cookies))
        headers = {'X-Admin-Scope': 'store'}
        self.assertEqual(self.ok(self.request(client, 'GET', '/api/admin/auth/me', headers=headers))['id'], user_id)
        self.assertEqual(self.request(client, 'GET', '/api/admin/stores/2', headers=headers)['status'], 200)
        self.assertEqual(self.request(client, 'GET', '/api/admin/stores/3', headers=headers)['status'], 404)

    def test_super_login_creates_an_existing_super_administrator_session(self):
        _, credentials, user_id = self.actor('super')
        client = self.new_client()
        user = self.ok(self.request(client, 'POST', ENDPOINTS['super'], self.captcha_payload(client, credentials)))
        self.assertEqual(user['id'], user_id)
        self.assertTrue(user['is_super_admin'])
        self.assertIsNone(user['store_id'])
        headers = {'X-Admin-Scope': 'super'}
        self.assertEqual(self.request(client, 'GET', '/api/admin/stores/2', headers=headers)['status'], 200)
        self.assertEqual(self.request(client, 'GET', '/api/admin/stores/3', headers=headers)['status'], 200)

    def test_generic_admin_login_remains_compatible_with_both_authorized_roles(self):
        for role in ('store', 'super'):
            _, credentials, user_id = self.actor(role)
            client = self.new_client()
            result = self.request(client, 'POST', '/api/admin/auth/login', self.captcha_payload(client, credentials))
            self.assertEqual(self.ok(result)['id'], user_id)
            self.assertEqual(self.ok(self.request(client, 'GET', '/api/admin/auth/me'))['id'], user_id)

    def test_wrong_scope_cannot_create_a_session_or_set_any_cookie(self):
        for role, scope in (('store', 'super'), ('super', 'store')):
            _, credentials, _ = self.actor(role)
            client = self.new_client()
            payload = self.captcha_payload(client, credentials)
            before = self.sessions()
            result = self.request(client, 'POST', ENDPOINTS[scope], payload)
            self.ok(result, 403)
            self.assert_no_cookie(result)
            self.assertEqual(self.sessions(), before)
            self.assertEqual(self.request(client, 'GET', '/api/admin/auth/me')['status'], 401)
            replay = self.request(client, 'POST', '/api/admin/auth/login', payload)
            self.ok(replay, 400)
            self.assert_no_cookie(replay)
            self.assertEqual(self.sessions(), before)

    def test_wrong_scope_preserves_the_browser_existing_customer_identity(self):
        browser, _, customer_id = self.actor()
        for role, scope in (('store', 'super'), ('super', 'store')):
            _, credentials, _ = self.actor(role)
            payload = self.captcha_payload(browser, credentials)
            before = self.sessions()
            result = self.request(browser, 'POST', ENDPOINTS[scope], payload)
            self.ok(result, 403)
            self.assert_no_cookie(result)
            self.assertEqual(self.sessions(), before)
            self.assertEqual(self.ok(self.request(browser, 'GET', '/api/auth/me'))['id'], customer_id)
            self.assertEqual(self.request(browser, 'GET', '/api/admin/auth/me')['status'], 403)

    def test_customers_unbound_and_disabled_administrators_cannot_use_either_scope(self):
        for role, active in (('customer', True), ('unbound', True), ('store', False), ('super', False)):
            _, credentials, _ = self.actor(role, active=active)
            for scope in ENDPOINTS:
                with self.subTest(role=role, active=active, scope=scope):
                    client = self.new_client()
                    payload = self.captcha_payload(client, credentials)
                    before = self.sessions()
                    result = self.request(client, 'POST', ENDPOINTS[scope], payload)
                    self.ok(result, 403)
                    self.assert_no_cookie(result)
                    self.assertEqual(self.sessions(), before)

    def test_both_scopes_require_fresh_valid_single_use_captchas(self):
        for scope in ENDPOINTS:
            _, credentials, _ = self.actor(scope)
            client = self.new_client()
            self.ok(self.request(client, 'POST', ENDPOINTS[scope], {
                'phone': credentials['phone'], 'password': credentials['password']}), 422)
            expired = self.captcha_payload(client, credentials)
            with self.database.connection() as connection:
                connection.execute('UPDATE login_captchas SET expires_at=0 WHERE id=?',
                                   (expired['captcha_id'],))
            expired_result = self.request(client, 'POST', ENDPOINTS[scope], expired)
            self.ok(expired_result, 400)
            self.assert_no_cookie(expired_result)
            payload = self.captcha_payload(client, credentials)
            wrong = self.request(client, 'POST', ENDPOINTS[scope], payload | {'captcha_code': 'WRONG'})
            self.ok(wrong, 400)
            self.assert_no_cookie(wrong)
            self.ok(self.request(client, 'POST', ENDPOINTS[scope], payload), 400)
            valid = self.captcha_payload(client, credentials)
            self.ok(self.request(client, 'POST', ENDPOINTS[scope], valid))
            before = self.sessions()
            replay = self.request(client, 'POST', ENDPOINTS[scope], valid)
            self.ok(replay, 400)
            self.assert_no_cookie(replay)
            self.assertEqual(self.sessions(), before)

    def test_wrong_password_does_not_authenticate_and_a_new_challenge_can_retry(self):
        for scope in ENDPOINTS:
            _, credentials, user_id = self.actor(scope)
            client = self.new_client()
            payload = self.captcha_payload(client, credentials)
            before = self.sessions()
            result = self.request(client, 'POST', ENDPOINTS[scope], payload | {'password': 'wrong-login-password'})
            self.ok(result, 401)
            self.assert_no_cookie(result)
            self.assertEqual(self.sessions(), before)
            self.assertEqual(self.ok(self.request(client, 'POST', ENDPOINTS[scope], self.captcha_payload(client, credentials)))['id'], user_id)

    def test_all_admin_password_routes_share_the_same_login_attempt_limit(self):
        client = self.new_client()
        paths = ('/api/admin/auth/login', *ENDPOINTS.values())
        invalid = {'phone': '13900000000', 'password': 'unknown-account-password',
                   'captcha_id': 'nonexistent-captcha', 'captcha_code': 'ABCD'}
        before = self.sessions()
        for index in range(20):
            self.ok(self.request(client, 'POST', paths[index % len(paths)], invalid), 400)
        for path in paths:
            result = self.request(client, 'POST', path, invalid)
            self.ok(result, 429)
            self.assert_no_cookie(result)
        self.assertEqual(self.sessions(), before)

    def test_scope_or_privilege_fields_in_the_body_cannot_change_the_endpoint_authority(self):
        for scope in ENDPOINTS:
            _, credentials, _ = self.actor(scope)
            client = self.new_client()
            for extra in ({'admin_scope': 'super'}, {'role': 'admin'}, {'is_super_admin': True}, {'store_id': 3}):
                with self.subTest(scope=scope, extra=extra):
                    payload = self.captcha_payload(client, credentials)
                    before = self.sessions()
                    result = self.request(client, 'POST', ENDPOINTS[scope], payload | extra)
                    self.ok(result, 422)
                    self.assert_no_cookie(result)
                    self.assertEqual(self.sessions(), before)

    def test_scoped_login_retains_same_origin_write_protection(self):
        client = self.new_client()
        payload = {'phone': '13900000000', 'password': 'csrf-login-password',
                   'captcha_id': 'unused-captcha', 'captcha_code': 'ABCD'}
        for path in ENDPOINTS.values():
            self.ok(self.request(client, 'POST', path, payload, csrf=False), 403)
            self.ok(self.request(client, 'POST', path, payload,
                                 headers={'Origin': 'https://evil.example'}), 403)
        self.assertEqual(self.sessions(), [])


class WSGIAdminLoginTests(_AdminLoginContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)

    def new_client(self):
        return Client(self.application)

    def request(self, client, method, path, payload=None, *, headers=None, csrf=True):
        headers = dict(headers or {})
        if not csrf:
            headers.setdefault('X-Requested-With', '')
        return client.request(method, path, payload, headers=headers)


@unittest.skipUnless(ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class FastAPIAdminLoginTests(_AdminLoginContract, unittest.TestCase):
    def open_application(self):
        import httpx2
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        transport = self.enterContext(TestClient(self.application, raise_server_exceptions=False))

        class Browser:
            def __init__(self):
                self.cookies = httpx2.Cookies()

            def request(self, method, path, **kwargs):
                transport.cookies.clear()
                transport.cookies.update(self.cookies)
                response = transport.request(method, path, **kwargs)
                self.cookies = httpx2.Cookies(transport.cookies)
                return response

        self.browser_type = Browser

    def new_client(self):
        return self.browser_type()

    def request(self, client, method, path, payload=None, *, headers=None, csrf=True):
        headers = {'X-Requested-With': 'HeimaMall', **(headers or {})} if csrf else dict(headers or {})
        response = client.request(method, path, json=payload, headers=headers)
        try:
            data = response.json()
        except ValueError:
            data = None
        return {'status': response.status_code, 'json': data, 'body': response.content,
                'headers': response.headers.multi_items()}


if __name__ == '__main__':
    unittest.main()
