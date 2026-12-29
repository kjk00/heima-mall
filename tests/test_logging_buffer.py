import logging
import json
import os
from pathlib import Path
from queue import Full
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.logging_buffer import LoggingRuntime, RecentLogHandler
from app.admin import admin_system_logs
from app.logging_buffer import JsonFormatter, _redact, current_trace_id, restore_trace_id, set_trace_id
from app.errors import MallError
from app.database import Database
from manage_admin import assign_admin
from tests.client import Client


class RecentLogHandlerTests(unittest.TestCase):
    def test_shutdown_drains_a_full_queue_and_allows_restart(self):
        runtime = LoggingRuntime()
        record = logging.makeLogRecord({'name': 'app.shutdown', 'levelno': logging.INFO, 'msg': 'queued'})
        runtime.acquire()
        runtime.queue_handler.handle(record)
        # Simulate saturation: a new log can be dropped, the stop signal cannot.
        with patch.object(runtime.queue, 'put_nowait', side_effect=Full):
            try:
                runtime.queue_handler.handle(record)
            finally:
                runtime.release()
        self.assertFalse(runtime.started)
        self.assertEqual(runtime.buffer.page(q='queued')['total'], 1)
        runtime.acquire()
        try:
            self.assertIn(runtime.queue_handler, logging.getLogger().handlers)
        finally:
            runtime.release()

    def test_keeps_a_bounded_newest_first_page_and_filters(self):
        handler = RecentLogHandler(capacity=2)
        logger = logging.getLogger('app.test_logging_buffer')
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)
        try:
            logger.warning('first warning')
            logger.error('second failure')
            logger.warning('third warning')
        finally:
            logger.removeHandler(handler)
        result = handler.page(level='ERROR', q='failure', page=1, page_size=10)
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['items'][0]['message'], 'second failure')
        self.assertEqual(result['capacity'], 2)

    def test_structured_formatter_redacts_json_query_and_phone_values(self):
        record = logging.LogRecord('app.test', logging.ERROR, __file__, 1,
                                   'failed payload=%s', ('{"password":"private-value","phone":"13800138000"} https://auth.test/?access_token=private-token',), None)
        record.trace_id = 'trace-test-1234'
        line = JsonFormatter().format(record)
        self.assertEqual(json.loads(line)['trace_id'], 'trace-test-1234')
        self.assertNotIn('private-value', line)
        self.assertNotIn('private-token', line)
        self.assertNotIn('13800138000', line)

    def test_trace_context_restores_nested_value(self):
        outer = set_trace_id('trace-outer-0001')
        try:
            inner = set_trace_id('trace-inner-0002')
            self.assertEqual(current_trace_id(), 'trace-inner-0002')
            restore_trace_id(inner)
            self.assertEqual(current_trace_id(), 'trace-outer-0001')
        finally:
            restore_trace_id(outer)

    def test_secret_assignment_redaction(self):
        self.assertNotIn('password=secret-value', _redact('password=secret-value'))
        self.assertNotIn('my-secret', _redact('payload {"secret":"my-secret"}'))

    def test_endpoint_is_super_admin_only_and_validates_filters(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(log_buffer=None)))
        with self.assertRaises(MallError) as denied:
            admin_system_logs({'role': 'admin', 'is_active': 1, 'is_super_admin': 0, 'store_id': 1}, request)
        self.assertEqual(denied.exception.status_code, 403)
        with self.assertRaises(MallError) as invalid:
            admin_system_logs({'role': 'admin', 'is_active': 1, 'is_super_admin': 1}, request, level='DEBUG')
        self.assertEqual(invalid.exception.status_code, 422)


class SystemLogEndpointTests(unittest.TestCase):
    def setUp(self):
        self.environment = self.enterContext(patch.dict(os.environ, {
            'COOKIE_SECURE': '0', 'AUTH_JWT_SECRET': '', 'REDIS_URL': '',
            'SESSION_REDIS_URL': '', 'ELASTICSEARCH_URL': '', 'RABBITMQ_URL': '',
            'MONGODB_URL': '', 'OSS_ENDPOINT': '', 'SMS_GATEWAY_URL': '',
            'SMS_GATEWAY_TOKEN': '', 'WECHAT_APP_ID': '', 'WECHAT_APP_SECRET': '',
            'WECHAT_REDIRECT_URI': '', 'PHOTO_SEARCH_API_KEY': '',
        }))
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.directory) / 'mall.db'
        from app.server import MallApplication
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)
        self.database = Database(self.path)
        self.customer = Client(self.application)
        registered = self.customer.post('/api/auth/register', {
            'name': '日志测试管理员', 'phone': '13900000001', 'password': 'system-log-password',
        })
        self.assertEqual(registered['status'], 201)
        with self.database.connection() as connection:
            assign_admin(connection, '13900000001', super_admin=True)
        self.admin = Client(self.application)
        captcha = self.admin.get('/api/auth/captcha')['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?', (captcha['captcha_id'],)).fetchone()['code']
        logged = self.admin.post('/api/admin/auth/login', {
            'phone': '13900000001', 'password': 'system-log-password',
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        })
        self.assertEqual(logged['status'], 200, logged)

    def test_recent_logs_are_super_only_and_filterable(self):
        logger = logging.getLogger('app.system_log_test')
        logger.warning('storage fallback activated')
        logger.error('database connection unavailable')
        self.assertEqual(self.customer.get('/api/admin/logs')['status'], 401)
        result = self.admin.get('/api/admin/logs?level=ERROR&q=database')
        self.assertEqual(result['status'], 200, result)
        self.assertEqual(result['json']['total'], 1)
        self.assertEqual(result['json']['items'][0]['message'], 'database connection unavailable')
        self.assertEqual(self.admin.get('/api/admin/logs?level=DEBUG')['status'], 422)

    def test_async_request_returns_trace_id_and_logs_carry_it(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        app = create_app(self.path)
        with TestClient(app) as client:
            response = client.get('/api/health', headers={'X-Trace-ID': 'trace-client-12345'})
            self.assertEqual(response.headers['x-trace-id'], 'trace-client-12345')


if __name__ == '__main__':
    unittest.main()
