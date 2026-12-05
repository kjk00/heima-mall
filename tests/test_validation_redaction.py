"""Validation errors never echo credentials, including outside RequestGuard."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


AVAILABLE = all(importlib.util.find_spec(name) for name in
                ('fastapi', 'httpx', 'sqlalchemy', 'aiosqlite', 'greenlet'))
LOGIN_PATHS = ('/api/auth/login', '/api/admin/auth/login',
               '/api/admin/auth/store-login', '/api/admin/auth/super-login')
PASSWORD = 'synthetic-validation-password-only'
NEW_PASSWORD = 'synthetic-new-validation-password-only'


@unittest.skipUnless(AVAILABLE, 'FastAPI test dependencies are not installed')
class ValidationRedactionTests(unittest.TestCase):
    def setUp(self):
        # No local configuration, external services, or business databases.
        self.enterContext(patch.dict(os.environ, {
            'DATABASE_BACKEND': 'sqlite', 'COOKIE_SECURE': '0',
        }, clear=True))
        from app.main import create_app
        self.environment_loader = self.enterContext(patch(
            'app.main.load_environment', side_effect=AssertionError('Local configuration is forbidden')))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-redaction-'))
        self.path = Path(directory) / 'test.db'
        self.application = create_app(self.path)

    def client(self, *, framework_only=False):
        from fastapi.testclient import TestClient
        from app.request_guard import RequestGuard
        if framework_only:
            # Exercise the framework fallback independently of the existing
            # raw-body guard, which already rejects most malformed models.
            self.application.user_middleware = [middleware for middleware
                in self.application.user_middleware if middleware.cls is not RequestGuard]
        return self.enterContext(TestClient(self.application, headers={
            'X-Requested-With': 'HeimaMall',
        }))

    def assert_redacted(self, response, *, status=422, framework=False):
        self.assertEqual(response.status_code, status, response.text)
        for secret in (PASSWORD, NEW_PASSWORD):
            self.assertNotIn(secret, response.text)
        self.assertNotIn('set-cookie', response.headers)
        self.assertEqual(response.headers.get('cache-control'), 'no-store')
        if framework:
            detail = response.json()['detail']
            self.assertIsInstance(detail, list)
            self.assertTrue(detail)
            for error in detail:
                self.assertEqual(set(error), {'type', 'loc', 'msg'})
                self.assertIsInstance(error['msg'], str)

    def register(self, client):
        response = client.post('/api/auth/register', json={
            'phone': '13900000001', 'name': '合成脱敏测试', 'password': PASSWORD,
        })
        self.assertEqual(response.status_code, 201, response.text)

    def test_real_guarded_login_routes_and_registration_keep_safe_422(self):
        client = self.client()
        for path in LOGIN_PATHS:
            with self.subTest(path=path):
                self.assert_redacted(client.post(path, json={
                    'phone': 'invalid', 'password': PASSWORD,
                }))
        self.assert_redacted(client.post('/api/auth/register', json={
            'phone': 'invalid', 'name': '合成脱敏测试', 'password': PASSWORD,
        }))

    def test_authenticated_password_validation_keeps_safe_422(self):
        client = self.client()
        self.register(client)
        self.assert_redacted(client.post('/api/settings/password', json={
            'old_password': PASSWORD, 'new_password': PASSWORD,
        }))

    def test_framework_fallback_redacts_all_password_models(self):
        client = self.client(framework_only=True)
        for path in LOGIN_PATHS:
            with self.subTest(path=path):
                self.assert_redacted(client.post(path, json={
                    'phone': 'invalid', 'password': PASSWORD,
                }), framework=True)
        self.assert_redacted(client.post('/api/auth/register', json={
            'phone': 'invalid', 'name': '合成脱敏测试', 'password': PASSWORD,
        }), framework=True)
        self.register(client)
        self.assert_redacted(client.post('/api/settings/password', json={
            'old_password': PASSWORD, 'new_password': PASSWORD,
        }), framework=True)

    def test_custom_validator_message_and_context_cannot_echo_passwords(self):
        from fastapi.exceptions import RequestValidationError

        @self.application.post('/api/redaction-fixture')
        async def fixture():
            raise RequestValidationError([{
                'type': 'value_error', 'loc': ('body', 'password'),
                'msg': 'Invalid submitted password: ' + PASSWORD,
                'input': {'password': PASSWORD, 'new_password': NEW_PASSWORD},
                'ctx': {'error': ValueError(NEW_PASSWORD)},
            }], body={'password': PASSWORD})

        client = self.client()
        response = client.post('/api/redaction-fixture', json={})
        self.assert_redacted(response, framework=True)
        self.assertEqual(response.json()['detail'][0]['loc'], ['body', 'password'])

    def test_framework_query_validation_keeps_location_without_input(self):
        client = self.client()
        response = client.get('/api/products', params={'page': PASSWORD})
        self.assert_redacted(response, framework=True)
        self.assertEqual(response.json()['detail'][0]['loc'], ['query', 'page'])

    def test_valid_schema_wrong_password_preserves_401_for_all_login_routes(self):
        from app.database import Database
        client = self.client()
        self.register(client)
        client.cookies.clear()
        database = Database(self.path)
        for path in LOGIN_PATHS:
            with self.subTest(path=path):
                captcha = client.get('/api/auth/captcha').json()
                with database.connection() as connection:
                    code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                        (captcha['captcha_id'],)).fetchone()[0]
                    before = connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0]
                response = client.post(path, json={
                    'phone': '13900000001', 'password': NEW_PASSWORD,
                    'captcha_id': captcha['captcha_id'], 'captcha_code': code,
                })
                self.assert_redacted(response, status=401)
                with database.connection() as connection:
                    self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], before)

    def test_unauthenticated_password_change_preserves_401(self):
        client = self.client()
        response = client.post('/api/settings/password', json={
            'old_password': PASSWORD, 'new_password': NEW_PASSWORD,
        })
        self.assert_redacted(response, status=401)


if __name__ == '__main__':
    unittest.main()
