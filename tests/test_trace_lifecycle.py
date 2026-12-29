import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.server import MallApplication
from tests.client import Client


class TraceAndLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.environment = self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-trace-lifecycle-'))
        self.path = Path(self.directory) / 'mall.db'

    def test_wsgi_trace_is_preserved_on_success_and_failure(self):
        application = MallApplication(self.path)
        self.addCleanup(application.close)
        client = Client(application)

        ok = client.get('/api/health', headers={'X-Trace-ID': 'trace-wsgi-success-001'})
        self.assertEqual(ok['status'], 200, ok)
        self.assertEqual(dict(ok['headers'])['X-Trace-ID'], 'trace-wsgi-success-001')
        self.assertEqual(len(dict(ok['headers'])['X-Request-ID']), 24)

        failed = client.get('/api/does-not-exist', headers={'X-Trace-ID': 'trace-wsgi-failure-002'})
        self.assertEqual(failed['status'], 404, failed)
        self.assertEqual(dict(failed['headers'])['X-Trace-ID'], 'trace-wsgi-failure-002')
        deadline = time.monotonic() + 1
        entries = []
        while time.monotonic() < deadline and not entries:
            time.sleep(0.01)
            entries = application.state.log_runtime.buffer.page(q='trace-wsgi-failure-002')['items']
        self.assertTrue(entries)
        self.assertEqual(entries[0]['trace_id'], 'trace-wsgi-failure-002')

    async def test_asgi_trace_ids_do_not_cross_concurrent_requests(self):
        from app.main import create_app

        application = create_app(self.path)
        async with application.router.lifespan_context(application):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application),
                                         base_url='http://testserver') as client:
                async def request(index):
                    trace = f'trace-asgi-{index:03d}-parallel'
                    response = await client.get('/api/health', headers={'X-Trace-ID': trace})
                    return response, trace

                results = await asyncio.gather(*(request(index) for index in range(12)))
                for response, trace in results:
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.headers['x-trace-id'], trace)
                    self.assertEqual(len(response.headers['x-request-id']), 24)

    async def test_wsgi_async_closer_works_while_an_event_loop_is_running(self):
        closed = asyncio.Event()

        async def close_resource():
            closed.set()

        MallApplication._close_async(close_resource)
        self.assertTrue(closed.is_set())

    async def test_lifespan_initialization_failure_closes_already_created_resources(self):
        from app.main import create_app

        application = create_app(self.path)
        initialize = AsyncMock(side_effect=RuntimeError('synthetic initialization failure'))
        database_close = AsyncMock()
        application.state.database.initialize = initialize
        application.state.database.close = database_close
        with self.assertRaisesRegex(RuntimeError, 'synthetic initialization failure'):
            async with application.router.lifespan_context(application):
                pass
        initialize.assert_awaited_once()
        database_close.assert_awaited_once()
        self.assertIsNone(application.state.log_buffer)


if __name__ == '__main__':
    unittest.main()
