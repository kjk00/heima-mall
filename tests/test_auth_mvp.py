"""Hermetic Web login contracts, run against both HTTP adapters."""
import json
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import jwt

from app import auth_mvp
from app.database import Database
from app.errors import MallError
from app.security import hash_password, token_hash
from tests.client import Client


class AuthContract:
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'auth.db'
        self.enterContext(patch.dict(os.environ, {
            'AUTH_JWT_SECRET': 'login-test-secret-only-' + 'a' * 40,
            'SMS_GATEWAY_URL': 'https://sms.example.test/send',
            'SMS_GATEWAY_TOKEN': 'sms-test-token',
            'WECHAT_APP_ID': 'wx-test-app',
            'WECHAT_APP_SECRET': 'wechat-test-secret',
            'WECHAT_REDIRECT_URI': 'https://mall.example.test/',
            'COOKIE_SECURE': '0',
        }))
        self.open_application()
        self.database = Database(self.path)
        self.service = self.application.state.auth_mvp
        self.service.deliver_sms = AsyncMock()
        self.service.exchange_wechat = AsyncMock(return_value='verified-server-openid')

    def code(self, phone='13900000001'):
        result = self.call('POST', '/api/auth/sms/send', {'phone': phone})
        self.assertEqual(result['status'], 200, result)
        self.assertNotIn('code', result['body'])
        self.assertNotIn('sms-test-token', result['text'])
        return self.service.deliver_sms.call_args.args[1]

    def login(self, phone='13900000001'):
        result = self.call('POST', '/api/auth/sms/login', {'phone': phone, 'code': self.code(phone)})
        self.assertEqual(result['status'], 200, result)
        return result

    def test_options_and_unconfigured_services_are_explicit(self):
        options = self.call('GET', '/api/auth/options')
        self.assertTrue(options['body']['sms'])
        self.assertTrue(options['body']['wechat'])
        self.service.sms_token = ''
        self.service.wechat_secret = ''
        options = self.call('GET', '/api/auth/options')
        self.assertFalse(options['body']['sms'])
        self.assertFalse(options['body']['wechat'])
        self.assertEqual(self.call('POST', '/api/auth/sms/send', {'phone': '13900000001'})['status'], 503)
        self.assertEqual(self.call('POST', '/api/auth/wechat/start', {})['status'], 503)
        self.service.deliver_sms.assert_not_awaited()

    def test_verified_phone_login_creates_three_table_records_and_http_only_cookies(self):
        result = self.login()
        self.assertEqual(result['body']['phone'], '13900000001')
        self.assertNotIn('password_hash', result['body'])
        self.assertNotIn('refresh_token', result['body'])
        cookies = '\n'.join(value for key, value in result['headers'] if key.lower() == 'set-cookie')
        self.assertIn('HttpOnly', cookies)
        self.assertIn('Path=/api/auth', cookies)
        self.assertIn('SameSite=lax', cookies)
        self.assertEqual(self.call('GET', '/api/auth/me')['status'], 200)
        with self.database.connection() as connection:
            identity = connection.execute('SELECT * FROM credentials').fetchone()
            session = connection.execute('SELECT * FROM sessions').fetchone()
        self.assertEqual(identity['provider'], 'phone')
        self.assertEqual(identity['user_id'], result['body']['id'])
        self.assertEqual(session['kind'], 'jwt')
        self.assertNotEqual(session['refresh_hash'], self.client.cookies[auth_mvp.REFRESH_COOKIE])

    def test_phone_login_reuses_only_an_explicitly_verified_existing_phone(self):
        with self.database.connection() as connection:
            connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)', ('13900000001', '已有用户', hash_password('password-test')))
            user_id = connection.execute('SELECT id FROM users WHERE phone=?', ('13900000001',)).fetchone()['id']
            connection.execute('INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                               (user_id, 'phone', '13900000001', int(time.time())))
        result = self.login()
        self.assertEqual(result['body']['id'], user_id)
        self.assertEqual(result['body']['name'], '已有用户')
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM users').fetchone()[0], 1)

    def test_sms_code_is_one_time_and_not_a_bypass_for_admin(self):
        code = self.code()
        payload = {'phone': '13900000001', 'code': code}
        self.assertEqual(self.call('POST', '/api/auth/sms/login', payload)['status'], 200)
        self.assertEqual(self.call('POST', '/api/auth/sms/login', payload)['status'], 401)
        with self.database.connection() as connection:
            connection.execute("UPDATE users SET role='admin',is_super_admin=1")
        self.service.attempts.clear()
        code = self.code()
        self.assertEqual(self.call('POST', '/api/auth/sms/login', {'phone': '13900000001', 'code': code})['status'], 403)

    def test_sms_invalid_attempts_expiry_and_send_cooldown(self):
        code = self.code()
        self.assertEqual(self.call('POST', '/api/auth/sms/send', {'phone': '13900000001'})['status'], 429)
        bad = '000000' if code != '000000' else '111111'
        for _ in range(5):
            self.assertEqual(self.call('POST', '/api/auth/sms/login', {'phone': '13900000001', 'code': bad})['status'], 401)
        self.assertEqual(self.call('POST', '/api/auth/sms/login', {'phone': '13900000001', 'code': code})['status'], 401)
        self.service.attempts.clear()
        code = self.code()
        self.service.codes['13900000001']['expires'] = time.monotonic() - 1
        self.assertEqual(self.call('POST', '/api/auth/sms/login', {'phone': '13900000001', 'code': code})['status'], 401)

    def test_failed_sms_delivery_never_arms_a_code(self):
        self.service.deliver_sms.side_effect = MallError(503, '短信服务暂时不可用')
        result = self.call('POST', '/api/auth/sms/send', {'phone': '13900000001'})
        self.assertEqual(result['status'], 503)
        self.assertNotIn('13900000001', self.service.codes)

    def test_invalid_input_and_frontend_supplied_wechat_identity_are_rejected(self):
        for payload in ({'phone': '123'}, {'phone': '１３９０００００００１'}, {'phone': '13900000001', 'extra': 'x'}):
            with self.subTest(payload=payload):
                self.assertEqual(self.call('POST', '/api/auth/sms/send', payload)['status'], 422)
        self.assertEqual(self.call('POST', '/api/auth/wechat/login', {'openid': 'forged'})['status'], 422)
        self.assertEqual(self.call('POST', '/api/auth/sms/send', {'phone': '13900000001'}, headers={'X-Requested-With': 'other'})['status'], 403)

    def test_refresh_rotates_and_reuse_revokes_the_session_and_clears_cookies(self):
        self.login()
        old = self.client.cookies[auth_mvp.REFRESH_COOKIE]
        access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        self.assertEqual(self.call('POST', '/api/auth/refresh', {})['status'], 200)
        self.assertNotEqual(self.client.cookies[auth_mvp.REFRESH_COOKIE], old)
        self.assertEqual(self.call('GET', '/api/auth/me')['status'], 200)
        replay = self.call('POST', '/api/auth/refresh', {}, headers={'Cookie': f'{auth_mvp.REFRESH_COOKIE}={old}'})
        self.assertEqual(replay['status'], 401)
        self.assertTrue(any('Max-Age=0' in value for key, value in replay['headers'] if key.lower() == 'set-cookie'))
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + access})['status'], 401)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sessions WHERE kind='jwt'").fetchone()[0], 0)

    def test_token_type_signature_expiry_and_logout_are_enforced(self):
        self.login()
        refresh = self.client.cookies[auth_mvp.REFRESH_COOKIE]
        access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + refresh})['status'], 401)
        claims = self.service.codec.decode(access, 'access')
        forged = jwt.encode(claims, 'wrong-' + 'b' * 40, algorithm='HS256', headers={'typ': 'at+jwt'})
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + forged})['status'], 401)
        unsigned = jwt.encode(claims, '', algorithm='none', headers={'typ': 'at+jwt'})
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + unsigned})['status'], 401)
        claims.update(iat=int(time.time()) - 10, exp=int(time.time()) - 1)
        expired = jwt.encode(claims, self.service.codec.secret, algorithm='HS256', headers={'typ': 'at+jwt'})
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + expired})['status'], 401)
        self.assertEqual(self.call('POST', '/api/auth/logout', {})['status'], 200)
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + access})['status'], 401)

    def test_new_web_login_revokes_previous_jwt_session(self):
        self.login()
        access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        self.service.attempts.clear()
        self.login()
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + access})['status'], 401)
        self.assertEqual(self.call('GET', '/api/auth/me')['status'], 200)

    def test_bearer_only_logout_revokes_the_authenticated_session(self):
        self.login()
        access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        headers = {'Authorization': 'Bearer ' + access, 'Cookie': ''}
        self.assertEqual(self.call('GET', '/api/auth/me', headers=headers)['status'], 200)
        self.assertEqual(self.call('POST', '/api/auth/logout', {}, headers=headers)['status'], 200)
        self.assertEqual(self.call('GET', '/api/auth/me', headers=headers)['status'], 401)

    def test_jwt_session_id_cannot_be_reused_as_a_legacy_cookie(self):
        self.login()
        access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        claims = self.service.codec.decode(access, 'access')
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Cookie': 'heima_session=' + claims['sid']})['status'], 401)
        claims.update(iat=int(time.time()) - 10, exp=int(time.time()) - 1)
        expired = jwt.encode(claims, self.service.codec.secret, algorithm='HS256', headers={'typ': 'at+jwt'})
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + expired})['status'], 401)
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Cookie': 'heima_session=' + claims['sid']})['status'], 401)

    def test_disabled_user_is_rejected_and_revoked_sessions_cannot_refresh(self):
        self.login()
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_active=0')
        self.assertEqual(self.call('GET', '/api/auth/me')['status'], 403)
        self.assertEqual(self.call('POST', '/api/auth/refresh', {})['status'], 403)
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_active=1')
            connection.execute('DELETE FROM sessions')
        self.assertEqual(self.call('POST', '/api/auth/refresh', {})['status'], 401)

    def test_wechat_flow_binds_state_to_browser_and_only_trusts_server_openid(self):
        result = self.call('POST', '/api/auth/wechat/start', {})
        self.assertEqual(result['status'], 200)
        url = urlsplit(result['body']['authorize_url'])
        self.assertEqual(url.netloc, 'open.weixin.qq.com')
        query = parse_qs(url.query)
        self.assertEqual(query['scope'], ['snsapi_login'])
        state = query['state'][0]
        valid_cookie = self.client.cookies[auth_mvp.STATE_COOKIE]
        invalid = self.call('POST', '/api/auth/wechat/login', {'code': 'authorization-code', 'state': state}, headers={'Cookie': 'unrelated=1'})
        self.assertEqual(invalid['status'], 401)
        self.service.exchange_wechat.assert_not_awaited()
        result = self.call('POST', '/api/auth/wechat/login', {'code': 'authorization-code', 'state': state}, headers={'Cookie': f'{auth_mvp.STATE_COOKIE}={valid_cookie}'})
        self.assertEqual(result['status'], 200, result)
        self.assertEqual(result['body']['phone'], '')
        self.assertEqual(self.call('GET', '/api/auth/me')['body']['phone'], '')
        self.assertEqual(self.call('GET', '/api/settings')['body']['phone'], '')
        self.service.exchange_wechat.assert_awaited_once_with('authorization-code')
        self.assertEqual(self.call('POST', '/api/auth/wechat/login', {'code': 'authorization-code', 'state': state})['status'], 401)
        with self.database.connection() as connection:
            row = connection.execute('SELECT * FROM credentials').fetchone()
        self.assertEqual(row['identifier'], 'wx-test-app:verified-server-openid')

    def test_legacy_session_survives_additive_schema_upgrade(self):
        with self.database.connection() as connection:
            result = connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)', ('13900000001', '旧用户', hash_password('old-password-test')))
            connection.execute('INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,?,?)', (token_hash('legacy-token'), result.lastrowid, int(time.time()) + 3600))
        self.database.initialize()
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Cookie': 'heima_session=legacy-token'})['status'], 200)


