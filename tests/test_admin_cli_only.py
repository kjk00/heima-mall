"""HTTP can never grant administrator roles; only the local CLI can."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from app.database import Database
from app.routes import ROUTES
from app.server import MallApplication
from manage_admin import assign_admin
from tests.client import Client

ROOT = Path(__file__).resolve().parents[1]
PEERS = ('127.0.0.1', '::1', '::ffff:127.0.0.1', '198.51.100.42')
PROXY_HEADERS = ({}, {'X-Forwarded-For': '127.0.0.1'},
                 {'Forwarded': 'for=127.0.0.1;proto=https;host=localhost'},
                 {'X-Forwarded-For': '198.51.100.42',
                  'Forwarded': 'for=198.51.100.42;proto=https'})
CREDENTIALS = {'name': '本地授权测试', 'phone': '13900000001',
               'password': 'cli-admin-test-only'}


class _CLIOnlyAdminContract:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'COOKIE_SECURE': '0',
            'AUTH_JWT_SECRET': 'cli-admin-test-only-' + 'x' * 40,
            'SMS_GATEWAY_URL': 'https://sms.example.test/send',
            'SMS_GATEWAY_TOKEN': 'cli-admin-sms-stub',
            'WECHAT_APP_ID': '', 'WECHAT_APP_SECRET': '', 'WECHAT_REDIRECT_URI': '',
        }))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-cli-admin-'))
        self.path = Path(directory) / 'mall.db'
        self.open_application()
        self.database = Database(self.path)

    def snapshot(self):
        with self.database.connection() as connection:
            return {table: [tuple(row) for row in connection.execute(
                f'SELECT * FROM {table} ORDER BY 1')]
                for table in ('users', 'sessions', 'credentials', 'login_captchas')}

    def register(self):
        result = self.request('POST', '/api/auth/register', CREDENTIALS)
        self.assertEqual(result['status'], 201, result)
        self.assertEqual(result['json']['role'], 'customer')
        return result['json']

    def password_login(self):
        captcha = self.request('GET', '/api/auth/captcha')['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                      (captcha['captcha_id'],)).fetchone()['code']
        result = self.request('POST', '/api/admin/auth/login', {
            'phone': CREDENTIALS['phone'], 'password': CREDENTIALS['password'],
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        })
        self.assertEqual(result['status'], 200, result)
        return result['json']

    def run_cli(self, *arguments):
        environment = dict(os.environ)
        environment.update({key: '' for key in ('REDIS_URL', 'ELASTICSEARCH_URL',
            'RABBITMQ_URL', 'MONGODB_URL', 'OSS_ENDPOINT', 'PHOTO_SEARCH_API_KEY')})
        return subprocess.run([sys.executable, str(ROOT / 'manage_admin.py'),
            '--database', str(self.path), *arguments], cwd=ROOT, env=environment,
            capture_output=True, text=True, timeout=15)

    def assert_http_setup_unavailable(self, response, before):
        self.assertIn(response['status'], {404, 405}, response)
        self.assertFalse(any(name.lower() == 'set-cookie'
                             for name, _ in response['headers']), response)
        self.assertEqual(self.snapshot(), before)

    def test_empty_database_rejects_http_setup_for_local_external_and_proxy_peers(self):
        before = self.snapshot()
        self.assertEqual(before['users'], [])
        for peer in PEERS:
            for headers in PROXY_HEADERS:
                with self.subTest(peer=peer, headers=headers):
                    self.assert_http_setup_unavailable(self.request(
                        'POST', '/api/admin/setup', CREDENTIALS,
                        headers=headers, remote_addr=peer), before)

    def test_existing_customer_correct_password_cannot_be_promoted_over_http(self):
        registered = self.register()
        before = self.snapshot()
        for peer in PEERS:
            for headers in PROXY_HEADERS:
                with self.subTest(peer=peer, headers=headers):
                    self.assert_http_setup_unavailable(self.request(
                        'POST', '/api/admin/setup', CREDENTIALS,
                        headers=headers, remote_addr=peer), before)
        current = self.request('GET', '/api/auth/me')
        self.assertEqual(current['status'], 200)
        self.assertEqual(current['json']['id'], registered['id'])
        self.assertEqual(current['json']['role'], 'customer')
        self.assertEqual(self.request('GET', '/api/admin/auth/me')['status'], 403)

    def test_status_is_read_only_and_never_permits_setup_before_or_after_cli(self):
        for authorized in (False, True):
            if authorized:
                self.register()
                with self.database.connection() as connection:
                    assign_admin(connection, CREDENTIALS['phone'], super_admin=True)
            before = self.snapshot()
            for peer in PEERS:
                with self.subTest(authorized=authorized, peer=peer):
                    result = self.request('GET', '/api/admin/setup',
                                          remote_addr=peer, headers=PROXY_HEADERS[-1])
                    self.assertEqual(result['status'], 200)
                    self.assertEqual(result['json'], {
                        'setup_required': not authorized, 'can_setup': False})
                    self.assertEqual(self.snapshot(), before)
                    self.assertFalse(any(name.lower() == 'set-cookie'
                                         for name, _ in result['headers']))
            if authorized:
                self.assert_http_setup_unavailable(self.request(
                    'POST', '/api/admin/setup', CREDENTIALS), before)

    def test_public_api_does_not_advertise_setup_or_accept_privilege_fields(self):
        schema = self.request('GET', '/openapi.json')['json']
        self.assertNotIn('post', schema['paths'].get('/api/admin/setup', {}))
        self.assertFalse(any(route.method == 'POST' and route.path == '/api/admin/setup'
                             for route in ROUTES))
        if hasattr(self.application, 'routes'):
            self.assertFalse(any(getattr(route, 'path', '') == '/api/admin/setup'
                                 and 'POST' in getattr(route, 'methods', set())
                                 for route in self.application.routes))
        before = self.snapshot()
        for extra in ({'role': 'admin'}, {'is_super_admin': True}, {'store_id': 2}):
            with self.subTest(extra=extra):
                result = self.request('POST', '/api/auth/register', CREDENTIALS | extra)
                self.assertEqual(result['status'], 422, result)
                self.assertEqual(self.snapshot(), before)

    def test_real_cli_revokes_legacy_and_jwt_sessions_and_survives_restart(self):
        registered = self.register()
        legacy = self.client.cookies.get('heima_session')
        with self.database.connection() as connection:
            original_hash = connection.execute('SELECT password_hash FROM users WHERE id=?',
                                               (registered['id'],)).fetchone()[0]
            connection.execute(
                'INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)',
                (registered['id'], 'phone', CREDENTIALS['phone'], int(time.time())))
        self.application.state.auth_mvp.deliver_sms = AsyncMock()
        sent = self.request('POST', '/api/auth/sms/send', {'phone': CREDENTIALS['phone']})
        self.assertEqual(sent['status'], 200, sent)
        code = self.application.state.auth_mvp.deliver_sms.call_args.args[1]
        logged_in = self.request('POST', '/api/auth/sms/login',
                                 {'phone': CREDENTIALS['phone'], 'code': code})
        self.assertEqual(logged_in['status'], 200, logged_in)
        access = self.client.cookies.get('heima_access')
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 2)
        completed = self.run_cli('--phone', CREDENTIALS['phone'], '--super-admin')
        self.assertEqual(completed.returncode, 0, completed.stderr)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT password_hash FROM users WHERE id=?',
                                               (registered['id'],)).fetchone()[0], original_hash)
        self.assertEqual(self.request('GET', '/api/auth/me',
                                      headers={'Cookie': 'heima_session=' + legacy})['status'], 401)
        self.assertEqual(self.request('GET', '/api/auth/me',
                                      headers={'Authorization': 'Bearer ' + access})['status'], 401)
        self.open_application()
        self.assertEqual(self.request('GET', '/api/admin/setup')['json'],
                         {'setup_required': False, 'can_setup': False})
        manager = self.password_login()
        self.assertEqual(manager['id'], registered['id'])
        self.assertTrue(manager['is_super_admin'])
        self.assertIsNone(manager['store_id'])
        self.assertEqual(self.request('GET', '/api/admin/dashboard')['status'], 200)

    def test_cli_store_assignment_preserves_scope_after_restart(self):
        self.register()
        completed = self.run_cli('--phone', CREDENTIALS['phone'], '--store-id', '2')
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(self.request('GET', '/api/auth/me')['status'], 401)
        self.open_application()
        manager = self.password_login()
        self.assertFalse(manager['is_super_admin'])
        self.assertEqual(manager['store_id'], 2)
        self.assertEqual(self.request('GET', '/api/admin/stores/2')['status'], 200)
        self.assertEqual(self.request('GET', '/api/admin/stores/3')['status'], 404)

    def test_cli_refuses_unknown_accounts_without_side_effects(self):
        before = self.snapshot()
        completed = self.run_cli('--phone', CREDENTIALS['phone'], '--super-admin')
        self.assertEqual(completed.returncode, 1, completed)
        self.assertEqual(self.snapshot(), before)


class WSGICLIOnlyAdminTests(_CLIOnlyAdminContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)
        self.client = Client(self.application)

    def request(self, method, path, payload=None, headers=None, remote_addr='127.0.0.1'):
        return self.client.request(method, path, payload, headers=headers, remote_addr=remote_addr)


class FastAPICLIOnlyAdminTests(_CLIOnlyAdminContract, unittest.TestCase):
    def open_application(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.client = self.enterContext(TestClient(self.application, client=('127.0.0.1', 12345)))

    def request(self, method, path, payload=None, headers=None, remote_addr='127.0.0.1'):
        with patch.object(self.client._transport, 'client', (remote_addr, 12345)):
            response = self.client.request(method, path, json=payload, headers={
                'X-Requested-With': 'HeimaMall', **(headers or {}),
            })
        return {'status': response.status_code, 'json': response.json(),
                'headers': response.headers.multi_items()}


if __name__ == '__main__':
    unittest.main()
