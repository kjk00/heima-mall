"""Unique schema identities and bounded order IDs across both HTTP adapters."""
from pathlib import Path
import tempfile
import time
import unittest

from app.errors import MallError
from app.database import Database
from app.security import token_hash
from app.request_guard import validate_order_path
from app.routes import ROUTES, ORDER_ID_PATTERN, ORDER_ID_MAX_LENGTH, openapi_document, operation_id
from tests.client import Client

ORDER_ROUTES = [route for route in ROUTES if '{order_id}' in route.path]


class RouteMetadataTests(unittest.TestCase):
    def test_operation_ids_are_unique_stable_and_match_method_and_path(self):
        document = openapi_document()
        identities = []
        for route in ROUTES:
            identity = document['paths'][route.path][route.method.lower()]['operationId']
            self.assertEqual(identity, operation_id(route.method, route.path))
            identities.append(identity)
        self.assertEqual(len(identities), len(set(identities)))
        coupon_ids = [operation_id(route.method, route.path) for route in ROUTES
                      if route.operation == 'admin_save_coupon']
        self.assertGreater(len(coupon_ids), 1)
        self.assertEqual(len(coupon_ids), len(set(coupon_ids)))

    def test_every_order_schema_has_identical_bounds_and_format(self):
        document = openapi_document()
        for route in ORDER_ROUTES:
            with self.subTest(path=route.path):
                parameters = document['paths'][route.path][route.method.lower()]['parameters']
                parameter = next(item for item in parameters if item['name'] == 'order_id')
                self.assertEqual(parameter['schema'], {'type': 'string', 'minLength': 1,
                                                       'maxLength': ORDER_ID_MAX_LENGTH, 'pattern': ORDER_ID_PATTERN})

    def test_shared_validator_covers_all_order_operations_and_boundary(self):
        for route in ORDER_ROUTES:
            for value in ('a', 'a' * 40, 'HM20261201ABCDEF123456', 'unknown', 'OLD_ORDER', 'OLD-ORDER'):
                validate_order_path(route.method, route.path.replace('{order_id}', value))
            for value in ('a' * 41, 'bad.id', 'has space', '订单', 'trailing' + chr(10)):
                with self.subTest(path=route.path, value=value), self.assertRaises(MallError) as error:
                    validate_order_path(route.method, route.path.replace('{order_id}', value))
                self.assertEqual(error.exception.status_code, 422)
        validate_order_path('OPTIONS', '/api/orders/bad-id/pay')
        validate_order_path('GET', '/api/unrelated/bad-id')


class _OrderPathContract:
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-route-contract-'))
        self.path = Path(self.directory) / 'mall.db'
        self.open_application(self.path)

    def test_every_real_order_route_rejects_invalid_ids_before_business_handlers(self):
        for route in ORDER_ROUTES:
            for value in ('x' * 41, 'bad.id', 'has space', '订单'):
                with self.subTest(path=route.path, value=value):
                    status, body = self.request(route.method, route.path.replace('{order_id}', value))
                    self.assertEqual(status, 422, body)
                    self.assertEqual(body['detail'], '订单编号必须为1–40位英文字母、数字、下划线或连字符')

    def test_historical_order_ids_with_safe_separators_remain_accessible(self):
        database = Database(self.path)
        with database.connection() as connection:
            connection.execute('INSERT INTO users(id,phone,name,password_hash) VALUES (9001,?,?,?)',
                               ('13900009001', '历史订单用户', 'fixture-only'))
            connection.execute('INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,9001,?)',
                               (token_hash('legacy-order-contract'), int(time.time()) + 3600))
            for identifier in ('OLD_ORDER', 'OLD-ORDER'):
                connection.execute(
                    "INSERT INTO orders(id,user_id,status,subtotal,shipping_fee,total,recipient,phone,address,idempotency_key,store_id) "
                    "VALUES (?,9001,'paid',1000,0,1000,'测试','13900009001','历史订单测试地址',?,1)",
                    (identifier, 'legacy-key-' + identifier))
        self.client.cookies['heima_session'] = 'legacy-order-contract'
        for identifier in ('OLD_ORDER', 'OLD-ORDER'):
            status, body = self.request('GET', '/api/orders/' + identifier)
            self.assertEqual(status, 200, body)
            self.assertEqual(body['id'], identifier)

    def test_served_schema_has_unique_operation_ids(self):
        status, document = self.request('GET', '/openapi.json')
        self.assertEqual(status, 200)
        ids = [operation['operationId'] for methods in document['paths'].values()
               for operation in methods.values()]
        self.assertEqual(len(ids), len(set(ids)))


class WSGIOrderPathTests(_OrderPathContract, unittest.TestCase):
    def open_application(self, path):
        from app.server import MallApplication
        self.application = MallApplication(path)
        self.addCleanup(self.application.state.photo_search.close)
        self.client = Client(self.application)

    def request(self, method, path):
        result = self.client.request(method, path, {})
        return result['status'], result['json']


class FastAPIOrderPathTests(_OrderPathContract, unittest.TestCase):
    def open_application(self, path):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(path)
        self.client = self.enterContext(TestClient(self.application))

    def request(self, method, path):
        result = self.client.request(method, path, json={}, headers={'X-Requested-With': 'HeimaMall'})
        return result.status_code, result.json()

    def test_native_fastapi_schema_also_has_unique_dynamic_operation_ids(self):
        from fastapi.openapi.utils import get_openapi
        document = get_openapi(title='route contract', version='1', routes=self.application.routes)
        ids = [operation['operationId'] for methods in document['paths'].values()
               for operation in methods.values()]
        self.assertEqual(len(ids), len(set(ids)))
