"""Independent login edge cases; isolated SQLite and controlled providers only.

Existing helpers are reused, but existing test classes are not inherited or
collected again. Regression expectations run normally rather than as xfails.
"""
import asyncio
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import aiohttp
import jwt

from app import auth_mvp
from app.errors import MallError
from tests import test_auth_mvp as existing
from tests.client import Client


class IndependentAuthContract:
    setUp = existing.AuthContract.setUp
    code = existing.AuthContract.code
    login = existing.AuthContract.login

    def identity_snapshot(self):
        with self.database.connection() as connection:
            return {table: [dict(row) for row in connection.execute('SELECT * FROM ' + table + ' ORDER BY 1,2')]
                    for table in ('users', 'credentials', 'sessions', 'cart_items')}

    def assert_identity_rejected(self, phone, status=409):
        before = self.identity_snapshot()
        result = self.call('POST', '/api/auth/sms/login', {'phone': phone, 'code': self.code(phone)})
        self.assertEqual(result['status'], status, result)
        self.assertEqual(self.identity_snapshot(), before)
        self.assertFalse(any(key.lower() == 'set-cookie' and (
            auth_mvp.ACCESS_COOKIE + '=' in value or auth_mvp.REFRESH_COOKIE + '=' in value)
            for key, value in result['headers']))
        return result

    def wechat_challenge(self):
        result = self.call('POST', '/api/auth/wechat/start', {})
        self.assertEqual(result['status'], 200, result)
        return parse_qs(urlsplit(result['body']['authorize_url']).query)['state'][0]

    def test_refresh_uses_only_refresh_cookie_and_wrong_type_does_not_revoke(self):
        self.login()
        access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        refresh = self.client.cookies[auth_mvp.REFRESH_COOKIE]
        result = self.call('POST', '/api/auth/refresh', {}, headers={
            'Cookie': '', 'Authorization': 'Bearer ' + refresh})
        self.assertEqual(result['status'], 401)
        result = self.call('POST', '/api/auth/refresh', {}, headers={
            'Cookie': auth_mvp.REFRESH_COOKIE + '=' + access})
        self.assertEqual(result['status'], 401)
        self.assertEqual(self.call('GET', '/api/auth/me')['status'], 200)
        self.assertEqual(self.call('POST', '/api/auth/refresh', {})['status'], 200)

    def test_refresh_never_extends_database_absolute_deadline(self):
        self.login()
        deadline = int(time.time()) + 120
        with self.database.connection() as connection:
            connection.execute("UPDATE sessions SET expires_at=? WHERE kind='jwt'", (deadline,))
        for _ in range(2):
            self.assertEqual(self.call('POST', '/api/auth/refresh', {})['status'], 200)
            for cookie, use in ((auth_mvp.ACCESS_COOKIE, 'access'),
                                (auth_mvp.REFRESH_COOKIE, 'refresh')):
                self.assertEqual(self.service.codec.decode(self.client.cookies[cookie], use)['exp'], deadline)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT expires_at FROM sessions').fetchone()['expires_at'], deadline)

    def test_user_claim_cannot_borrow_another_accounts_valid_session_id(self):
        first = self.login()['body']['id']
        access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        second = self.login('13900000002')['body']['id']
        self.assertNotEqual(first, second)
        claims = self.service.codec.decode(access, 'access')
        claims['sub'] = str(second)
        crossed = jwt.encode(claims, self.service.codec.secret, algorithm='HS256', headers={'typ': 'at+jwt'})
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + crossed})['status'], 401)
        self.assertEqual(self.call('GET', '/api/auth/me')['body']['id'], second)

    def test_logout_one_account_preserves_another_accounts_session(self):
        first = self.login()['body']['id']
        first_access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        second = self.login('13900000002')['body']['id']
        second_access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        second_refresh = self.client.cookies[auth_mvp.REFRESH_COOKIE]
        self.assertEqual(self.call('POST', '/api/auth/logout', {}, headers={
            'Cookie': '', 'Authorization': 'Bearer ' + first_access})['status'], 200)
        self.assertEqual(self.call('GET', '/api/auth/me', headers={
            'Cookie': '', 'Authorization': 'Bearer ' + first_access})['status'], 401)
        result = self.call('GET', '/api/auth/me', headers={
            'Cookie': '', 'Authorization': 'Bearer ' + second_access})
        self.assertEqual(result['status'], 200)
        self.assertEqual(result['body']['id'], second)
        self.assertNotEqual(first, second)
        self.assertEqual(self.call('POST', '/api/auth/refresh', {}, headers={
            'Cookie': auth_mvp.REFRESH_COOKIE + '=' + second_refresh})['status'], 200)

    def test_cross_origin_refresh_and_logout_do_not_mutate_session(self):
        self.login()
        refresh = self.client.cookies[auth_mvp.REFRESH_COOKIE]
        for route in ('/api/auth/refresh', '/api/auth/logout'):
            for headers in ({'Origin': 'https://attacker.invalid'},
                            {'Origin': 'null'}, {'X-Requested-With': ''}):
                with self.subTest(route=route, headers=headers):
                    self.assertEqual(self.call('POST', route, {}, headers=headers)['status'], 403)
        self.assertEqual(self.client.cookies[auth_mvp.REFRESH_COOKIE], refresh)
        self.assertEqual(self.call('GET', '/api/auth/me')['status'], 200)

    def test_reissued_otp_invalidates_old_code_without_locking_other_phone(self):
        phone = '13900000001'
        with patch('app.auth_mvp.secrets.randbelow', side_effect=[123456, 654321]):
            old = self.code(phone)
            self.service.attempts.clear()  # Bypass the wait only, not OTP validation.
            new = self.code(phone)
        self.assertNotEqual(old, new)
        self.assertEqual(self.call('POST', '/api/auth/sms/login', {'phone': '13900000002', 'code': new})['status'], 401)
        self.assertEqual(self.service.codes[phone]['attempts'], 0)
        self.assertEqual(self.call('POST', '/api/auth/sms/login', {'phone': phone, 'code': old})['status'], 401)
        self.assertEqual(self.call('POST', '/api/auth/sms/login', {'phone': phone, 'code': new})['status'], 200)
        self.assertNotIn(phone, self.service.codes)

    def test_oauth_failure_consumes_state_and_cannot_retry_provider(self):
        state = self.wechat_challenge()
        cookie = self.client.cookies[auth_mvp.STATE_COOKIE]
        self.service.exchange_wechat.side_effect = MallError(503, '微信登录暂时不可用')
        payload = {'code': 'stub-code', 'state': state}
        headers = {'Cookie': auth_mvp.STATE_COOKIE + '=' + cookie}
        self.assertEqual(self.call('POST', '/api/auth/wechat/login', payload, headers=headers)['status'], 503)
        self.assertEqual(self.call('POST', '/api/auth/wechat/login', payload, headers=headers)['status'], 401)
        self.service.exchange_wechat.assert_awaited_once()
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM credentials').fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM users').fetchone()[0], 0)

    def test_expired_oauth_state_never_calls_identity_provider(self):
        state = self.wechat_challenge()
        self.service.states[state]['expires'] = time.monotonic() - 1
        result = self.call('POST', '/api/auth/wechat/login', {'code': 'stub-code', 'state': state})
        self.assertEqual(result['status'], 401)
        self.service.exchange_wechat.assert_not_awaited()

    def test_repeated_verified_openid_reuses_identity_but_revokes_old_web_token(self):
        identities = []
        old_access = None
        for _ in range(2):
            state = self.wechat_challenge()
            result = self.call('POST', '/api/auth/wechat/login', {'code': 'stub-code', 'state': state})
            self.assertEqual(result['status'], 200, result)
            identities.append(result['body']['id'])
            if old_access is None:
                old_access = self.client.cookies[auth_mvp.ACCESS_COOKIE]
        self.assertEqual(identities[0], identities[1])
        self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': 'Bearer ' + old_access})['status'], 401)
        with self.database.connection() as connection:
            for table in ('users', 'credentials', 'sessions'):
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 1)

    def test_secure_cookie_flags_and_scopes_are_individually_enforced(self):
        with patch.dict('os.environ', {'COOKIE_SECURE': '1'}):
            result = self.login()
        cookies = SimpleCookie()
        for key, value in result['headers']:
            if key.lower() == 'set-cookie':
                cookies.load(value)
        for name, path in ((auth_mvp.ACCESS_COOKIE, '/'), (auth_mvp.REFRESH_COOKIE, '/api/auth')):
            self.assertTrue(cookies[name]['secure'])
            self.assertTrue(cookies[name]['httponly'])
            self.assertEqual(cookies[name]['samesite'].lower(), 'lax')
            self.assertEqual(cookies[name]['path'], path)
            self.assertNotIn(cookies[name].value, result['text'])
        self.assertIn(('cache-control', 'no-store'), [(key.lower(), value) for key, value in result['headers']])

    def test_missing_jwt_configuration_disables_providers_before_any_call(self):
        self.service.codec = None
        self.assertEqual(self.call('GET', '/api/auth/options')['body'], {
            'password': True, 'sms': False, 'wechat': False, 'jwt': False,
            'session_mode': 'session-cookie', 'session_backend': 'database',
            'jwt_providers': [], 'deployment': 'single-worker'})
        for route, payload in (
                ('/api/auth/sms/send', {'phone': '13900000001'}),
                ('/api/auth/sms/login', {'phone': '13900000001', 'code': '123456'}),
                ('/api/auth/wechat/start', {}),
                ('/api/auth/wechat/login', {'code': 'stub-code', 'state': 's' * 32}),
                ('/api/auth/refresh', {})):
            with self.subTest(route=route):
                self.assertEqual(self.call('POST', route, payload)['status'], 503)
        self.service.deliver_sms.assert_not_awaited()
        self.service.exchange_wechat.assert_not_awaited()

    def test_invalid_authorization_header_cannot_fall_back_to_good_cookie(self):
        self.login()
        for header in ('Basic abc', 'bearer abc', 'Bearer ', 'Bearer two words'):
            with self.subTest(header=header):
                self.assertEqual(self.call('GET', '/api/auth/me', headers={'Authorization': header})['status'], 401)
        self.assertEqual(self.call('GET', '/api/auth/me')['status'], 200)

    def test_sms_cannot_claim_unverified_password_account_or_its_assets(self):
        phone, password = '13900000001', 'known-attacker-test-password'
        registered = self.call('POST', '/api/auth/register', {'phone': phone, 'password': password, 'name': '预注册用户'})
        self.assertEqual(registered['status'], 201)
        original_id = registered['body']['id']
        old_session = self.client.cookies['heima_session']
        with self.database.connection() as connection:
            product = connection.execute('SELECT id FROM products ORDER BY id LIMIT 1').fetchone()
            self.assertIsNotNone(product)
            connection.execute('INSERT INTO cart_items(user_id,product_id,quantity) VALUES (?,?,?)',
                               (original_id, product['id'], 2))
        denied = self.assert_identity_rejected(phone)
        self.assertIn('尚未绑定短信登录', denied['body']['detail'])
        self.assertNotIn(auth_mvp.ACCESS_COOKIE, self.client.cookies)
        self.assertNotIn(auth_mvp.REFRESH_COOKIE, self.client.cookies)
        legacy_headers = {'Cookie': 'heima_session=' + old_session}
        legacy = self.call('GET', '/api/auth/me', headers=legacy_headers)
        self.assertEqual(legacy['status'], 200)
        self.assertEqual(legacy['body']['id'], original_id)
        self.assertEqual(self.call('GET', '/api/cart', headers=legacy_headers)['body']['count'], 2)
        captcha = self.call('GET', '/api/auth/captcha')['body']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?', (captcha['captcha_id'],)).fetchone()['code']
        password_login = self.call('POST', '/api/auth/login', {
            'phone': phone, 'password': password, 'captcha_id': captcha['captcha_id'], 'captcha_code': code},
            headers={'Cookie': ''})
        self.assertEqual(password_login['status'], 200)
        self.assertEqual(password_login['body']['id'], original_id)
        fresh = self.login('13900000002')
        self.assertNotEqual(fresh['body']['id'], original_id)
        self.assertEqual(self.call('GET', '/api/cart')['body']['count'], 0)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM users').fetchone()[0], 2)
            credential = connection.execute('SELECT * FROM credentials').fetchone()
            self.assertEqual(credential['identifier'], '13900000002')
            self.assertEqual(credential['user_id'], fresh['body']['id'])
            self.assertGreater(credential['verified_at'], 0)
            self.assertEqual(connection.execute('SELECT quantity FROM cart_items WHERE user_id=?',
                                               (original_id,)).fetchone()['quantity'], 2)

    def test_unverified_phone_credentials_cannot_issue_tokens_or_mutate_accounts(self):
        for index, verified_at in enumerate((0, -1), 1):
            phone = '1390000000' + str(index)
            with self.subTest(verified_at=verified_at):
                with self.database.connection() as connection:
                    user_id = connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                        (phone, '未验证归属', 'unchanged-test-hash')).lastrowid
                    connection.execute('INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                        (user_id, 'phone', phone, verified_at))
                self.assert_identity_rejected(phone)

    def test_orphan_phone_credentials_cannot_be_rebound_or_create_accounts(self):
        for index, matching_user in enumerate((False, True), 1):
            phone = '1390000000' + str(index)
            with self.subTest(matching_legacy_user=matching_user):
                with self.database.connection() as connection:
                    if matching_user:
                        connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                            (phone, '不可接管的旧账号', 'unchanged-test-hash'))
                    # Deliberately corrupt only this temporary SQLite fixture.
                    connection.execute('PRAGMA foreign_keys=OFF')
                    connection.execute('INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                        (999999 + index, 'phone', phone, int(time.time())))
                    connection.execute('PRAGMA foreign_keys=ON')
                self.assert_identity_rejected(phone)

    def test_verified_phone_credential_must_match_its_owners_phone(self):
        with self.database.connection() as connection:
            owner = connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                ('13900000001', '凭证原归属', 'unchanged-test-hash')).lastrowid
            connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                ('13900000002', '同号旧账号', 'unchanged-test-hash'))
            connection.execute('INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                (owner, 'phone', '13900000002', int(time.time())))
        self.assert_identity_rejected('13900000002')

    def test_sms_admin_and_disabled_boundaries_preserve_existing_records(self):
        for index, (role, active, verified) in enumerate((
                ('admin', 1, False), ('admin', 1, True),
                ('customer', 0, False), ('customer', 0, True)), 1):
            phone = '1390000000' + str(index)
            with self.subTest(role=role, active=active, verified=verified):
                with self.database.connection() as connection:
                    user_id = connection.execute(
                        'INSERT INTO users(phone,name,password_hash,role,is_active) VALUES (?,?,?,?,?)',
                        (phone, '受限账号', 'unchanged-test-hash', role, active)).lastrowid
                    if verified:
                        connection.execute('INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                            (user_id, 'phone', phone, int(time.time())))
                self.assert_identity_rejected(phone, 403)

    def test_phone_ownership_is_revalidated_after_the_user_lock(self):
        from app.async_contract import SyncConnectionAdapter
        from app.async_database import AsyncConnection
        phone = '13900000001'
        with self.database.connection() as connection:
            owner = connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                (phone, '已验证用户', 'unchanged-test-hash')).lastrowid
            other = connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                ('13900000002', '另一用户', 'another-unchanged-test-hash')).lastrowid
            connection.execute('INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                (owner, 'phone', phone, int(time.time())))
        mutations = (
            ('verification removed', 'UPDATE credentials SET verified_at=0 WHERE user_id=?', (owner,)),
            ('credential reassigned', 'UPDATE credentials SET user_id=? WHERE user_id=?', (other, owner)),
            ('credential deleted', 'DELETE FROM credentials WHERE user_id=?', (owner,)),
            ('owner phone changed', 'UPDATE users SET phone=? WHERE id=?', ('13900000003', owner)),
        )
        for label, sql, parameters in mutations:
            with self.subTest(change_after_user_lock=label):
                def inject_after_lock(original):
                    async def locked(connection, user_id):
                        result = await original(connection, user_id)
                        # Deterministic interleaving in the isolated transaction;
                        # rejected requests must roll this fixture mutation back.
                        await connection.execute(sql, parameters)
                        return result
                    return locked
                with patch.object(SyncConnectionAdapter, 'lock_user', inject_after_lock(SyncConnectionAdapter.lock_user)), \
                     patch.object(AsyncConnection, 'lock_user', inject_after_lock(AsyncConnection.lock_user)):
                    self.assert_identity_rejected(phone)
                self.service.attempts.clear()


class IndependentAuthWSGITests(IndependentAuthContract, unittest.TestCase):
    open_application = existing.AuthWSGITests.open_application
    call = existing.AuthWSGITests.call

    def test_concurrent_oauth_state_is_consumed_exactly_once(self):
        state = self.wechat_challenge()
        cookie = self.client.cookies[auth_mvp.STATE_COOKIE]
        def attempt(_index):
            client = Client(self.application)
            return client.post('/api/auth/wechat/login', {'state': state, 'code': 'stub-code'},
                               headers={'Cookie': auth_mvp.STATE_COOKIE + '=' + cookie})['status']
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(attempt, range(2))), [200, 401])
        self.service.exchange_wechat.assert_awaited_once()


