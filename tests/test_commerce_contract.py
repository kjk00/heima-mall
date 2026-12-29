"""Both HTTP adapters share the same guarded shopping transaction engine."""
from contextlib import ExitStack
from datetime import timedelta
from functools import wraps
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from app import logic
from app.commerce import Commerce
from app.database import Database
from app.order_expiration import EXPIRED_MESSAGE, payment_deadline
from app.security import token_hash
from app.server import MallApplication
from tests.client import Client


class _CommerceContract:
    def setUp(self):
        self.enterContext(patch.dict('os.environ', {'COOKIE_SECURE': '0'}))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-commerce-'))
        self.path = Path(directory) / 'mall.db'
        self.open_app()
        self.database = Database(self.path)
        with self.database.connection() as connection:
            result = connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)',
                                        ('13900000001', '统一交易测试', 'fixture-only'))
            self.user_id = result.lastrowid
            connection.execute('INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,?,?)',
                               (token_hash('commerce-fixture-token'), self.user_id, int(time.time()) + 3600))
        self.client.cookies['heima_session'] = 'commerce-fixture-token'
        self.payload = {'recipient': '测试', 'phone': '13900000001', 'address': '独立临时数据库',
                        'idempotency_key': 'commerce-contract-0001', 'save_address': True}

    def snapshot(self):
        with self.database.connection() as connection:
            return {table: [tuple(row) for row in connection.execute(f'SELECT * FROM {table} ORDER BY 1')]
                    for table in ('products', 'orders', 'order_items', 'cart_items', 'user_coupons',
                                  'addresses', 'tracking_events')}

    def add_product(self):
        result = self.request('POST', '/api/cart', {'product_id': 1})
        self.assertEqual(result['status'], 200, result)

    def reserved_order(self):
        self.add_product()
        with self.database.connection() as connection:
            connection.execute('INSERT INTO user_coupons(user_id,coupon_id) VALUES (?,1)', (self.user_id,))
            self.initial = connection.execute('SELECT stock,sales,version FROM products WHERE id=1').fetchone()
        self.payload['coupon_id'] = 1
        response = self.request('POST', '/api/orders', self.payload)
        self.assertEqual(response['status'], 201, response)
        return response['json']

    def assert_expired_once(self, order):
        with self.database.connection() as connection:
            status = connection.execute('SELECT status FROM orders WHERE id=?', (order['id'],)).fetchone()[0]
            product = connection.execute('SELECT stock,sales,version FROM products WHERE id=1').fetchone()
            coupon = connection.execute('SELECT used_order_id FROM user_coupons WHERE user_id=? AND coupon_id=1',
                                        (self.user_id,)).fetchone()
            events = connection.execute("SELECT COUNT(*) FROM tracking_events WHERE order_id=? AND stage='expired'",
                                        (order['id'],)).fetchone()[0]
        self.assertEqual(status, 'cancelled')
        self.assertEqual(tuple(product), (self.initial['stock'], self.initial['sales'], self.initial['version'] + 2))
        self.assertIsNone(coupon['used_order_id'])
        self.assertEqual(events, 1)

    def cross_deadline(self, order, operation):
        deadline = payment_deadline(order['created_at'])
        original = self.connection_type.lock_products
        locked = []

        async def wait_for_products(connection, product_ids):
            ids = list(product_ids)
            locked.append(ids)
            products = await original(connection, ids)
            clock.return_value = deadline
            return products

        with patch('app.order_expiration.utc_now', return_value=deadline - timedelta(seconds=1)) as clock, \
                patch.object(self.connection_type, 'lock_products', wait_for_products):
            response = self.request('POST', f"/api/orders/{order['id']}/{operation}")
        self.assertEqual(locked, [[1]])
        return response

    def test_cancel_crossing_deadline_while_waiting_for_stock_counts_as_expiration(self):
        order = self.reserved_order()
        result = self.cross_deadline(order, 'cancel')
        self.assertEqual(result['status'], 200, result)
        self.assertTrue(result['json']['is_expired'])
        self.assert_expired_once(order)

    def test_zero_expiration_update_blocks_payment_and_allows_cleanup_on_retry(self):
        order = self.reserved_order()
        pay = f"/api/orders/{order['id']}/pay"
        with self.database.connection() as connection:
            connection.execute("CREATE TRIGGER ignore_expiry BEFORE UPDATE OF status ON orders "
                               "WHEN NEW.status='cancelled' BEGIN SELECT RAISE(IGNORE); END")
        before = self.snapshot()
        with patch('app.order_expiration.utc_now', return_value=payment_deadline(order['created_at'])):
            blocked = self.request('POST', pay)
            self.assertEqual(blocked['status'], 409, blocked)
            self.assertNotEqual(blocked['json']['detail'], EXPIRED_MESSAGE)
            self.assertEqual(self.snapshot(), before)
            with self.database.connection() as connection:
                connection.execute('DROP TRIGGER ignore_expiry')
            retry = self.request('POST', pay)
            self.assertEqual(retry['status'], 409, retry)
            self.assertEqual(retry['json']['detail'], EXPIRED_MESSAGE)
        self.assert_expired_once(order)

    def test_expired_checkout_replay_checks_fingerprint_before_releasing_reservation_once(self):
        order = self.reserved_order()
        self.add_product()
        before = self.snapshot()
        with patch('app.order_expiration.utc_now', return_value=payment_deadline(order['created_at'])):
            conflict = self.request('POST', '/api/orders', dict(self.payload, address='另一份收货地址'))
            self.assertEqual(conflict['status'], 409, conflict)
            self.assertEqual(self.snapshot(), before)
            for _ in range(2):
                replay = self.request('POST', '/api/orders', self.payload)
                self.assertEqual(replay['status'], 201, replay)
                self.assertEqual(replay['json']['id'], order['id'])
                self.assertEqual(replay['json']['status'], 'cancelled')
                self.assertTrue(replay['json']['is_expired'])
        self.assert_expired_once(order)
        after = self.snapshot()
        self.assertEqual(len(after['orders']), 1)
        self.assertEqual(after['cart_items'], before['cart_items'])

    def test_paused_store_rejects_early_payment_but_releases_expired_reservations(self):
        order = self.reserved_order()
        with self.database.connection() as connection:
            connection.execute('UPDATE stores SET is_active=0 WHERE id=?', (order['store_id'],))
        before = self.snapshot()
        early = self.request('POST', f"/api/orders/{order['id']}/pay")
        self.assertEqual(early['status'], 409, early)
        self.assertIn('暂停营业', early['json']['detail'])
        self.assertEqual(self.snapshot(), before)
        late = self.cross_deadline(order, 'pay')
        self.assertEqual(late['status'], 409, late)
        self.assertEqual(late['json']['detail'], EXPIRED_MESSAGE)
        self.assert_expired_once(order)

    def test_all_seven_mutations_dispatch_to_shared_commerce(self):
        self.assertTrue(all(not hasattr(logic, name) for name in Commerce.OPERATIONS))
        called = []
        with ExitStack() as stack:
            for operation in Commerce.OPERATIONS:
                original = getattr(Commerce, operation)
                @wraps(original)
                async def observed(instance, *args, _name=operation, _original=original, **kwargs):
                    called.append(_name)
                    return await _original(instance, *args, **kwargs)
                stack.enter_context(patch.object(Commerce, operation, observed))
            self.add_product()
            self.assertEqual(self.request('PATCH', '/api/cart/1', {'quantity': 2})['status'], 200)
            self.assertEqual(self.request('DELETE', '/api/cart/1')['status'], 200)
            self.add_product()
            created = self.request('POST', '/api/orders', self.payload)
            self.assertEqual(created['status'], 201, created)
            order_id = created['json']['id']
            self.assertEqual(self.request('POST', f'/api/orders/{order_id}/pay')['status'], 200)
            with self.database.connection() as connection:
                connection.execute("UPDATE orders SET fulfillment_status='shipped' WHERE id=?", (order_id,))
            self.assertEqual(self.request('POST', f'/api/orders/{order_id}/receive')['status'], 200)
            self.add_product()
            second = self.request('POST', '/api/orders', dict(self.payload, idempotency_key='commerce-contract-0002'))
            self.assertEqual(second['status'], 201, second)
            self.assertEqual(self.request('POST', f"/api/orders/{second['json']['id']}/cancel")['status'], 200)
        self.assertEqual(set(called), Commerce.OPERATIONS)

    def test_zero_inventory_update_rolls_back_order_coupon_cart_and_address(self):
        self.add_product()
        with self.database.connection() as connection:
            connection.execute('INSERT INTO user_coupons(user_id,coupon_id) VALUES (?,1)', (self.user_id,))
            connection.execute("CREATE TRIGGER ignore_stock BEFORE UPDATE OF stock ON products "
                               "WHEN NEW.stock<OLD.stock BEGIN SELECT RAISE(IGNORE); END")
        before = self.snapshot()
        response = self.request('POST', '/api/orders', dict(self.payload, coupon_id=1))
        self.assertEqual(response['status'], 409, response)
        self.assertEqual(self.snapshot(), before)

    def test_zero_coupon_update_rolls_back_instead_of_silently_using_discount(self):
        self.add_product()
        with self.database.connection() as connection:
            connection.execute('INSERT INTO user_coupons(user_id,coupon_id) VALUES (?,1)', (self.user_id,))
            connection.execute("CREATE TRIGGER ignore_coupon BEFORE UPDATE OF used_order_id ON user_coupons "
                               "WHEN NEW.used_order_id IS NOT NULL BEGIN SELECT RAISE(IGNORE); END")
        before = self.snapshot()
        response = self.request('POST', '/api/orders', dict(self.payload, coupon_id=1))
        self.assertEqual(response['status'], 409, response)
        self.assertEqual(self.snapshot(), before)

    def test_disabled_buyer_is_checked_inside_shared_transaction(self):
        self.add_product()
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_active=0 WHERE id=?', (self.user_id,))
        before = self.snapshot()
        # Simulate an account disabled after authentication read its snapshot.
        with patch('app.logic.current_user', AsyncMock(return_value={'id': self.user_id})):
            response = self.request('POST', '/api/orders', self.payload)
        self.assertEqual(response['status'], 403, response)
        self.assertEqual(response['json']['detail'], '账号已停用，无法继续操作')
        self.assertEqual(self.snapshot(), before)

    def test_administrator_can_cancel_disabled_customers_pending_order(self):
        self.add_product()
        created = self.request('POST', '/api/orders', self.payload)
        self.assertEqual(created['status'], 201, created)
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_active=0 WHERE id=?', (self.user_id,))
            result = connection.execute(
                "INSERT INTO users(phone,name,password_hash,role,is_super_admin) VALUES (?,?,?,'admin',1)",
                ('13900000002', '管理员fixture', 'fixture-only'))
            connection.execute('INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,?,?)',
                (token_hash('commerce-admin-token'), result.lastrowid, int(time.time()) + 3600))
        self.client.cookies['heima_session'] = 'commerce-admin-token'
        response = self.request('POST', f"/api/admin/orders/{created['json']['id']}/cancel")
        self.assertEqual(response['status'], 200, response)
        self.assertEqual(response['json']['status'], 'cancelled')
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT stock FROM products WHERE id=1').fetchone()[0], 80)

    def test_admin_request_authenticates_once(self):
        from app import admin
        with self.database.connection() as connection:
            connection.execute("UPDATE users SET role='admin',is_super_admin=1 WHERE id=?", (self.user_id,))
        with patch('app.admin.current_admin', wraps=admin.current_admin) as authenticate:
            response = self.request('GET', '/api/admin/products')
        self.assertEqual(response['status'], 200, response)
        self.assertEqual(authenticate.await_count, 1)


class WSGICommerceTests(_CommerceContract, unittest.TestCase):
    def open_app(self):
        from app.async_contract import SyncConnectionAdapter
        self.connection_type = SyncConnectionAdapter
        self.application = MallApplication(self.path)
        self.client = Client(self.application)

    def request(self, method, path, payload=None):
        return self.client.request(method, path, payload)


class ASGICommerceTests(_CommerceContract, unittest.TestCase):
    def open_app(self):
        from fastapi.testclient import TestClient
        from app.async_database import AsyncConnection
        from app.main import create_app
        self.connection_type = AsyncConnection
        self.application = create_app(self.path)
        self.client = self.enterContext(TestClient(self.application, headers={'X-Requested-With': 'HeimaMall'}))

    def request(self, method, path, payload=None):
        response = self.client.request(method, path, json=payload)
        return {'status': response.status_code, 'json': response.json()}


if __name__ == '__main__':
    unittest.main()
