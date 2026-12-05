"""Legacy HTTP recovery and diagnostics parity using isolated synthetic SQLite."""
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from app.async_contract import SyncConnectionAdapter
from app.security import token_hash
from app.server import MallApplication
from tests.client import Client


class WSGIResilienceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch('app.mysql.MySQLDatabase.connect', side_effect=AssertionError('Real database forbidden')))
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('External network forbidden')))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-wsgi-resilience-'))
        self.application = MallApplication(Path(directory) / 'synthetic.db')
        self.database = self.application.state.database
        self.sequence = 0
        self.client, self.user_id = self.actor()
        self.key = 'synthetic-wsgi-checkout-0001'
        self.payload = dict(recipient='合成用户', phone='13900000001', address='仅用于临时库的合成地址',
                            idempotency_key=self.key, save_address=True)

    def actor(self, role='customer'):
        self.sequence += 1
        token = f'synthetic-wsgi-session-{self.sequence}'
        with self.database.connection() as connection:
            user_id = connection.execute(
                'INSERT INTO users(phone,name,password_hash,role,is_super_admin,store_id) VALUES (?,?,?,?,?,?)',
                (f'139{self.sequence:08d}', '合成用户', 'unused-synthetic-fixture',
                 'customer' if role == 'customer' else 'admin', int(role == 'super'),
                 2 if role == 'store' else None)).lastrowid
            connection.execute('INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,?,?)',
                               (token_hash(token), user_id, int(time.time()) + 3600))
        client = Client(self.application)
        client.cookies['heima_session'] = token
        return client, user_id

    def lookup(self, client=None, key=None):
        return (client or self.client).get('/api/orders/by-idempotency/' + (key or self.key))

    def order(self, **changes):
        self.assertEqual(self.client.post('/api/cart', {'product_id': 1, 'quantity': 2})['status'], 200)
        result = self.client.post('/api/orders', self.payload | changes)
        self.assertEqual(result['status'], 201, result)
        return result['json']

    def test_owner_recovers_same_order_without_exposing_private_recovery_fields(self):
        order = self.order()
        recovered = self.lookup()
        self.assertEqual(recovered['status'], 200, recovered)
        self.assertEqual(recovered['json']['id'], order['id'])
        self.assertNotIn('idempotency_key', recovered['json'])
        self.assertNotIn('request_hash', recovered['json'])
        replay = self.client.post('/api/orders', self.payload)
        self.assertEqual(replay['status'], 201, replay)
        self.assertEqual(replay['json']['id'], order['id'])

    def test_recovery_never_grants_cross_user_or_anonymous_access(self):
        self.order()
        other, _ = self.actor()
        self.assertEqual(self.lookup(other)['status'], 404)
        self.assertEqual(self.lookup(Client(self.application))['status'], 401)

    def test_unknown_key_is_404_and_invalid_keys_are_422(self):
        self.assertEqual(self.lookup()['status'], 404)
        for key in ('short', 'a' * 81, 'invalid!checkout-key-0001'):
            with self.subTest(length=len(key)):
                self.assertEqual(self.lookup(key=key)['status'], 422)

    def test_changed_request_cannot_reuse_recovered_key(self):
        self.order()
        result = self.client.post('/api/orders', self.payload | {'address': '完全不同的合成地址'})
        self.assertEqual(result['status'], 409)

    def test_real_commit_then_connection_error_recovers_all_checkout_side_effects_once(self):
        with self.database.connection() as connection:
            before_stock = connection.execute('SELECT stock FROM products WHERE id=1').fetchone()[0]
            connection.execute('UPDATE coupons SET threshold=0,store_id=NULL WHERE id=1')
            connection.execute('INSERT INTO user_coupons(user_id,coupon_id) VALUES (?,1)', (self.user_id,))
        self.assertEqual(self.client.post('/api/cart', {'product_id': 1, 'quantity': 2})['status'], 200)
        original_commit = SyncConnectionAdapter.commit
        committed = False

        async def commit_then_disconnect(connection):
            nonlocal committed
            await original_commit(connection)
            if not committed:
                committed = True
                raise sqlite3.OperationalError('synthetic connection loss after durable commit')

        payload = self.payload | {'coupon_id': 1}
        with patch.object(SyncConnectionAdapter, 'commit', commit_then_disconnect):
            result = self.client.post('/api/orders', payload)
        self.assertEqual(result['status'], 503, result)
        recovered = self.lookup()
        self.assertEqual(recovered['status'], 200, recovered)
        identifier = recovered['json']['id']
        self.assertEqual(recovered['json']['discount'], 1000)
        for _ in range(2):
            replay = self.client.post('/api/orders', payload)
            self.assertEqual(replay['status'], 201, replay)
            self.assertEqual(replay['json']['id'], identifier)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM orders WHERE user_id=?', (self.user_id,)).fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT stock FROM products WHERE id=1').fetchone()[0], before_stock - 2)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM cart_items WHERE user_id=?', (self.user_id,)).fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT used_order_id FROM user_coupons WHERE user_id=? AND coupon_id=1',
                                               (self.user_id,)).fetchone()[0], identifier)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM addresses WHERE user_id=?', (self.user_id,)).fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM order_items WHERE order_id=?', (identifier,)).fetchone()[0], 1)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM tracking_events WHERE order_id=?', (identifier,)).fetchone()[0], 1)

    def test_diagnostics_are_super_only_and_explicitly_mark_legacy_monitoring_limited(self):
        route = '/api/admin/diagnostics'
        self.assertEqual(Client(self.application).get(route)['status'], 401)
        self.assertEqual(self.client.get(route)['status'], 403)
        manager, _ = self.actor('store')
        self.assertEqual(manager.get(route)['status'], 403)
        super_admin, _ = self.actor('super')
        result = super_admin.get(route)
        self.assertEqual(result['status'], 200, result)
        self.assertEqual((result['json']['runtime'], result['json']['monitoring']), ('wsgi', 'limited'))
        self.assertEqual(result['json']['workers'], {})
        self.assertIn('search_outbox', result['json']['backlog'])
        for secret in ('unused-synthetic-fixture', 'synthetic-wsgi-session', str(self.database.path)):
            self.assertNotIn(secret, result['body'].decode())

    def test_diagnostics_sanitize_backlog_fault_without_returning_business_data(self):
        super_admin, _ = self.actor('super')
        with patch('app.resilience.query_backlog', AsyncMock(side_effect=sqlite3.OperationalError('synthetic-private-details'))):
            result = super_admin.get('/api/admin/diagnostics')
        self.assertEqual(result['status'], 200, result)
        self.assertEqual(result['json']['backlog'], {'status': 'unavailable'})
        self.assertNotIn('synthetic-private-details', result['body'].decode())


if __name__ == '__main__':
    unittest.main()