class AuthWSGITests(AuthContract, unittest.TestCase):
    def test_concurrent_same_code_does_not_create_duplicate_accounts(self):
        code = self.code()
        def attempt(_index):
            client = Client(self.application)
            return client.post('/api/auth/sms/login', {'phone': '13900000001', 'code': code})['status']
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(attempt, range(2))), [200, 401])
        with self.database.connection() as connection:
            for table in ('users', 'credentials', 'sessions'):
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 1)

    def open_application(self):
        from app.server import MallApplication
        self.application = MallApplication(self.path)
        self.client = Client(self.application)

    def call(self, method, path, payload=None, headers=None):
        response = self.client.request(method, path, payload, headers=headers)
        return {'status': response['status'], 'body': response['json'], 'text': response['body'].decode(), 'headers': response['headers']}


class AuthFastAPITests(AuthContract, unittest.TestCase):
    def open_application(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.client = self.enterContext(TestClient(self.application))

    def call(self, method, path, payload=None, headers=None):
        response = self.client.request(method, path, json=payload, headers={'X-Requested-With': 'HeimaMall', **(headers or {})})
        return {'status': response.status_code, 'body': response.json(), 'text': response.text, 'headers': response.headers.multi_items()}


class WechatTransportTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node.js 未安装')
    def test_browser_refresh_form_and_oauth_contracts(self):
        result = subprocess.run(['node', 'tests/test_auth_mvp_browser.js'], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    async def test_fragmented_json_is_accumulated_and_oversize_is_rejected(self):
        chunks = [b'{"open', b'id":"server-openid"}']

        class Content:
            async def iter_chunked(self, _size):
                for chunk in chunks:
                    yield chunk

        class Response:
            status = 200
            content = Content()
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass

        class Session:
            def __init__(self, **_kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass
            def get(self, *_args, **_kwargs): return Response()

        with patch('aiohttp.ClientSession', Session):
            service = auth_mvp.AuthService()
            self.assertEqual(await service.exchange_wechat('code'), 'server-openid')
            chunks[:] = [b'x' * 16385]
            with self.assertRaises(MallError) as error:
                await service.exchange_wechat('code')
            self.assertEqual(error.exception.status_code, 503)
