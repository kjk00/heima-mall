"""Corrupt stored password hashes fail closed, including through HTTP adapters."""
import asyncio
import hashlib
from pathlib import Path
import tempfile
import unittest

from app.database import Database
from app.security import hash_password, verify_password, verify_password_async
from app.server import MallApplication
from tests.client import Client

BAD_HASHES = ('', 'broken', 'pbkdf2_sha256$600000$salt',
              'pbkdf2_sha256$not-an-int$salt$' + '0' * 64,
              'pbkdf2_sha256$0$salt$' + '0' * 64,
              'pbkdf2_sha256$999999999999999999999999$salt$' + '0' * 64,
              'pbkdf2_sha256$1$salt$' + '非' * 64,
              'unknown$1$salt$' + '0' * 64)


class PasswordHashTests(unittest.TestCase):
    def test_valid_password_and_wrong_password_keep_existing_behavior(self):
        encoded = hash_password('valid-password-only')
        self.assertTrue(verify_password('valid-password-only', encoded))
        self.assertFalse(verify_password('wrong-password', encoded))

    def test_corrupt_hashes_and_types_never_raise(self):
        for encoded in (*BAD_HASHES, None, 123, b'broken'):
            with self.subTest(encoded=encoded):
                self.assertFalse(verify_password('test-password', encoded))
                self.assertFalse(asyncio.run(verify_password_async('test-password', encoded)))

    def test_historical_positive_round_count_remains_supported(self):
        digest = hashlib.pbkdf2_hmac('sha256', b'test-password', b'fixture-salt', 1000).hex()
        self.assertTrue(verify_password('test-password', 'pbkdf2_sha256$1000$fixture-salt$' + digest))

    def test_both_http_adapters_return_401_for_malformed_stored_hashes(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        with tempfile.TemporaryDirectory(prefix='heima-password-') as directory:
            for backend in ('wsgi', 'asgi'):
                path = Path(directory) / f'{backend}.db'
                if backend == 'wsgi':
                    application = MallApplication(path)
                    client = Client(application)
                    request = lambda method, path, payload=None: client.request(method, path, payload)
                else:
                    client = self.enterContext(TestClient(create_app(path), headers={'X-Requested-With': 'HeimaMall'}))
                    def request(method, path, payload=None):
                        response = client.request(method, path, json=payload)
                        return {'status': response.status_code, 'json': response.json()}
                database = Database(path)
                with database.connection() as connection:
                    connection.execute("INSERT INTO users(phone,name,password_hash,role,is_super_admin) VALUES (?,?,?,'admin',1)",
                                       ('13900000001', '坏hash测试', 'broken'))
                for encoded in BAD_HASHES:
                    with database.connection() as connection:
                        connection.execute('UPDATE users SET password_hash=?', (encoded,))
                    for endpoint in ('/api/auth/login', '/api/admin/auth/login'):
                        with self.subTest(backend=backend, encoded=encoded, endpoint=endpoint):
                            captcha = request('GET', '/api/auth/captcha')['json']
                            with database.connection() as connection:
                                code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                                          (captcha['captcha_id'],)).fetchone()[0]
                            response = request('POST', endpoint, {'phone': '13900000001', 'password': 'test-password',
                                'captcha_id': captcha['captcha_id'], 'captcha_code': code})
                            self.assertEqual(response['status'], 401, response)
                            with database.connection() as connection:
                                self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
