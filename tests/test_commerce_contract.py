"""Both HTTP adapters share the same guarded shopping transaction engine."""
from contextlib import ExitStack
from functools import wraps
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from app import logic
from app.commerce import Commerce
from app.database import Database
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
        self.application = MallApplication(self.path)
        self.client = Client(self.application)

    def request(self, method, path, payload=None):
        return self.client.request(method, path, payload)


class ASGICommerceTests(_CommerceContract, unittest.TestCase):
    def open_app(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.client = self.enterContext(TestClient(self.application, headers={'X-Requested-With': 'HeimaMall'}))

    def request(self, method, path, payload=None):
        response = self.client.request(method, path, json=payload)
        return {'status': response.status_code, 'json': response.json()}


if __name__ == '__main__':
    unittest.main()
