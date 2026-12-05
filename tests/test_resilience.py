"""Failure injection against temporary databases only; no production services."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app.async_cache import AsyncCatalogCache
from app.errors import MallError
from app.resilience import RuntimeHealth


class CatalogResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.cache = AsyncCatalogCache(Path('/tmp/heima-resilience-synthetic'))
        self.value = {'items': [{'id': 1, 'stock': 8, 'price': 100}], 'total': 1}

    async def load(self):
        return self.value

    async def unavailable(self):
        raise sqlite3.OperationalError('synthetic connection failure')

    async def test_snapshot_is_read_only_bounded_and_recovers(self):
        fresh = await self.cache.read(None, 'products', {'q': 'test'}, self.load)
        metadata = []
        stale = await self.cache.read(None, 'products', {'q': 'test'}, self.unavailable, on_degraded=metadata.append)
        self.assertEqual(stale['items'][0]['stock'], 0)
        self.assertTrue(stale['_fallback']['read_only'])
        self.assertTrue(stale['items'][0]['read_only'])
        self.assertEqual(metadata[0]['snapshot_at'], stale['_fallback']['snapshot_at'])
        self.assertEqual(fresh['items'][0]['stock'], 8)
        self.assertNotIn('_fallback', await self.cache.read(None, 'products', {'q': 'test'}, self.load))
        with self.assertRaises(MallError) as error:
            await self.cache.read(None, 'products', {'q': 'different'}, self.unavailable)
        self.assertEqual(error.exception.status_code, 503)
        key = self.cache._snapshot_key('products', {'q': 'test'})
        saved = self.cache.snapshots[key]
        self.cache.snapshots[key] = (saved[0] - 301, *saved[1:])
        with self.assertRaises(MallError):
            await self.cache.read(None, 'products', {'q': 'test'}, self.unavailable)

    async def test_private_operations_never_snapshot_and_not_found_invalidates(self):
        self.assertEqual(await self.cache.read(None, 'orders', {}, self.load), self.value)
        self.assertFalse(self.cache.snapshots)
        await self.cache.read(None, 'product', {'product_id': 1}, self.load)
        async def removed():
            raise MallError(404, 'removed')
        with self.assertRaises(MallError):
            await self.cache.read(None, 'product', {'product_id': 1}, removed)
        self.assertFalse(self.cache.snapshots)
        with self.assertRaises(MallError):
            await self.cache.read(None, 'product', {'product_id': 1}, self.unavailable)

    async def test_gate_has_bound_and_cancellation_releases_slot(self):
        self.cache.admission = asyncio.Semaphore(1)
        self.cache.read_wait = 0.01
        entered = asyncio.Event()
        async def blocked():
            entered.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(self.cache.read(None, 'products', {}, blocked))
        await asyncio.wait_for(entered.wait(), 1)
        with self.assertRaises(MallError) as error:
            await self.cache.read(None, 'products', {}, self.load)
        self.assertEqual(error.exception.status_code, 503)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await self.cache.read(None, 'products', {}, self.load), self.value)

    async def test_snapshots_do_not_grow_without_bound(self):
        for index in range(150):
            await self.cache.read(None, 'products', {'page': index}, self.load)
        self.assertEqual(len(self.cache.snapshots), 128)
        self.assertLessEqual(self.cache.snapshot_bytes, 16 * 1024 * 1024)


class HealthStateTests(unittest.TestCase):
    def test_invalid_monitor_threshold_rejected_before_database_creation(self):
        from app.main import create_app
        for value in ('0', '-1', 'invalid'):
            with self.subTest(value=value), patch.dict(os.environ, {
                'SEARCH_OUTBOX_ALERT_ROWS': value}, clear=True), patch('app.main.Database') as database:
                with self.assertRaises(ValueError):
                    create_app(Path('/private/tmp/synthetic-not-created.db'))
                database.assert_not_called()

    def test_worker_failures_recovery_and_staleness(self):
        health = RuntimeHealth()
        health.declare('synthetic')
        health.declare('optional', enabled=False)
        self.assertEqual(health.snapshot()['workers']['synthetic']['status'], 'starting')
        with self.assertLogs('app.resilience', level='WARNING'):
            health.failure('synthetic')
        self.assertEqual(health.snapshot()['workers']['synthetic']['status'], 'degraded')
        health.success('synthetic', processed=3)
        self.assertEqual(health.snapshot()['workers']['synthetic']['status'], 'ok')
        health.workers['synthetic']['last_tick'] -= 61
        self.assertEqual(health.snapshot()['workers']['synthetic']['status'], 'degraded')
        self.assertEqual(health.snapshot()['workers']['optional']['status'], 'disabled')


class HealthMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_worker_does_not_skip_other_workers_or_resource_cleanup(self):
        from app.main import create_app
        worker_cancelled = asyncio.Event()
        async def crash(*args, **kwargs):
            raise RuntimeError('synthetic worker crash')
        async def running(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                worker_cancelled.set()
        with tempfile.TemporaryDirectory(prefix='heima-shutdown-') as directory, patch.dict(os.environ, {}, clear=True):
            application = create_app(Path(directory) / 'synthetic.db')
            original_close = application.state.database.close
            closed = AsyncMock(wraps=original_close)
            with patch('app.main.run_runtime_monitor', crash), patch('app.main.run_order_expiration', running), patch.object(application.state.database, 'close', closed):
                with self.assertLogs('app.resilience', level='WARNING'):
                    async with application.router.lifespan_context(application):
                        await asyncio.sleep(0.01)
            self.assertTrue(worker_cancelled.is_set())
            closed.assert_awaited_once()

    async def test_backlog_alerts_database_failure_and_recovery(self):
        from app.resilience import sample_runtime_health
        health = RuntimeHealth()
        for name in ('runtime_monitor', 'search_sync', 'order_expiration'):
            health.declare(name)
        with patch('app.resilience.read_backlog', AsyncMock(return_value={
            'search_outbox': 10, 'overdue_orders': 2})), self.assertLogs('app.resilience', level='WARNING'):
            await sample_runtime_health(None, health, outbox_threshold=10, overdue_threshold=2)
        self.assertTrue(health.alerts['search_outbox'])
        self.assertTrue(health.alerts['overdue_orders'])
        with patch('app.resilience.read_backlog', AsyncMock(side_effect=sqlite3.OperationalError('private'))), self.assertLogs('app.resilience', level='WARNING'):
            await sample_runtime_health(None, health)
        self.assertEqual(health.backlog, {'status': 'unavailable'})
        self.assertTrue(health.alerts['runtime_monitor'])
        with patch('app.resilience.read_backlog', AsyncMock(return_value={
            'search_outbox': 0, 'overdue_orders': 0})):
            await sample_runtime_health(None, health)
        self.assertFalse(health.alerts['runtime_monitor'])
        self.assertFalse(health.alerts['overdue_orders'])

    async def test_unexpected_worker_exit_is_visible_and_cancellation_is_normal(self):
        health = RuntimeHealth()
        health.declare('synthetic')
        async def crash():
            raise RuntimeError('private credential must not be logged')
        with self.assertLogs('app.resilience', level='WARNING') as logs:
            task = asyncio.create_task(crash())
            health.watch('synthetic', task)
            with self.assertRaises(RuntimeError):
                await task
            await asyncio.sleep(0)
        self.assertEqual(health.snapshot()['workers']['synthetic']['status'], 'degraded')
        self.assertNotIn('private credential', str(logs.output))


class ASGIResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import httpx
        from app.main import create_app
        self.enterContext(patch.dict(os.environ, {
            'MAX_IN_FLIGHT_REQUESTS': '1', 'REQUEST_QUEUE_TIMEOUT_SECONDS': '0.02',
        }, clear=True))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-fallback-'))
        self.app = create_app(Path(directory) / 'synthetic.db')
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url='http://testserver',
            headers={'X-Requested-With': 'HeimaMall'}))

    async def register(self, phone='13900000001'):
        response = await self.client.post('/api/auth/register', json={
            'name': '合成故障测试', 'phone': phone, 'password': 'synthetic-password-only'})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def test_health_separates_liveness_and_readiness(self):
        @asynccontextmanager
        async def down():
            raise sqlite3.OperationalError('synthetic-private-database-message')
            yield
        with patch.object(self.app.state.database, 'connection', down):
            self.assertEqual((await self.client.get('/livez')).status_code, 200)
            for path in ('/readyz', '/api/health'):
                response = await self.client.get(path)
                self.assertEqual(response.status_code, 503)
                self.assertNotIn('synthetic-private', response.text)
                self.assertEqual(response.headers['cache-control'], 'no-store')

    async def test_readiness_times_out_without_hanging_liveness(self):
        @asynccontextmanager
        async def hung():
            await asyncio.Event().wait()
            yield
        with patch.object(self.app.state.database, 'connection', hung):
            response = await asyncio.wait_for(self.client.get('/readyz'), 2.5)
            self.assertEqual(response.status_code, 503)
            self.assertEqual((await self.client.get('/livez')).status_code, 200)

    async def test_catalog_db_fault_returns_marked_snapshot_only_for_known_query(self):
        from app.async_database import AsyncConnection
        response = await self.client.get('/api/products')
        self.assertEqual(response.status_code, 200)
        async def fail(*args, **kwargs):
            raise sqlite3.OperationalError('synthetic failure')
        with patch.object(AsyncConnection, 'execute', fail):
            response = await self.client.get('/api/products')
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers['x-catalog-mode'], 'snapshot')
            self.assertTrue(response.json()['_fallback']['read_only'])
            self.assertTrue(all(row['stock'] == 0 for row in response.json()['items']))
            self.assertEqual((await self.client.get('/api/products?q=unseen')).status_code, 503)
            # Core identity cannot use a catalog snapshot to authenticate.
            self.assertEqual((await self.client.get('/api/auth/me')).status_code, 401)
        response = await self.client.get('/api/products')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('x-catalog-mode', response.headers)
        self.assertNotIn('_fallback', response.json())

    async def test_admission_full_and_cancel_recover_without_blocking_liveness(self):
        entered = asyncio.Event()
        @self.app.get('/api/synthetic/blocked')
        async def blocked():
            entered.set()
            await asyncio.Event().wait()
        first = asyncio.create_task(self.client.get('/api/synthetic/blocked'))
        await asyncio.wait_for(entered.wait(), 1)
        try:
            response = await self.client.get('/api/products')
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers['retry-after'], '1')
            self.assertTrue(response.headers['x-request-id'])
            self.assertEqual((await self.client.get('/livez')).status_code, 200)
            self.assertEqual((await self.client.get('/readyz')).status_code, 200)
        finally:
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
        self.assertEqual((await self.client.get('/api/products')).status_code, 200)

    async def test_unexpected_errors_are_json_with_safe_request_id(self):
        @self.app.get('/api/synthetic/error')
        async def error():
            raise RuntimeError('synthetic-private-token-value')
        with self.assertLogs('app.main', level='WARNING') as logs:
            response = await self.client.get('/api/synthetic/error')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()['request_id'], response.headers['x-request-id'])
        self.assertNotIn('synthetic-private-token-value', response.text + str(logs.output))

    async def test_committed_but_lost_response_recovers_one_order(self):
        from app.async_database import AsyncConnection
        user = await self.register()
        coupons = (await self.client.get('/api/coupons')).json()
        coupon_id = next(item['id'] for item in coupons if item['code'] == 'WELCOME10')
        self.assertEqual((await self.client.post(f'/api/coupons/{coupon_id}/claim')).status_code, 200)
        await self.client.post('/api/cart', json={'product_id': 1, 'quantity': 1})
        async with self.app.state.database.connection() as connection:
            before = (await connection.execute('SELECT stock FROM products WHERE id=1')).fetchone()[0]
        original_commit = AsyncConnection.commit
        lost = False
        async def commit_then_lose(connection):
            nonlocal lost
            await original_commit(connection)
            if not lost:
                lost = True
                raise sqlite3.OperationalError('synthetic response loss after real commit')
        payload = dict(recipient='合成测试', phone='13900000001', address='仅用于临时故障测试的地址',
                       idempotency_key='synthetic-response-loss-0001', coupon_id=coupon_id, save_address=True)
        with patch.object(AsyncConnection, 'commit', commit_then_lose):
            response = await self.client.post('/api/orders', json=payload)
        self.assertEqual(response.status_code, 503, response.text)
        lookup = '/api/orders/by-idempotency/' + payload['idempotency_key']
        recovered = await self.client.get(lookup)
        self.assertEqual(recovered.status_code, 200, recovered.text)
        retried = await self.client.post('/api/orders', json=payload)
        self.assertEqual(retried.status_code, 201, retried.text)
        self.assertEqual(recovered.json()['id'], retried.json()['id'])
        self.assertEqual(recovered.json()['discount'], 1000)
        async with self.app.state.database.connection() as connection:
            count = (await connection.execute('SELECT COUNT(*) FROM orders WHERE user_id=?', (user['id'],))).fetchone()[0]
            after = (await connection.execute('SELECT stock FROM products WHERE id=1')).fetchone()[0]
            order_id = recovered.json()['id']
            self.assertEqual((await connection.execute('SELECT used_order_id FROM user_coupons WHERE user_id=? AND coupon_id=?',
                (user['id'], coupon_id))).fetchone()[0], order_id)
            for query, parameters in (
                ('SELECT COUNT(*) FROM order_items WHERE order_id=?', (order_id,)),
                ('SELECT COUNT(*) FROM addresses WHERE user_id=?', (user['id'],)),
                ("SELECT COUNT(*) FROM tracking_events WHERE order_id=? AND stage='awaiting'", (order_id,))):
                self.assertEqual((await connection.execute(query, parameters)).fetchone()[0], 1)
            self.assertEqual((await connection.execute('SELECT COUNT(*) FROM cart_items WHERE user_id=?',
                (user['id'],))).fetchone()[0], 0)
        self.assertEqual(count, 1)
        self.assertEqual(after, before - 1)
        # Neither an authenticated second user nor a guest can recover this order.
        await self.register('13900000002')
        self.assertEqual((await self.client.get(lookup)).status_code, 404)
        self.client.cookies.clear()
        self.assertEqual((await self.client.get(lookup)).status_code, 401)

    async def test_diagnostics_require_super_admin(self):
        from app.main import current_admin
        self.assertEqual((await self.client.get('/api/admin/diagnostics')).status_code, 401)
        self.app.dependency_overrides[current_admin] = lambda: dict(role='admin', is_active=1,
            is_super_admin=0, store_id=2)
        self.assertEqual((await self.client.get('/api/admin/diagnostics')).status_code, 403)
        self.app.dependency_overrides[current_admin] = lambda: dict(role='admin', is_active=1,
            is_super_admin=1, store_id=None)
        response = await self.client.get('/api/admin/diagnostics')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('order_expiration', response.json()['workers'])
        self.assertIn('search_outbox', response.json()['backlog'])
