"""Batching must preserve snapshots, store isolation, replay and full rollback."""
import json
import asyncio
from datetime import timedelta
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app import admin, features, logic, mongodb, order_expiration
from app.async_contract import SyncConnectionAdapter, transaction
from app.commerce import Commerce
from app.database import Database
from app.errors import MallError
from app.schemas import AdminProductUpdateInput, CheckoutInput, ProductStatusInput, RefundDecisionInput, RefundInput


class RecordingConnection:
    def __init__(self, connection):
        self.connection = connection
        self.statements, self.batches, self.locked = [], [], []

    async def execute(self, sql, parameters=()):
        self.statements.append((sql, tuple(parameters)))
        return await self.connection.execute(sql, parameters)

    async def executemany(self, sql, parameters):
        parameters = list(parameters)
        self.batches.append((sql, parameters))
        return await self.connection.executemany(sql, parameters)

    async def lock_products(self, identifiers):
        identifiers = list(identifiers)
        self.locked.append(identifiers)
        return await self.connection.lock_products(identifiers)

    def __getattr__(self, name):
        return getattr(self.connection, name)


class _CommerceOptimizationContract:
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-commerce-batch-'))
        self.path = Path(directory) / 'mall.db'
        self.database = Database(self.path)
        self.database.initialize()
        self.identifiers = list(range(1000, 1205))
        with self.database.connection() as connection:
            connection.execute("INSERT INTO users(id,name,phone,password_hash,role,is_super_admin) VALUES (1,'fixture','13900000001','unused','admin',1)")
            connection.execute("INSERT INTO users(id,name,phone,password_hash) VALUES (2,'other','13900000002','unused')")
            connection.executemany('INSERT INTO products(id,name,subtitle,category,price,original_price,stock,image,color,description,store_id) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,2)',
                [(identifier, f'快照商品{identifier}', '', '测试', 1000, 2000, 10, 'mug', '#ffffff', 'fixture')
                 for identifier in self.identifiers])
            connection.execute('UPDATE products SET store_id=3 WHERE id=12')
            connection.executemany('INSERT INTO cart_items(user_id,product_id,quantity) VALUES (?,?,?)',
                                   [(1, identifier, 2) for identifier in self.identifiers] + [(1, 12, 1), (2, 1000, 1)])
            connection.execute('INSERT INTO user_coupons(user_id,coupon_id) VALUES (1,1)')
        await self.open_connection()
        self.connection = RecordingConnection(self.raw_connection)
        self.payload = CheckoutInput('测试', '13900000001', '隔离测试数据库地址', 'batch-checkout-unique-001',
                                     store_id=2, coupon_id=1, save_address=True)
        self.user = {'id': 1, 'role': 'admin', 'is_active': 1, 'is_super_admin': 1}

    def snapshot(self):
        with self.database.connection() as connection:
            return {table: [tuple(row) for row in connection.execute(f'SELECT * FROM {table} ORDER BY 1')]
                    for table in ('products', 'cart_items', 'orders', 'order_items', 'user_coupons',
                                  'addresses', 'tracking_events', 'audit_logs')}

    async def test_large_checkout_batches_preserve_other_carts_and_idempotent_replay(self):
        cart = await logic.cart_data(self.connection, self.user['id'], store_id=2)
        self.payload.cart_revision = cart['groups'][0]['cart_revision']
        with self.database.connection() as connection:
            connection.execute('UPDATE cart_items SET quantity=3 WHERE user_id=1 AND product_id=12')
        order = await Commerce().checkout(self.payload, self.user, self.connection)
        self.assertEqual(self.connection.locked, [self.identifiers])
        self.assertEqual([len(values) for _, values in self.connection.batches], [200, 5])
        deletes = [(sql, args) for sql, args in self.connection.statements if sql.startswith('DELETE FROM cart_items')]
        self.assertEqual([len(args) - 1 for _, args in deletes], [200, 5])
        self.assertEqual([item['product_id'] for item in order['items']], self.identifiers)
        self.assertEqual(order['subtotal'], 410000)
        self.assertEqual(order['total'], order['subtotal'] + order['shipping_fee'] - 1000)
        with self.database.connection() as connection:
            self.assertEqual([tuple(row) for row in connection.execute(
                'SELECT user_id,product_id,quantity FROM cart_items ORDER BY user_id')], [(1, 12, 3), (2, 1000, 1)])
            connection.execute("UPDATE products SET name='后续编辑',price=2000 WHERE id=1000")
        before = self.snapshot()
        replay = await Commerce().checkout(self.payload, self.user, self.connection)
        self.assertEqual(replay['id'], order['id'])
        self.assertEqual(replay['items'][0]['name'], '快照商品1000')
        self.assertEqual(replay['items'][0]['price'], 1000)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.connection.batches), 2)

    async def test_cart_revision_rejects_swapped_quantities_at_equal_total_and_empty_store(self):
        with self.database.connection() as connection:
            connection.execute('UPDATE cart_items SET quantity=1 WHERE user_id=1 AND product_id=1204')
        cart = await logic.cart_data(self.connection, 1, store_id=2)
        self.payload.cart_revision = cart['groups'][0]['cart_revision']
        with self.database.connection() as connection:
            connection.execute('UPDATE cart_items SET quantity=3-quantity WHERE user_id=1 AND product_id IN (1000,1204)')
        self.assertEqual((await logic.cart_data(self.connection, 1, store_id=2))['total'], cart['total'])
        for empty in (False, True):
            with self.subTest(empty=empty):
                if empty:
                    with self.database.connection() as connection:
                        connection.execute('DELETE FROM cart_items WHERE user_id=1 AND product_id>=1000')
                before = self.snapshot()
                with self.assertRaises(MallError) as rejected:
                    await Commerce().checkout(self.payload, self.user, self.connection)
                self.assertEqual(rejected.exception.status_code, 409)
                self.assertEqual(self.snapshot(), before)

    async def test_second_batch_failure_rolls_back_first_batch_stock_coupon_and_cart(self):
        with self.database.connection() as connection:
            connection.execute("CREATE TRIGGER fail_last_line BEFORE INSERT ON order_items "
                               "WHEN NEW.product_id=1204 BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
        before = self.snapshot()
        with self.assertRaises(sqlite3.IntegrityError):
            await Commerce().checkout(self.payload, self.user, self.connection)
        self.assertEqual([len(values) for _, values in self.connection.batches], [200, 5])
        self.assertEqual(self.snapshot(), before)

    async def test_store_change_while_waiting_for_locks_rejects_and_rolls_back(self):
        original = self.connection.lock_products
        async def moved(identifiers):
            await original(identifiers)
            await self.connection.execute('UPDATE products SET store_id=3 WHERE id=1000')
        before = self.snapshot()
        with patch.object(self.connection, 'lock_products', moved), self.assertRaises(MallError) as rejected:
            await Commerce().checkout(self.payload, self.user, self.connection)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.snapshot(), before)

    async def test_audit_uses_sql_params_and_never_reads_mongodb_inside_write_transaction(self):
        old_params = [{'name': '材质', 'value': '陶瓷'}]
        with self.database.connection() as connection:
            connection.execute('UPDATE products SET params_json=? WHERE id=1000', (json.dumps(old_params),))
        payload = AdminProductUpdateInput(name='新名称', subtitle='', category='测试', price=1500,
            original_price=2000, stock=10, image='mug', badge='', color='#ffffff', description='新详情',
            params=[{'name': '材质', 'value': '玻璃'}], detail_html='<p>新详情</p>', store_id=2, version=1)
        request = SimpleNamespace(state=SimpleNamespace(trace_id='trace-audit-batch-001'))
        async def read_params(*args):
            self.assertFalse(self.in_transaction())
            return [{'name': '故意返回旧镜像', 'value': '不应出现在审计'}]
        async def mirror(*args):
            self.assertFalse(self.in_transaction())
        with patch.object(mongodb, 'read_params', side_effect=read_params) as reads, \
                patch.object(admin, 'mirror_params', side_effect=mirror):
            await admin.admin_update_product(1000, payload, self.user, request, self.connection)
            self.assertEqual(reads.await_count, 1)
            await admin.admin_product_status(1000, ProductStatusInput(False, 2), self.user, self.connection, request)
            self.assertEqual(reads.await_count, 2)
        rows = (await admin.admin_audit_logs(self.user, self.connection))['items']
        self.assertEqual(len(rows), 2)
        before, after = json.loads(rows[1]['before_json']), json.loads(rows[1]['after_json'])
        self.assertEqual(before['params'], old_params)
        self.assertEqual(after['params'], payload.params)
        self.assertEqual((before['version'], after['version']), (1, 2))
        self.assertNotIn('store_phone', after)
        self.assertEqual(rows[1]['trace_id'], request.state.trace_id)
        saved = self.snapshot()
        with self.assertRaises(MallError) as conflict:
            await admin.admin_update_product(1000, payload, self.user, request, self.connection)
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual(self.snapshot(), saved)

    async def test_audit_failure_rolls_back_product_write(self):
        before = self.snapshot()
        with patch.object(admin, 'audit_event', AsyncMock(side_effect=sqlite3.OperationalError('fixture'))):
            with self.assertRaises(sqlite3.OperationalError):
                await admin.admin_product_status(1000, ProductStatusInput(False, 1), self.user, self.connection,
                                                 SimpleNamespace(state=SimpleNamespace(trace_id='trace-001')))
        self.assertEqual(self.snapshot(), before)

    async def test_audit_search_treats_percent_underscore_and_backslash_literally(self):
        for entity in ('literal%_\\', 'literal-any-other'):
            await admin.audit_event(self.connection, self.user, None, 'product_update', 'product', entity, {}, {})
        for query in ('%', '_', '\\'):
            result = await admin.admin_audit_logs(self.user, self.connection, q=query)
            self.assertEqual(result['total'], 1, query)
            self.assertEqual(result['items'][0]['entity_id'], 'literal%_\\')


