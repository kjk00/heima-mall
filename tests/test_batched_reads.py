"""Read assemblers retain their contract with a constant page query budget."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app import admin, logic, shops
from app.async_contract import SyncConnectionAdapter
from app.database import Database
from app.errors import MallError
from app.order_expiration import payment_metadata

ADMIN = {'id': 99, 'role': 'admin', 'is_active': 1, 'is_super_admin': 1, 'store_id': None}
MANAGER = ADMIN | {'is_super_admin': 0, 'store_id': 2}


class CountingConnection:
    def __init__(self, connection):
        self.connection = connection
        self.statements = []

    async def execute(self, sql, parameters=()):
        self.statements.append((sql, tuple(parameters)))
        return await self.connection.execute(sql, parameters)

    def __getattr__(self, name):
        return getattr(self.connection, name)


class _BatchedReadContract:
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {'MONGODB_URL': ''}))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-batch-reads-'))
        self.path = Path(directory) / 'mall.db'
        self.database = Database(self.path)
        self.database.initialize()
        with self.database.connection() as connection:
            for user_id in (1, 2):
                connection.execute('INSERT INTO users(id,name,phone,password_hash) VALUES (?,?,?,?)',
                                   (user_id, f'买家{user_id}', f'1390000000{user_id}', 'unused-fixture-hash'))
            for index in range(60):
                connection.execute('''INSERT INTO products(name,subtitle,category,price,original_price,
                    stock,image,color,description,store_id)
                    VALUES (?,?,?,?,?,?,?,?,?,?)''',
                    (f'分页商品{index}', 'fixture', '批量测试', 1000 + index, 2000,
                     10, 'headphones', '#fff', 'fixture', 2 + index % 2))
            connection.execute('UPDATE products SET name=? WHERE id=1', (r'literal 100%_\ value',))
            for row in connection.execute('SELECT id FROM products ORDER BY id LIMIT 50').fetchall():
                connection.execute('INSERT INTO cart_items(user_id,product_id,quantity) VALUES (1,?,2)',
                                   (row['id'],))
            for index in range(60):
                order_id, user_id, store_id = f'ORDER-{index:03d}', 1 + index % 2, 2 + (index // 2) % 2
                cancelled = index % 5 == 0
                connection.execute('''INSERT INTO orders(id,user_id,status,subtotal,shipping_fee,total,
                    recipient,phone,address,idempotency_key,request_hash,created_at,store_id,store_name)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (order_id, user_id, 'cancelled' if cancelled else 'paid', 2000, 1000, 3000,
                     f'收件人{index}', f'1390000000{user_id}', 'fixture address',
                     f'private-key-{index}', f'private-hash-{index}', '2026-11-01T00:00:00Z',
                     store_id, f'快照店铺{store_id}'))
                for quantity in (2, 1):
                    connection.execute('''INSERT INTO order_items(order_id,product_id,name,image,price,quantity)
                        VALUES (?,1,?,?,1000,?)''', (order_id, f'快照商品{quantity}', 'headphones', quantity))
                for stage in ('awaiting', 'expired' if cancelled else 'dispatched'):
                    connection.execute('INSERT INTO tracking_events(order_id,stage,note) VALUES (?,?,?)',
                                       (order_id, stage, f'事件{stage}'))
                if index % 4 == 0:
                    for version, status in enumerate(('rejected', 'pending')):
                        connection.execute('''INSERT INTO refunds(order_id,user_id,reason,amount,status,
                            idempotency_key,note) VALUES (?,?,?,3000,?,?,?)''',
                            (order_id, user_id, f'退款{version}', status, f'refund-{index}-{version}',
                             f'处理记录{version}'))
        await self.open_connection()
        self.connection = CountingConnection(self.raw_connection)

    def expected_order(self, order_id):
        # Independent pre-batching projection checks snapshots, newest refund,
        # child ordering and internal-field removal rather than using the helper.
        with self.database.connection() as connection:
            order = dict(connection.execute('SELECT * FROM orders WHERE id=?', (order_id,)).fetchone())
            order.pop('idempotency_key')
            order.pop('request_hash', None)
            order.pop('created_seq', None)
            order['items'] = [dict(row) for row in connection.execute(
                'SELECT product_id,name,image,price,quantity FROM order_items WHERE order_id=? ORDER BY id',
                (order_id,))]
            refund = connection.execute('''SELECT id,reason,amount,status,note,created_at,processed_at
                FROM refunds WHERE order_id=? ORDER BY id DESC LIMIT 1''', (order_id,)).fetchone()
            order['refund'] = dict(refund) if refund else None
            order['tracking_events'] = [dict(row) for row in connection.execute(
                'SELECT stage,note,created_at FROM tracking_events WHERE order_id=? ORDER BY id', (order_id,))]
            order.update(payment_metadata(order, order['tracking_events']))
            return order

    def assert_budget(self, expected):
        self.assertEqual(len(self.connection.statements), expected, self.connection.statements)
        self.assertFalse(any('IN ()' in sql for sql, _ in self.connection.statements))
        self.connection.statements.clear()

    async def test_product_pages_use_three_queries_independent_of_page_size(self):
        for page_size in (1, 10, 50):
            with self.subTest(page_size=page_size):
                page = await logic.products(self.connection, page_size=page_size)
                self.assertEqual(len(page['items']), page_size)
                self.assertEqual([item['id'] for item in page['items']],
                                 sorted(item['id'] for item in page['items']))
                self.assertTrue(all('store_name' in item and 'detail_html' not in item
                                    and 'params_json' not in item for item in page['items']))
                self.assert_budget(3)
        page = await logic.products(self.connection, q='100%_\\')
        self.assertEqual([item['id'] for item in page['items']], [1])
        self.assert_budget(3)

    async def test_search_result_order_is_preserved_with_one_store_batch(self):
        search = type('Search', (), {'read': AsyncMock(return_value={'ids': [3, 1, 2], 'total': 3})})()
        result = await logic.products(self.connection, search=search)
        self.assertEqual([item['id'] for item in result['items']], [3, 1, 2])
        self.assert_budget(2)
        search.read.return_value = {'ids': [], 'total': 0}
        self.assertEqual((await logic.products(self.connection, search=search))['items'], [])
        self.assert_budget(0)

    async def test_cart_uses_two_queries_and_preserves_store_totals(self):
        cart = await logic.cart_data(self.connection, 1)
        self.assertEqual(len(cart['items']), 50)
        self.assertEqual(cart['count'], 100)
        self.assertEqual(cart['subtotal'], sum(item['price'] * 2 for item in cart['items']))
        self.assertEqual(cart['total'], sum(group['total'] for group in cart['groups']))
        self.assertEqual(cart['shipping_fee'], sum(group['shipping_fee'] for group in cart['groups']))
        self.assert_budget(2)
        scoped = await logic.cart_data(self.connection, 1, store_id=2)
        self.assertTrue(scoped['items'])
        self.assertTrue(all(item['store_id'] == 2 for item in scoped['items']))
        self.assertEqual(len(scoped['groups']), 1)
        self.assert_budget(2)

    async def test_admin_product_pages_keep_scope_and_three_query_budget(self):
        for user in (ADMIN, MANAGER):
            with self.subTest(super_admin=user['is_super_admin']):
                page = await admin.admin_products(user, self.connection, page_size=50)
                self.assertTrue(page['items'])
                if not user['is_super_admin']:
                    self.assertTrue(all(item['store_id'] == 2 for item in page['items']))
                self.assertEqual([item['id'] for item in page['items']],
                                 sorted((item['id'] for item in page['items']), reverse=True))
                self.assert_budget(3)

    async def test_customer_orders_use_five_queries_and_preserve_full_projection(self):
        for page_size in (1, 10, 50):
            with self.subTest(page_size=page_size):
                with patch.object(logic, 'expire_due_orders', AsyncMock()):
                    page = await logic.orders({'id': 1}, self.connection, page_size=page_size)
                self.assertEqual(page['total'], 30)
                expected_ids = [f'ORDER-{index:03d}' for index in range(58, -1, -2)][:page_size]
                self.assertEqual([item['id'] for item in page['items']], expected_ids)
                self.assertEqual(page['items'], [self.expected_order(order_id) for order_id in expected_ids])
                self.assert_budget(5)

    async def test_admin_orders_use_six_queries_and_preserve_customers_and_scope(self):
        for user in (ADMIN, MANAGER):
            with self.subTest(super_admin=user['is_super_admin']):
                with patch('app.order_expiration.expire_due_orders', AsyncMock()):
                    page = await admin.admin_orders(user, self.connection, page_size=50)
                self.assertEqual(page['total'], 60 if user['is_super_admin'] else 30)
                self.assertEqual(len(page['items']), 50 if user['is_super_admin'] else 30)
                for item in page['items']:
                    expected = self.expected_order(item['id'])
                    user_id = item['user_id']
                    expected['customer'] = {'id': user_id, 'name': f'买家{user_id}',
                                            'phone': f'1390000000{user_id}'}
                    self.assertEqual(item, expected)
                    if not user['is_super_admin']:
                        self.assertEqual(item['store_id'], 2)
                self.assert_budget(6)

    async def test_empty_pages_skip_related_queries_and_details_keep_404_scope(self):
        self.assertEqual((await logic.products(self.connection, page=10000))['items'], [])
        self.assert_budget(2)
        self.assertEqual((await admin.admin_products(ADMIN, self.connection, page=10000))['items'], [])
        self.assert_budget(2)
        self.assertEqual((await logic.cart_data(self.connection, 2))['items'], [])
        self.assert_budget(1)
        with patch.object(logic, 'expire_due_orders', AsyncMock()):
            self.assertEqual((await logic.orders({'id': 1}, self.connection, page=10000))['items'], [])
        self.assert_budget(2)
        with patch('app.order_expiration.expire_due_orders', AsyncMock()):
            self.assertEqual((await admin.admin_orders(ADMIN, self.connection, page=10000))['items'], [])
        self.assert_budget(2)
        self.assertEqual(await shops.product_data_many([], self.connection), [])
        self.assertEqual(await logic.order_data_many(self.connection, []), [])
        self.assert_budget(0)
        for fetch in (lambda: logic.order_data(self.connection, 'ORDER-001', 1),
                      lambda: admin.admin_order('ORDER-002', MANAGER, self.connection),
                      lambda: logic.product(999999, self.connection),
                      lambda: admin.admin_product(999999, ADMIN, self.connection)):
            with self.assertRaises(MallError) as error:
                await fetch()
            self.assertEqual(error.exception.status_code, 404)
            self.assert_budget(1)


class SyncBatchedReadTests(_BatchedReadContract, unittest.IsolatedAsyncioTestCase):
    async def open_connection(self):
        connection = self.enterContext(self.database.connection())
        self.raw_connection = SyncConnectionAdapter(connection, self.path)


class AsyncBatchedReadTests(_BatchedReadContract, unittest.IsolatedAsyncioTestCase):
    async def open_connection(self):
        from app.async_database import AsyncDatabase
        database = AsyncDatabase(self.path)
        self.addAsyncCleanup(database.engine.dispose)
        self.raw_connection = await self.enterAsyncContext(database.connection())


if __name__ == '__main__':
    unittest.main()
