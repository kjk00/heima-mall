"""Opt-in authentication migrations against a disposable local MySQL database.

Run with MYSQL_AUTH_TESTS=1. Every test uses a random schema and fake identity
providers; the configured mall database is never initialized or modified.
"""
import os
import secrets
import time
import unittest
from unittest.mock import AsyncMock, patch

from app.config import load_environment
from app.mysql import MySQLDatabase
from app.security import hash_password, token_hash
from tests.client import Client


@unittest.skipUnless(os.getenv('MYSQL_AUTH_TESTS') == '1',
                     '设置 MYSQL_AUTH_TESTS=1，使用独立临时 MySQL 库验证登录迁移')
class MySQLAuthMigrationTests(unittest.TestCase):
    def setUp(self):
        load_environment()
        self.name = 'heima_auth_test_' + secrets.token_hex(12)
        self.enterContext(patch.dict(os.environ, {
            'DATABASE_BACKEND': 'mysql',
            'MYSQL_DATABASE': self.name,
            'MYSQL_INITIALIZE_SCHEMA': '1',
            'AUTH_JWT_SECRET': 'mysql-auth-test-only-' + 'a' * 48,
            'SMS_GATEWAY_URL': 'https://sms.example.invalid/send',
            'SMS_GATEWAY_TOKEN': 'stub-provider-only',
            'WECHAT_APP_ID': '',
            'WECHAT_APP_SECRET': '',
            'WECHAT_REDIRECT_URI': '',
            'COOKIE_SECURE': '0',
            'REDIS_URL': '',
            'ELASTICSEARCH_URL': '',
            'RABBITMQ_URL': '',
            'MONGODB_URL': '',
            'OSS_ENDPOINT': '',
        }))
        self.database = MySQLDatabase()
        self.assertEqual(self.database.name, self.name)
        self.addCleanup(self.drop_test_database)
        self.database.initialize(seed=False, create_schema=True)
        self.legacy_password_hash = hash_password('migration-test-only')
        # Recreate the pre-MVP authentication shape in this disposable schema.
        with self.database.connection() as connection:
            connection.execute('DROP TABLE credentials')
            for column in ('kind', 'refresh_hash', 'client'):
                connection.execute(f'ALTER TABLE sessions DROP COLUMN {column}')
            result = connection.execute(
                'INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                ('13900000081', '迁移测试用户', self.legacy_password_hash))
            self.user_id = result.lastrowid
            connection.execute(
                'INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,?,?)',
                (token_hash('mysql-legacy-test-token'), self.user_id, int(time.time()) + 3600))

    def drop_test_database(self):
        # DDL is confined to the exact random schema allocated by this fixture.
        if self.database.name != self.name or not self.name.startswith('heima_auth_test_'):
            raise AssertionError('Refusing to clean an unrecognized database')
        with self.database.connection(include_database=False) as connection:
            connection.execute(f'DROP DATABASE IF EXISTS `{self.name}`')

    def assert_legacy_identity_preserved(self):
        with self.database.connection() as connection:
            user = connection.execute('SELECT * FROM users WHERE id=?', (self.user_id,)).fetchone()
            self.assertEqual(user['phone'], '13900000081')
            self.assertEqual(user['name'], '迁移测试用户')
            self.assertEqual(user['password_hash'], self.legacy_password_hash)
            self.assertIsNone(connection.execute(
                'SELECT * FROM credentials WHERE provider=? AND identifier=?',
                ('phone', '13900000081')).fetchone())
            session = connection.execute('SELECT * FROM sessions WHERE token_hash=?',
                (token_hash('mysql-legacy-test-token'),)).fetchone()
            self.assertIsNotNone(session)
            self.assertEqual(session['user_id'], self.user_id)
            self.assertEqual(session['kind'], 'legacy')
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM sessions WHERE kind='jwt' AND user_id=?",
                (self.user_id,)).fetchone()[0], 0)

    def assert_identity_rows(self, verified_user_id):
        self.assertNotEqual(verified_user_id, self.user_id)
        self.assert_legacy_identity_preserved()
        with self.database.connection() as connection:
            credential = connection.execute(
                'SELECT * FROM credentials WHERE provider=? AND identifier=?',
                ('phone', '13900000082')).fetchone()
            self.assertEqual(credential['user_id'], verified_user_id)
            self.assertGreater(credential['verified_at'], 0)
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM sessions WHERE kind='jwt' AND user_id=?",
                (verified_user_id,)).fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM users').fetchone()[0], 2)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM credentials').fetchone()[0], 1)

    def test_wsgi_upgrade_preserves_legacy_and_verified_identity(self):
        from app.server import MallApplication
        application = MallApplication()
        application.state.auth_mvp.deliver_sms = AsyncMock()
        self.addCleanup(application.state.photo_search.close)
        client = Client(application)
        client.cookies['heima_session'] = 'mysql-legacy-test-token'
        self.assertEqual(client.get('/api/auth/me')['status'], 200)
        self.assertEqual(client.post('/api/auth/sms/send', {'phone': '13900000081'})['status'], 200)
        code = application.state.auth_mvp.deliver_sms.call_args.args[1]
        denied = client.post('/api/auth/sms/login', {'phone': '13900000081', 'code': code})
        self.assertEqual(denied['status'], 409, denied['json'])
        self.assertNotIn('heima_access', client.cookies)
        self.assertNotIn('heima_refresh', client.cookies)
        self.assert_legacy_identity_preserved()
        self.assertEqual(client.get('/api/auth/me')['json']['id'], self.user_id)
        self.assertEqual(client.post('/api/auth/sms/send', {'phone': '13900000082'})['status'], 200)
        code = application.state.auth_mvp.deliver_sms.call_args.args[1]
        logged = client.post('/api/auth/sms/login', {'phone': '13900000082', 'code': code})
        self.assertEqual(logged['status'], 200, logged['json'])
        self.assert_identity_rows(logged['json']['id'])
        self.assertEqual(client.post('/api/auth/refresh')['status'], 200)
        self.assertEqual(client.post('/api/auth/logout')['status'], 200)
        self.assertEqual(client.get('/api/auth/me')['status'], 401)
        self.assert_legacy_identity_preserved()

    def test_async_upgrade_and_refresh_replay_revoke_session(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        application = create_app()
        application.state.auth_mvp.deliver_sms = AsyncMock()
        headers = {'X-Requested-With': 'HeimaMall'}
        with TestClient(application) as client:
            legacy = client.get('/api/auth/me', headers={'Cookie': 'heima_session=mysql-legacy-test-token'})
            self.assertEqual(legacy.status_code, 200, legacy.text)
            sent = client.post('/api/auth/sms/send', json={'phone': '13900000081'}, headers=headers)
            self.assertEqual(sent.status_code, 200, sent.text)
            code = application.state.auth_mvp.deliver_sms.call_args.args[1]
            denied = client.post('/api/auth/sms/login',
                                 json={'phone': '13900000081', 'code': code}, headers=headers)
            self.assertEqual(denied.status_code, 409, denied.text)
            self.assertNotIn('heima_access', client.cookies)
            self.assertNotIn('heima_refresh', client.cookies)
            self.assert_legacy_identity_preserved()
            legacy_again = client.get('/api/auth/me', headers={'Cookie': 'heima_session=mysql-legacy-test-token'})
            self.assertEqual(legacy_again.status_code, 200, legacy_again.text)
            self.assertEqual(legacy_again.json()['id'], self.user_id)
            sent = client.post('/api/auth/sms/send', json={'phone': '13900000082'}, headers=headers)
            self.assertEqual(sent.status_code, 200, sent.text)
            code = application.state.auth_mvp.deliver_sms.call_args.args[1]
            logged = client.post('/api/auth/sms/login',
                                 json={'phone': '13900000082', 'code': code}, headers=headers)
            self.assertEqual(logged.status_code, 200, logged.text)
            self.assert_identity_rows(logged.json()['id'])
            access = client.cookies['heima_access']
            old_refresh = client.cookies['heima_refresh']
            self.assertEqual(client.post('/api/auth/refresh', headers=headers).status_code, 200)
            self.assertNotEqual(client.cookies['heima_refresh'], old_refresh)
            replay = client.post('/api/auth/refresh', headers={**headers, 'Cookie': 'heima_refresh=' + old_refresh})
            self.assertEqual(replay.status_code, 401, replay.text)
            self.assertTrue(any('Max-Age=0' in cookie for cookie in replay.headers.get_list('set-cookie')))
            self.assertEqual(client.get('/api/auth/me', headers={'Authorization': 'Bearer ' + access}).status_code, 401)
            self.assert_legacy_identity_preserved()