class SyncCommerceOptimizationTests(_CommerceOptimizationContract, unittest.IsolatedAsyncioTestCase):
    async def open_connection(self):
        raw = self.enterContext(self.database.connection())
        self.raw_connection = SyncConnectionAdapter(raw, self.path)

    def in_transaction(self):
        return self.raw_connection.connection.in_transaction


class AsyncCommerceOptimizationTests(_CommerceOptimizationContract, unittest.IsolatedAsyncioTestCase):
    async def open_connection(self):
        from app.async_database import AsyncDatabase
        database = AsyncDatabase(self.path)
        self.addAsyncCleanup(database.close)
        self.raw_connection = await self.enterAsyncContext(database.connection())

    def in_transaction(self):
        return self.raw_connection.explicit

    async def test_product_locks_are_bounded_sorted_and_refresh_existing_orm_objects(self):
        async with transaction(self.raw_connection, serialized=False):
            initial = await self.raw_connection.lock_products([1000])
            await self.raw_connection.execute('UPDATE products SET stock=7 WHERE id=1000')
            session = self.raw_connection.session
            with patch.object(session, 'execute', wraps=session.execute) as execute:
                products = await self.raw_connection.lock_products(iter([999999, *reversed(self.identifiers), 1000]))
                self.assertEqual(execute.await_count, 2)
                self.assertEqual(await self.raw_connection.lock_products([]), {})
                self.assertEqual(execute.await_count, 2)
            self.assertEqual(list(products), [*self.identifiers, 999999])
            self.assertIsNone(products[999999])
            self.assertIs(products[1000], initial[1000])
            self.assertEqual(products[1000].stock, 7)


class SyncMySQLLockQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_lock_query_batches_are_sorted_deduplicated_and_keep_missing_keys(self):
        statements = []
        class Connection:
            def begin_transaction(self):
                pass
            def execute(self, sql, parameters):
                statements.append((sql, parameters))
                return SimpleNamespace(fetchall=lambda: [{'id': identifier} for identifier in parameters if identifier != 999])
        connection = SyncConnectionAdapter(Connection())
        identifiers = [*range(1, 206), 999]
        rows = await connection.lock_products(iter([*reversed(identifiers), 1]))
        self.assertEqual([len(args) for _, args in statements], [200, 6])
        self.assertEqual([identifier for _, args in statements for identifier in args], identifiers)
        self.assertTrue(all(sql.endswith('ORDER BY id FOR UPDATE') for sql, _ in statements))
        self.assertEqual(list(rows), identifiers)
        self.assertIsNone(rows[999])
        self.assertEqual(await connection.lock_products([]), {})
        self.assertEqual(len(statements), 2)


@unittest.skipUnless(os.getenv('MYSQL_COMMERCE_TESTS') == '1', 'Set MYSQL_COMMERCE_TESTS=1 for isolated real MySQL contention')
class MySQLCommerceContentionTests(unittest.IsolatedAsyncioTestCase):
    async def open_databases(self, *, seed):
        from app.config import load_environment
        from app.mysql import MySQLDatabase
        from app.async_database import AsyncDatabase
        load_environment()
        name = 'heima_commerce_batch_' + secrets.token_hex(8)
        self.enterContext(patch.dict(os.environ, {'DATABASE_BACKEND': 'mysql', 'MYSQL_DATABASE': name,
                                                'MYSQL_INITIALIZE_SCHEMA': '1'}))
        database = MySQLDatabase()
        def cleanup():
            if database.name != name or not name.startswith('heima_commerce_batch_'):
                raise AssertionError('Refusing to drop a non-fixture database')
            with database.connection(include_database=False) as connection:
                connection.execute(f'DROP DATABASE IF EXISTS `{name}`')
        self.addCleanup(cleanup)
        await asyncio.to_thread(database.initialize, seed=seed, create_schema=True)
        asynchronous = AsyncDatabase()
        self.addAsyncCleanup(asynchronous.close)
        return database, asynchronous

    async def test_sync_and_async_buyers_compete_for_last_stock_across_lock_batches(self):
        database, asynchronous = await self.open_databases(seed=False)
        def seed():
            with database.connection() as connection:
                connection.execute("INSERT INTO stores(id,name,description) VALUES (2,'隔离并发店铺','fixture')")
                connection.executemany('INSERT INTO users(id,name,phone,password_hash) VALUES (?,?,?,?)',
                    [(side, f'fixture{side}', f'1390000000{side}', 'unused') for side in (1, 2)])
                connection.executemany('INSERT INTO products(id,name,subtitle,category,price,original_price,stock,image,color,description,store_id) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,2)',
                    [(identifier, f'fixture{identifier}', '', '测试', 1000, 2000, 2, 'mug', '#ffffff', 'fixture')
                     for identifier in range(1000, 1205)])
                connection.executemany('INSERT INTO cart_items(user_id,product_id,quantity) VALUES (?,?,2)',
                                       [(side, identifier) for side in (1, 2) for identifier in range(1000, 1205)])
        await asyncio.to_thread(seed)
        barrier = threading.Barrier(2)
        async def buy(connection, side):
            original = connection.lock_products
            async def contend(identifiers):
                await asyncio.to_thread(barrier.wait, 10)
                return await original(reversed(list(identifiers)))
            cart = await logic.cart_data(connection, side, store_id=2)
            payload = CheckoutInput('测试', f'1390000000{side}', '真实MySQL独立测试库',
                                    f'contention-checkout-{side:04d}', store_id=2,
                                    cart_revision=cart['groups'][0]['cart_revision'])
            with patch.object(connection, 'lock_products', contend):
                try:
                    result = await Commerce().checkout(payload, {'id': side}, connection)
                    return (201, result['id'])
                except MallError as error:
                    return (error.status_code, error.detail)
        def sync_buy():
            with database.connection() as raw:
                return asyncio.run(buy(SyncConnectionAdapter(raw, database.path), 1))
        async with asynchronous.connection() as connection:
            results = await asyncio.wait_for(asyncio.gather(asyncio.to_thread(sync_buy), buy(connection, 2)), 30)
            self.assertEqual(sorted(status for status, _ in results), [201, 409], results)
            self.assertEqual((await connection.execute('SELECT COUNT(*) FROM orders')).fetchone()[0], 1)
            self.assertEqual((await connection.execute('SELECT COUNT(*) FROM order_items')).fetchone()[0], 205)
            self.assertEqual((await connection.execute('SELECT SUM(stock) FROM products')).fetchone()[0], 0)
            self.assertEqual((await connection.execute('SELECT COUNT(*) FROM cart_items')).fetchone()[0], 205)

    async def checkout_with_coupon(self, connection):
        await connection.execute("INSERT INTO users(id,name,phone,password_hash) VALUES (1,'买家','13900000001','unused')")
        await connection.execute('INSERT INTO user_coupons(user_id,coupon_id) VALUES (1,1)')
        await connection.execute('INSERT INTO cart_items(user_id,product_id,quantity) VALUES (1,1,2)')
        original = (await connection.execute('SELECT stock,sales,version FROM products WHERE id=1')).fetchone()
        payload = CheckoutInput('买家', '13900000001', '隔离测试数据库地址', 'reservation-test-001', coupon_id=1)
        order = await Commerce().checkout(payload, {'id': 1}, connection)
        return order, payload, original

    async def assert_released(self, connection, original, version_changes):
        product = (await connection.execute('SELECT stock,sales,version FROM products WHERE id=1')).fetchone()
        self.assertEqual(product['stock'], original['stock'])
        self.assertEqual(product['sales'], original['sales'])
        self.assertEqual(product['version'], original['version'] + version_changes)
        coupon = (await connection.execute('SELECT used_order_id FROM user_coupons WHERE user_id=1 AND coupon_id=1')).fetchone()
        self.assertIsNone(coupon['used_order_id'])

    async def test_payment_waiting_on_product_expires_before_closed_store_check(self):
        _, database = await self.open_databases(seed=True)
        async with database.connection() as buyer, database.connection() as holder:
            order, payload, original = await self.checkout_with_coupon(buyer)
            await holder.execute('UPDATE stores SET is_active=0 WHERE id=?', (order['store_id'],))
            deadline = order_expiration.payment_deadline(order['created_at'])
            locking = asyncio.Event()
            lock_products = buyer.lock_products

            async def wait_for_product(identifiers):
                locking.set()
                return await lock_products(identifiers)

            with patch.object(order_expiration, 'utc_now', return_value=deadline - timedelta(seconds=1)) as clock, \
                    patch.object(buyer, 'lock_products', wait_for_product):
                async with transaction(holder, serialized=False):
                    await holder.lock_products([1])
                    payment = asyncio.create_task(Commerce().pay(order['id'], {'id': 1}, buyer))
                    await asyncio.wait_for(locking.wait(), 5)
                    self.assertFalse(payment.done())
                    clock.return_value = deadline
                with self.assertRaises(MallError) as conflict:
                    await payment
                self.assertEqual(conflict.exception.status_code, 409)
                self.assertEqual(conflict.exception.detail, order_expiration.EXPIRED_MESSAGE)
                await self.assert_released(buyer, original, version_changes=2)
                self.assertEqual(await order_expiration.expire_due_orders(holder), 0)
                replay = await Commerce().checkout(payload, {'id': 1}, buyer)
            self.assertEqual(replay['id'], order['id'])
            self.assertEqual(replay['status'], 'cancelled')
            self.assertTrue(replay['is_expired'])
            self.assertEqual(sum(event['stage'] == 'expired' for event in replay['tracking_events']), 1)
            await self.assert_released(buyer, original, version_changes=2)

    async def test_concurrent_sync_and_async_refund_approvals_release_once(self):
        database, asynchronous = await self.open_databases(seed=True)
        async with asynchronous.connection() as connection:
            order, _, original = await self.checkout_with_coupon(connection)
            await Commerce().pay(order['id'], {'id': 1}, connection)
            refund = await features.request_refund(order['id'], RefundInput('测试退货', 'refund-contention-001'),
                                                   {'id': 1}, connection)
            await connection.execute("INSERT INTO users(id,name,phone,password_hash,role,store_id) "
                                     "VALUES (2,'店长','13900000002','unused','admin',?)", (order['store_id'],))
            manager = {'id': 2, 'role': 'admin', 'store_id': order['store_id'], 'is_active': 1}
            barrier = threading.Barrier(2)

            async def approve(adapter):
                await asyncio.to_thread(barrier.wait, 5)
                return await features.admin_decide_refund(refund['id'], RefundDecisionInput(True), manager,
                                                          adapter, request=SimpleNamespace())

            def sync_approve():
                with database.connection() as raw:
                    return asyncio.run(approve(SyncConnectionAdapter(raw, database.path)))

            results = await asyncio.gather(asyncio.to_thread(sync_approve), approve(connection))
            self.assertEqual(results[0], results[1])
            self.assertEqual(results[0]['status'], 'approved')
            self.assertEqual(results[0]['amount'], order['total'])
            self.assertTrue(results[0]['restocked'])
            self.assertEqual((await connection.execute('SELECT refund_status FROM orders')).fetchone()[0], 'approved')
            audits = await connection.execute("SELECT COUNT(*) FROM audit_logs WHERE action='refund_decision'")
            self.assertEqual(audits.fetchone()[0], 1)
            await self.assert_released(connection, original, version_changes=3)