class IndependentAuthFastAPITests(IndependentAuthContract, unittest.TestCase):
    open_application = existing.AuthFastAPITests.open_application
    call = existing.AuthFastAPITests.call


class IndependentTokenBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.codec = auth_mvp.TokenCodec('independent-test-secret-' + 'a' * 40)
        self.claims = self.codec.decode(self.codec.encode(7, 's' * 32, 'access'), 'access')

    def reject(self, claims, headers=None):
        token = jwt.encode(claims, self.codec.secret, algorithm='HS256', headers=headers or {'typ': 'at+jwt'})
        with self.assertRaises(MallError) as error:
            self.codec.decode(token, 'access')
        self.assertEqual(error.exception.status_code, 401)
        self.assertNotIn(self.codec.secret, error.exception.detail)

    def test_each_required_claim_is_mandatory(self):
        for key in self.claims:
            with self.subTest(claim=key):
                self.reject({name: value for name, value in self.claims.items() if name != key})

    def test_claim_type_scope_and_time_boundaries_are_rejected(self):
        now = int(time.time())
        for key, value in (
                ('iss', 'other-app'), ('aud', 'other-client'), ('aud', ['heima-web']),
                ('sub', '0'), ('sub', '-1'), ('sub', '1' * 20), ('sub', 7),
                ('sid', 'short'), ('sid', 'x' * 101), ('sid', '../' + 'x' * 30),
                ('jti', None), ('token_use', 'refresh'), ('iat', True),
                ('iat', str(now)), ('iat', now + 100), ('exp', float(now + 100)),
                ('exp', str(now + 100)), ('exp', self.claims['iat']), ('nbf', now + 100)):
            with self.subTest(claim=key, value=value):
                self.reject(self.claims | {key: value})
        self.reject(self.claims, {'typ': 'rt+jwt'})

    def test_non_string_and_oversized_token_inputs_are_sanitized(self):
        for token in (None, b'abc', 1, {}, 'a' * 4097):
            with self.subTest(kind=type(token).__name__), self.assertRaises(MallError) as error:
                self.codec.decode(token, 'access')
            self.assertEqual(error.exception.status_code, 401)


class IndependentProviderBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = auth_mvp.AuthService()

    async def test_sms_transport_timeout_and_non_200_are_sanitized(self):
        captured = {}
        result = SimpleNamespace(status=302)
        class Session:
            def __init__(self, **kwargs): captured.update(kwargs)
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass
            @asynccontextmanager
            async def post(self, url, **kwargs):
                captured.update(url=url, **kwargs)
                yield result
        with patch('aiohttp.ClientSession', Session):
            with self.assertRaises(MallError) as error:
                await self.service.deliver_sms('13900000001', '123456')
            self.assertEqual(error.exception.status_code, 503)
        self.assertFalse(captured['allow_redirects'])
        self.assertEqual(captured['json']['expires_in'], auth_mvp.CHALLENGE_SECONDS)
        for failure in (TimeoutError('private-provider-secret'), aiohttp.ClientError('private-provider-secret')):
            with self.subTest(failure=type(failure).__name__), patch('aiohttp.ClientSession', side_effect=failure):
                with self.assertRaises(MallError) as error:
                    await self.service.deliver_sms('13900000001', '123456')
                self.assertEqual(error.exception.status_code, 503)
                self.assertNotIn('private-provider-secret', error.exception.detail)

    async def test_oauth_transport_rejects_bad_json_upstream_errors_and_timeouts(self):
        body, status = b'{}', 200
        class Content:
            async def iter_chunked(self, _size): yield body
        class Session:
            def __init__(self, **_): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass
            @asynccontextmanager
            async def get(self, *_args, **kwargs):
                self_test.assertFalse(kwargs['allow_redirects'])
                yield SimpleNamespace(status=status, content=Content())
        self_test = self
        with patch('aiohttp.ClientSession', Session):
            for body, status, expected in (
                    (b'not json', 200, 503), (b'[]', 200, 503),
                    (b'{"errcode":40029,"errmsg":"private-provider-secret"}', 200, 401),
                    (b'{"openid":"../../invalid"}', 200, 401),
                    (b'{"openid":123}', 200, 401), (b'{}', 502, 503)):
                with self.subTest(body=body, status=status), self.assertRaises(MallError) as error:
                    await self.service.exchange_wechat('stub-code')
                self.assertEqual(error.exception.status_code, expected)
                self.assertNotIn('private-provider-secret', error.exception.detail)
        with patch('aiohttp.ClientSession', side_effect=TimeoutError('private-provider-secret')):
            with self.assertRaises(MallError) as error:
                await self.service.exchange_wechat('stub-code')
            self.assertEqual(error.exception.status_code, 503)
            self.assertNotIn('private-provider-secret', error.exception.detail)

    async def test_pending_or_cancelled_sms_delivery_never_arms_login(self):
        with patch.dict('os.environ', {'AUTH_JWT_SECRET': 'test-' + 'a' * 40,
                'SMS_GATEWAY_URL': 'https://sms.example.invalid/send', 'SMS_GATEWAY_TOKEN': 'stub'}):
            service = auth_mvp.AuthService()
        entered = asyncio.Event()
        async def pending(_phone, _code):
            entered.set()
            await asyncio.Event().wait()
        service.deliver_sms = pending
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(auth_mvp=service)), client=SimpleNamespace(host='test-host'))
        phone = '13900000001'
        task = asyncio.create_task(auth_mvp.sms_send(SimpleNamespace(phone=phone), request))
        await asyncio.wait_for(entered.wait(), 2)
        try:
            self.assertFalse(service.codes[phone]['ready'])
            with self.assertRaises(MallError) as error:
                await auth_mvp.sms_login(SimpleNamespace(phone=phone, code='123456'), request, None, None)
            self.assertEqual(error.exception.status_code, 401)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        self.assertNotIn(phone, service.codes)


@unittest.skipUnless(shutil.which('node'), 'Node.js 未安装')
class IndependentBrowserAuthTests(unittest.TestCase):
    def run_browser(self, *arguments):
        result = subprocess.run(['node', 'tests/test_auth_mvp_independent_browser.js', *arguments],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_complete_scripts_initialize_and_handle_login_provider_failures(self):
        self.run_browser()

    def test_refresh_network_failure_clears_old_account_ui(self):
        self.run_browser('--refresh-network-failure')
