"""Exercise auth Cookie deletion over both response adapters and real routes."""
from contextlib import contextmanager
from http.cookies import SimpleCookie
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from starlette.responses import Response

from app import auth_mvp
from app.database import Database
from app.server import CookieResponse, MallApplication
from tests.client import Client


TOKEN_PATHS = {
    'heima_access': '/',
    'heima_refresh': '/api/auth',
    'heima_wechat_state': '/api/auth/wechat',
}


@contextmanager
def cookie_secure(value):
    with patch.dict(os.environ):
        if value is None:
            os.environ.pop('COOKIE_SECURE', None)
        else:
            os.environ['COOKIE_SECURE'] = value
        yield


def token_deletions(headers):
    cookies = []
    for name, value in headers:
        if name.lower() == 'set-cookie':
            cookies.extend(cookie for key, cookie in SimpleCookie(value).items()
                           if key in TOKEN_PATHS)
    return cookies


class _CookieAssertions:
    def assert_token_deletions(self, headers, secure):
        cookies = token_deletions(headers)
        self.assertCountEqual([cookie.key for cookie in cookies], TOKEN_PATHS)
        for cookie in cookies:
            with self.subTest(cookie=cookie.key):
                self.assertEqual(cookie.value, '')
                self.assertEqual(cookie['max-age'], '0')
                self.assertEqual(cookie['path'], TOKEN_PATHS[cookie.key])
                self.assertEqual(bool(cookie['secure']), secure)
                self.assertEqual(cookie['samesite'].lower(), 'lax')


class AuthCookieResponseCleanupTests(_CookieAssertions, unittest.TestCase):
    def test_clear_tokens_preserves_deletion_contract_in_each_response_adapter(self):
        for factory in (Response, CookieResponse):
            for value in ('1', '0', None):
                with self.subTest(adapter=factory.__name__, setting=value), cookie_secure(value):
                    response = factory()
                    auth_mvp.clear_tokens(response)
                    headers = ([(name.decode('latin-1'), content.decode('latin-1'))
                                for name, content in response.raw_headers]
                               if isinstance(response, Response) else response.headers)
                    self.assert_token_deletions(headers, secure=value == '1')
                    if isinstance(response, CookieResponse):
                        self.assertTrue(all(cookie['httponly']
                                            for cookie in token_deletions(response.headers)))

    def test_wsgi_delete_cookie_default_remains_compatible(self):
        response = CookieResponse()
        response.delete_cookie('legacy', path='/old')
        cookie = SimpleCookie(response.headers[0][1])['legacy']
        self.assertEqual(cookie.value, '')
        self.assertEqual(cookie['max-age'], '0')
        self.assertEqual(cookie['path'], '/old')
        self.assertTrue(cookie['httponly'])
        self.assertFalse(cookie['secure'])


class _AuthCookieHTTPContract(_CookieAssertions):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'COOKIE_SECURE': '1',
            'AUTH_JWT_SECRET': 'cookie-cleanup-test-only-' + 's' * 40,
            'SMS_GATEWAY_URL': 'https://sms.example.test/send',
            'SMS_GATEWAY_TOKEN': 'cookie-cleanup-stub-token',
            'WECHAT_APP_ID': '',
            'WECHAT_APP_SECRET': '',
            'WECHAT_REDIRECT_URI': '',
        }))
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-cookie-cleanup-'))
        self.path = Path(self.directory) / 'auth.db'
        self.open_application()
        self.database = Database(self.path)
        response = self.request('POST', '/api/auth/register', {
            'name': 'Cookie测试用户', 'phone': '13900000001',
            'password': 'cookie-test-password',
        })
        self.assertEqual(response['status'], 201, response)
        self.assert_token_deletions(response['headers'], secure=True)
        with self.database.connection() as connection:
            user_id = connection.execute('SELECT id FROM users WHERE phone=?',
                                         ('13900000001',)).fetchone()['id']
            connection.execute(
                'INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                (user_id, 'phone', '13900000001', int(time.time())))
        self.service = self.application.state.auth_mvp
        self.service.deliver_sms = AsyncMock()

    def sms_login(self):
        response = self.request('POST', '/api/auth/sms/send', {'phone': '13900000001'})
        self.assertEqual(response['status'], 200, response)
        code = self.service.deliver_sms.call_args.args[1]
        response = self.request('POST', '/api/auth/sms/login',
                                {'phone': '13900000001', 'code': code})
        self.assertEqual(response['status'], 200, response)
        self.assertEqual(self.request('GET', '/api/auth/me')['status'], 200)

    def test_password_login_switch_clears_secure_jwt_and_oauth_cookies(self):
        self.sms_login()
        captcha = self.request('GET', '/api/auth/captcha')['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                      (captcha['captcha_id'],)).fetchone()['code']
        response = self.request('POST', '/api/auth/login', {
            'phone': '13900000001', 'password': 'cookie-test-password',
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        })
        self.assertEqual(response['status'], 200, response)
        self.assert_token_deletions(response['headers'], secure=True)
        self.assertNotIn('heima_access', self.client.cookies)
        self.assertNotIn('heima_refresh', self.client.cookies)
        self.assertIn('heima_session', self.client.cookies)
        self.assertEqual(self.request('GET', '/api/auth/me')['status'], 200)

    def test_logout_clears_secure_tokens_and_revokes_access(self):
        self.sms_login()
        access = self.client.cookies.get('heima_access')
        response = self.request('POST', '/api/auth/logout', {})
        self.assertEqual(response['status'], 200, response)
        self.assert_token_deletions(response['headers'], secure=True)
        self.assertEqual(self.request('GET', '/api/auth/me')['status'], 401)
        self.assertEqual(self.request('GET', '/api/auth/me',
                                      headers={'Authorization': 'Bearer ' + access})['status'], 401)

    def test_refresh_replay_error_clears_secure_tokens_and_revokes_session(self):
        self.sms_login()
        refresh = self.client.cookies.get('heima_refresh')
        self.assertEqual(self.request('POST', '/api/auth/refresh', {})['status'], 200)
        access = self.client.cookies.get('heima_access')
        replay = self.request('POST', '/api/auth/refresh', {},
                              headers={'Cookie': 'heima_refresh=' + refresh})
        self.assertEqual(replay['status'], 401, replay)
        self.assert_token_deletions(replay['headers'], secure=True)
        self.assertEqual(self.request('GET', '/api/auth/me')['status'], 401)
        self.assertEqual(self.request('GET', '/api/auth/me',
                                      headers={'Authorization': 'Bearer ' + access})['status'], 401)


class WSGIAuthCookieCleanupTests(_AuthCookieHTTPContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)
        self.client = Client(self.application)

    def request(self, method, path, payload=None, headers=None):
        return self.client.request(method, path, payload, headers=headers)


class FastAPIAuthCookieCleanupTests(_AuthCookieHTTPContract, unittest.TestCase):
    def open_application(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.client = self.enterContext(TestClient(self.application, base_url='https://testserver'))

    def request(self, method, path, payload=None, headers=None):
        response = self.client.request(method, path, json=payload, headers={
            'X-Requested-With': 'HeimaMall', **(headers or {}),
        })
        return {'status': response.status_code, 'json': response.json(),
                'headers': response.headers.multi_items()}


if __name__ == '__main__':
    unittest.main()
