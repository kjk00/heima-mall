"""Explicit refund state stays atomic, migratable and visible through both APIs."""
from contextlib import contextmanager, asynccontextmanager
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.database import Database, SCHEMA
from app.refund_status import REFUND_STATUS_BACKFILL
from app.server import MallApplication
from tests.client import Client


ASGI_AVAILABLE = all(importlib.util.find_spec(name) for name in
    ('fastapi', 'httpx', 'sqlalchemy', 'aiomysql', 'aiosqlite', 'greenlet'))


class RefundStatusLifecycle:
    def setup_clients(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'refund-status.db'
        self.database = Database(self.path)
        self.build_clients()
        self.uid = self.ok(self.post(self.user, '/api/auth/register',
            {'name':'退款用户', 'phone':'13800138000', 'password':'test123456'}), 201)['id']
        self.provision_admin()

    def ok(self, response, status=200):
        self.assertEqual(self.status(response), status, self.data(response))
        return self.data(response)

    def paid_order(self):
        self.ok(self.post(self.user, '/api/cart', {'product_id':1, 'quantity':1}))
        order = self.ok(self.post(self.user, '/api/orders', {
            'recipient':'测试', 'phone':'13800138000', 'address':'上海市退款专项测试地址',
            'idempotency_key':'refund-status-order-0001'}), 201)
        self.assertEqual(order['refund_status'], 'none')
        return self.ok(self.post(self.user, f"/api/orders/{order['id']}/pay"))

    def refund(self, order, key='refund-status-request-0001'):
        return self.ok(self.post(self.user, f"/api/orders/{order['id']}/refund",
            {'reason':'商品不需要了', 'idempotency_key':key}))

    def decision(self, refund, approve=True):
        return self.ok(self.post(self.admin, f"/api/admin/refunds/{refund['id']}/decision",
            {'approve':approve, 'note':'' if approve else '请补充退货凭证'}))

    def assert_order_state(self, order, state):
        current = self.ok(self.get(self.user, f"/api/orders/{order['id']}"))
        self.assertEqual((current['status'], current['refund_status']), ('paid', state))
        listed = self.ok(self.get(self.user, '/api/orders'))['items']
        self.assertEqual(next(row for row in listed if row['id'] == order['id'])['refund_status'], state)
        return current

    def assert_statistics(self, order, revenue, awaiting):
        dashboard = self.ok(self.get(self.admin, '/api/admin/dashboard'))
        self.assertEqual(dashboard['summary']['revenue'], revenue)
        self.assertEqual(sum(day['revenue'] for day in dashboard['trend']), revenue)
        self.assertEqual(dashboard['summary']['awaiting_shipment'], awaiting)
        stores = self.ok(self.get(self.admin, '/api/admin/stores'))['items']
        self.assertEqual(next(store for store in stores if store['id'] == order['store_id'])['revenue'], revenue)
        customers = self.ok(self.get(self.admin, '/api/admin/users'))['items']
        self.assertEqual(next(row for row in customers if row['id'] == self.uid)['spent'], revenue)

    def snapshot(self, order):
        with self.database.connection() as connection:
            return {
                'order':dict(connection.execute('SELECT * FROM orders WHERE id=?', (order['id'],)).fetchone()),
                'refunds':[dict(row) for row in connection.execute('SELECT * FROM refunds WHERE order_id=? ORDER BY id', (order['id'],))],
                'product':dict(connection.execute('SELECT * FROM products WHERE id=1').fetchone()),
            }

    def test_refund_states_reapplication_idempotency_and_all_revenue_statistics(self):
        order = self.paid_order()
        self.assert_order_state(order, 'none')
        self.assert_statistics(order, order['total'], 1)
        first = self.refund(order)
        self.assertEqual(self.refund(order)['id'], first['id'])
        self.assert_order_state(order, 'pending')
        self.assert_statistics(order, order['total'], 0)
        self.assertEqual(self.status(self.post(self.admin, f"/api/admin/orders/{order['id']}/ship",
            {'carrier':'测试快递', 'tracking_no':'REFUND0001'})), 409)
        self.decision(first, False)
        self.assert_order_state(order, 'rejected')
        self.assert_statistics(order, order['total'], 1)
        second = self.refund(order, 'refund-status-request-0002')
        self.assert_order_state(order, 'pending')
        # Replaying an older request or decision must not overwrite current state.
        self.refund(order)
        self.decision(first, False)
        self.assert_order_state(order, 'pending')
        self.decision(second)
        self.assert_order_state(order, 'approved')
        self.assert_statistics(order, 0, 0)
        snapshot = self.snapshot(order)
        self.decision(second)
        self.decision(first, False)
        self.assertEqual(self.snapshot(order), snapshot)
        self.assert_order_state(order, 'approved')

    def test_request_and_decision_roll_back_with_the_order_state(self):
        order = self.paid_order()
        before = self.snapshot(order)
        with self.database.connection() as connection:
            connection.execute("""CREATE TRIGGER reject_refund_state BEFORE UPDATE OF refund_status ON orders
                BEGIN SELECT RAISE(ABORT,'injected refund state failure'); END""")
        with patch('logging.exception'):
            response = self.post(self.user, f"/api/orders/{order['id']}/refund",
                {'reason':'退款', 'idempotency_key':'refund-status-rollback-0001'})
        self.assertGreaterEqual(self.status(response), 400)
        self.assertEqual(self.snapshot(order), before)
        with self.database.connection() as connection:
            connection.execute('DROP TRIGGER reject_refund_state')
        refund = self.refund(order)
        before = self.snapshot(order)
        with self.database.connection() as connection:
            connection.execute("""CREATE TRIGGER reject_refund_state BEFORE UPDATE OF refund_status ON orders
                BEGIN SELECT RAISE(ABORT,'injected refund state failure'); END""")
        with patch('logging.exception'):
            response = self.post(self.admin, f"/api/admin/refunds/{refund['id']}/decision", {'approve':True})
        self.assertGreaterEqual(self.status(response), 400)
        self.assertEqual(self.snapshot(order), before)


class WSGIRefundStatusTests(RefundStatusLifecycle, unittest.TestCase):
    def setUp(self):
        self.setup_clients()

    def build_clients(self):
        app = MallApplication(self.path)
        self.user, self.admin = Client(app), Client(app)

    def provision_admin(self):
        self.admin.provision_admin({'name':'退款管理员', 'phone':'13700137000', 'password':'test123456'})

    @staticmethod
    def post(client, path, payload=None): return client.post(path, payload)
    @staticmethod
    def get(client, path): return client.get(path)
    @staticmethod
    def data(response): return response['json']
    @staticmethod
    def status(response): return response['status']


@unittest.skipUnless(ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class ASGIRefundStatusTests(RefundStatusLifecycle, unittest.TestCase):
    def setUp(self):
        self.setup_clients()

    def build_clients(self):
        import httpx2
        from fastapi.testclient import TestClient
        from app.main import create_app
        app = create_app(self.path)
        transport = self.enterContext(TestClient(app, raise_server_exceptions=False))
        class Browser:
            def __init__(self): self.cookies = httpx2.Cookies()
            def request(self, method, path, **kwargs):
                transport.cookies.clear()
                transport.cookies.update(self.cookies)
                response = transport.request(method, path, **kwargs)
                self.cookies = httpx2.Cookies(transport.cookies)
                return response
        self.user, self.admin = Browser(), Browser()

    def provision_admin(self):
        from manage_admin import assign_admin
        self.ok(self.post(self.admin, '/api/auth/register',
            {'name':'退款管理员', 'phone':'13700137000', 'password':'test123456'}), 201)
        with self.database.connection() as connection:
            assign_admin(connection, '13700137000', super_admin=True)
        captcha = self.ok(self.get(self.admin, '/api/auth/captcha'))
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?', (captcha['captcha_id'],)).fetchone()['code']
        self.ok(self.post(self.admin, '/api/admin/auth/login',
            {'phone':'13700137000', 'password':'test123456', 'captcha_id':captcha['captcha_id'], 'captcha_code':code}))

    @staticmethod
    def post(client, path, payload=None):
        return client.request('POST', path, json=payload, headers={'X-Requested-With':'HeimaMall'})
    @staticmethod
    def get(client, path): return client.request('GET', path)
    @staticmethod
    def data(response): return response.json()
    @staticmethod
    def status(response): return response.status_code


class RefundStatusMigrationTests(unittest.TestCase):
    def test_legacy_backfill_approved_precedence_and_repeated_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / 'legacy.db')
            legacy = SCHEMA.replace(
                "    refund_status TEXT NOT NULL DEFAULT 'none' CHECK(refund_status IN ('none','pending','approved','rejected')),\n", '')
            with database.connection() as connection:
                connection.executescript(legacy)
                connection.execute("INSERT INTO users(id,phone,name,password_hash) VALUES (1,'13800138000','历史用户','unused')")
                for number in range(6):
                    connection.execute("""INSERT INTO orders(id,user_id,status,subtotal,shipping_fee,total,recipient,phone,address,idempotency_key)
                        VALUES (?,1,'paid',1000,0,1000,'测试','13800138000','迁移测试地址',?)""", (f'legacy-{number}', f'legacy-key-{number}'))
                cases = ((1,'pending'), (2,'rejected'), (3,'rejected'), (3,'pending'), (4,'approved'), (5,'approved'), (5,'rejected'))
                for number, (order, state) in enumerate(cases):
                    connection.execute('INSERT INTO refunds(order_id,user_id,reason,amount,status,idempotency_key) VALUES (?,1,?,1000,?,?)',
                        (f'legacy-{order}', '历史退款', state, f'legacy-refund-{number}'))
            database.initialize()
            with database.connection() as connection:
                self.assertEqual([row['refund_status'] for row in connection.execute('SELECT refund_status FROM orders ORDER BY id')],
                    ['none','pending','rejected','pending','approved','approved'])
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM orders WHERE status='paid'").fetchone()[0], 6)
                self.assertEqual(connection.execute("SELECT SUM(total) FROM orders WHERE status='paid' AND refund_status!='approved'").fetchone()[0], 4000)
                connection.execute('CREATE TABLE refund_state_writes(id INTEGER)')
                connection.execute("""CREATE TRIGGER audit_refund_state AFTER UPDATE OF refund_status ON orders
                    BEGIN INSERT INTO refund_state_writes VALUES (1); END""")
            database.initialize()
            with database.connection() as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM refund_state_writes').fetchone()[0], 0)
                connection.execute("UPDATE orders SET refund_status='none' WHERE id='legacy-4'")
            # Recover a crash after an ADD COLUMN committed but before backfill.
            database.initialize()
            with database.connection() as connection:
                self.assertEqual(connection.execute("SELECT refund_status FROM orders WHERE id='legacy-4'").fetchone()[0], 'approved')
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute("UPDATE orders SET refund_status='invalid' WHERE id='legacy-4'")

    def test_sync_mysql_initialization_adds_missing_state_and_always_retries_backfill(self):
        from app.mysql import MySQLDatabase
        for missing in (True, False):
            with self.subTest(missing=missing):
                calls = []
                class FakeConnection:
                    def execute(self, sql, parameters=()):
                        calls.append((sql, parameters))
                        if tuple(parameters[-1:]) == ('system_settings',):
                            return SimpleNamespace(fetchall=lambda: [
                                {'column_name': 'updated_by'},
                                {'column_name': 'updated_at', 'data_type': 'varchar', 'maximum_length': 32},
                            ])
                        exists = not (missing and tuple(parameters[-2:]) == ('orders','refund_status'))
                        return SimpleNamespace(fetchone=lambda: (1,) if exists else None)
                @contextmanager
                def connection(**kwargs): yield FakeConnection()
                database = object.__new__(MySQLDatabase)
                database.name, database.connection = 'isolated_refund_test', connection
                with patch('app.search.sync_enabled', return_value=False):
                    database.initialize(seed=False, create_schema=True)
                self.assertEqual(sum(sql.startswith('ALTER TABLE orders ADD COLUMN refund_status') for sql, _ in calls), int(missing))
                self.assertEqual(sum(sql == REFUND_STATUS_BACKFILL for sql, _ in calls), 1)


@unittest.skipUnless(importlib.util.find_spec('sqlalchemy'), 'SQLAlchemy is not installed')
class AsyncMySQLRefundMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_mysql_initialization_adds_state_and_retries_backfill(self):
        from app.async_database import AsyncDatabase
        for missing in (True, False):
            with self.subTest(missing=missing):
                calls = []
                class FakeConnection:
                    async def execute(self, sql, parameters=()):
                        calls.append((sql, parameters))
                        if tuple(parameters[-1:]) == ('system_settings',):
                            return SimpleNamespace(fetchall=lambda: [
                                {'column_name': 'updated_by'},
                                {'column_name': 'updated_at', 'data_type': 'varchar', 'maximum_length': 32},
                            ])
                        exists = not (missing and tuple(parameters[-2:]) == ('orders','refund_status'))
                        return SimpleNamespace(fetchone=lambda: (1,) if exists else None)
                @asynccontextmanager
                async def connection(): yield FakeConnection()
                @asynccontextmanager
                async def begin(): yield SimpleNamespace(exec_driver_sql=AsyncMock())
                admin_engine = SimpleNamespace(begin=begin, dispose=AsyncMock())
                database = object.__new__(AsyncDatabase)
                database.backend = 'mysql'
                database.settings = SimpleNamespace(name='isolated_refund_test')
                database.engine = SimpleNamespace(url=SimpleNamespace(set=lambda **kwargs: 'unused-url'))
                database.connection, database.seed = connection, AsyncMock()
                with patch.dict('os.environ', {'MYSQL_INITIALIZE_SCHEMA':'1'}), \
                        patch('app.async_database.create_async_engine', return_value=admin_engine), \
                        patch('app.search.sync_enabled', return_value=False):
                    await database.initialize()
                self.assertEqual(sum(sql.startswith('ALTER TABLE orders ADD COLUMN refund_status') for sql, _ in calls), int(missing))
                self.assertEqual(sum(sql == REFUND_STATUS_BACKFILL for sql, _ in calls), 1)


if __name__ == '__main__':
    unittest.main()
