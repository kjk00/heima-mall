"""Real notification contracts through isolated WSGI and ASGI adapters."""
import importlib.util
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from app.database import Database
from app.server import MallApplication
from manage_admin import assign_admin
from tests.client import Client


ASGI_AVAILABLE = all(importlib.util.find_spec(name) for name in
    ('fastapi', 'httpx', 'sqlalchemy', 'aiomysql', 'aiosqlite', 'greenlet'))
LIST = '/api/notifications'
READ = '/api/notifications/read'


class _NotificationContract:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'COOKIE_SECURE': '0', 'TRUSTED_PROXY_NETWORKS': '',
            'AUTH_JWT_SECRET': '', 'SMS_GATEWAY_URL': '', 'SMS_GATEWAY_TOKEN': '',
            'WECHAT_APP_ID': '', 'WECHAT_APP_SECRET': '', 'WECHAT_REDIRECT_URI': '',
            'REDIS_URL': '', 'ELASTICSEARCH_URL': '', 'RABBITMQ_URL': '',
            'PHOTO_SEARCH_API_KEY': '', 'MONGODB_URL': '', 'OSS_ENDPOINT': '',
        }))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-notifications-'))
        self.path = Path(directory) / 'notifications.db'
        self.database = Database(self.path)
        self.actor_sequence = 0
        self.order_sequence = 0
        self.open_application()
        self.anonymous = self.new_client()

    def ok(self, response, status=200):
        self.assertEqual(response['status'], status, response)
        return response['json']

    def actor(self, role='customer', *, store_id=2):
        self.actor_sequence += 1
        credentials = {'name': f'通知测试{self.actor_sequence}',
                       'phone': f'139{self.actor_sequence:08d}', 'password': 'notifications-test-password'}
        client = self.new_client()
        user = self.ok(self.request(client, 'POST', '/api/auth/register', credentials), 201)
        if role != 'customer':
            with self.database.connection() as connection:
                assign_admin(connection, credentials['phone'],
                             store_id=store_id if role == 'store' else None, super_admin=role == 'super')
            self.password_login(client, credentials, admin=True)
        return client, user['id'], credentials

    def password_login(self, client, credentials, *, admin=False, user_agent='Notification test browser A'):
        captcha = self.ok(self.request(client, 'GET', '/api/auth/captcha'))
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                      (captcha['captcha_id'],)).fetchone()['code']
        return self.ok(self.request(client, 'POST', '/api/admin/auth/login' if admin else '/api/auth/login', {
            'phone': credentials['phone'], 'password': credentials['password'],
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        }, headers={'User-Agent': user_agent}))

    def order(self, client, product_id=1):
        self.order_sequence += 1
        self.ok(self.request(client, 'POST', '/api/cart', {'product_id': product_id, 'quantity': 1}))
        return self.ok(self.request(client, 'POST', '/api/orders', {
            'recipient': '隔离通知测试', 'phone': '13800138000', 'address': '上海市通知隔离测试地址',
            'idempotency_key': f'notification-order-{self.order_sequence:08d}',
        }), 201)

    def notifications(self, client, **query):
        suffix = '?' + urlencode(query) if query else ''
        data = self.ok(self.request(client, 'GET', LIST + suffix))
        self.assertEqual(set(data), {'items', 'unread', 'channels', 'limit'})
        self.assertEqual(data['channels'], {'in_app': True, 'browser': True,
                                         'sms': False, 'email': False, 'push': False})
        self.assertEqual(data['limit'], 100)
        self.assertLessEqual(len(data['items']), 100)
        self.assertEqual(data['unread'], sum(not item['is_read'] for item in data['items']))
        self.assertEqual(len({item['id'] for item in data['items']}), len(data['items']))
        for item in data['items']:
            self.assertEqual(set(item), {'id', 'kind', 'title', 'body', 'created_at', 'critical', 'is_read'})
            self.assertIn(item['kind'], {'order', 'inventory', 'security'})
            self.assertIs(type(item['critical']), bool)
            self.assertIs(type(item['is_read']), bool)
            for field in ('id', 'title', 'body', 'created_at'):
                self.assertIsInstance(item[field], str)
            stamp = datetime.fromisoformat(item['created_at'].replace('Z', '+00:00'))
            self.assertEqual(stamp.utcoffset().total_seconds(), 0)
        return data

    @staticmethod
    def ids(data, kind):
        return {item['id'] for item in data['items'] if item['kind'] == kind}

    def read_rows(self, user_id):
        with self.database.connection() as connection:
            return [tuple(row) for row in connection.execute(
                'SELECT notification_id,read_at FROM notification_reads WHERE user_id=? ORDER BY notification_id',
                (user_id,))]

    def test_authentication_is_required_for_listing_and_marking_read(self):
        self.ok(self.request(self.anonymous, 'GET', LIST), 401)
        self.ok(self.request(self.anonymous, 'POST', READ, {'ids': ['security:missing']}), 401)

    def test_marking_read_requires_same_origin_write_protection(self):
        client, _, _ = self.actor()
        self.ok(self.request(client, 'POST', READ, {'ids': ['security:missing']}, csrf=False), 403)

    def test_empty_notifications_expose_capabilities_without_fabricated_events(self):
        client, user_id, _ = self.actor()
        data = self.notifications(client)
        self.assertEqual(data['items'], [])
        self.assertEqual(data['unread'], 0)
        self.assertEqual(self.read_rows(user_id), [])

    def test_customers_only_see_their_orders_and_state_changes_create_unread_ids(self):
        first, first_id, _ = self.actor()
        second, _, _ = self.actor()
        own = self.order(first)
        foreign = self.order(second)
        initial = self.notifications(first, stock_threshold=1000000)
        own_id = next(iter(self.ids(initial, 'order')))
        self.assertEqual(self.ids(initial, 'order'), {f"order:{own['id']}:pending:unfulfilled:none"})
        self.assertNotIn(foreign['id'], json.dumps(initial))
        self.assertFalse(self.ids(initial, 'inventory'))
        self.ok(self.request(first, 'POST', READ, {'ids': [own_id]}))
        self.assertEqual(self.notifications(first)['unread'], 0)
        self.ok(self.request(first, 'POST', f"/api/orders/{own['id']}/pay"))
        changed = self.notifications(first)
        self.assertEqual(self.ids(changed, 'order'), {f"order:{own['id']}:paid:unfulfilled:none"})
        self.assertEqual(changed['unread'], 1)
        self.assertEqual(len(self.read_rows(first_id)), 1)

    def test_store_and_super_admins_are_scoped_to_real_orders_and_visible_low_stock(self):
        buyer, _, _ = self.actor()
        with self.database.connection() as connection:
            products = connection.execute('SELECT id,store_id FROM products WHERE is_active=1 ORDER BY id').fetchall()
            own_product = next(dict(row) for row in products if row['store_id'] == 2)
            foreign_product = next(dict(row) for row in products if row['store_id'] != 2)
        own = self.order(buyer, own_product['id'])
        foreign = self.order(buyer, foreign_product['id'])
        local, _, _ = self.actor('store', store_id=2)
        other, _, _ = self.actor('store', store_id=foreign_product['store_id'])
        super_admin, _, _ = self.actor('super')
        with self.database.connection() as connection:
            connection.execute('UPDATE products SET stock=1000')
            connection.execute('UPDATE products SET stock=5 WHERE id IN (?,?)', (own_product['id'], foreign_product['id']))
        local_data = self.notifications(local)
        other_data = self.notifications(other)
        super_data = self.notifications(super_admin)
        self.assertEqual(self.ids(local_data, 'order'), {f"order:{own['id']}:pending:unfulfilled:none"})
        self.assertEqual(self.ids(other_data, 'order'), {f"order:{foreign['id']}:pending:unfulfilled:none"})
        self.assertEqual({int(value.split(':')[1]) for value in self.ids(local_data, 'inventory')}, {own_product['id']})
        self.assertEqual({int(value.split(':')[1]) for value in self.ids(other_data, 'inventory')}, {foreign_product['id']})
        self.assertEqual(len(self.ids(super_data, 'order')), 2)
        self.assertEqual(len(self.ids(super_data, 'inventory')), 2)
        self.assertEqual(self.ids(self.notifications(local, stock_threshold=4), 'inventory'), set())
        with self.database.connection() as connection:
            connection.execute('UPDATE products SET is_active=0 WHERE id=?', (own_product['id'],))
            connection.execute('UPDATE stores SET is_active=0 WHERE id=?', (foreign_product['store_id'],))
        self.assertEqual(self.ids(self.notifications(super_admin), 'inventory'), set())

    def test_order_amount_threshold_uses_integer_cny_cents_and_mark_read_ignores_current_filters(self):
        client, _, _ = self.actor()
        order = self.order(client)
        exact = self.notifications(client, order_min_total=order['total'])
        identifier = next(iter(self.ids(exact, 'order')))
        self.assertFalse(self.ids(self.notifications(client, order_min_total=order['total'] + 1), 'order'))
        self.assertEqual(self.ok(self.request(client, 'POST', READ, {'ids': [identifier]})), {'read_ids': [identifier]})
        self.assertTrue(next(item for item in self.notifications(client)['items'] if item['id'] == identifier)['is_read'])

    def test_mark_read_is_deduplicated_idempotent_and_private_to_the_viewer(self):
        buyer, buyer_id, _ = self.actor()
        order = self.order(buyer)
        admin, admin_id, _ = self.actor('super')
        identifier = f"order:{order['id']}:pending:unfulfilled:none"
        expected = {'read_ids': [identifier]}
        self.assertEqual(self.ok(self.request(buyer, 'POST', READ, {'ids': [identifier, identifier]})), expected)
        before = self.read_rows(buyer_id)
        self.assertEqual(self.ok(self.request(buyer, 'POST', READ, {'ids': [identifier]})), expected)
        self.assertEqual(self.read_rows(buyer_id), before)
        self.assertEqual(self.read_rows(admin_id), [])
        self.assertFalse(next(item for item in self.notifications(admin)['items'] if item['id'] == identifier)['is_read'])

    def test_a_mixed_valid_and_foreign_batch_is_rejected_atomically(self):
        first, first_id, _ = self.actor()
        second, _, _ = self.actor()
        own, foreign = self.order(first), self.order(second)
        own_id = f"order:{own['id']}:pending:unfulfilled:none"
        foreign_id = f"order:{foreign['id']}:pending:unfulfilled:none"
        for ids in ([own_id, foreign_id], [own_id, 'security:does-not-exist']):
            with self.subTest(ids=ids):
                self.ok(self.request(first, 'POST', READ, {'ids': ids}), 404)
                self.assertEqual(self.read_rows(first_id), [])
        self.assertEqual(self.notifications(first)['unread'], 1)

    def test_a_store_admin_cannot_mark_another_stores_order_or_inventory(self):
        buyer, _, _ = self.actor()
        with self.database.connection() as connection:
            foreign = connection.execute('SELECT id FROM products WHERE store_id!=2 AND is_active=1 LIMIT 1').fetchone()['id']
            connection.execute('UPDATE products SET stock=5 WHERE id=?', (foreign,))
        order = self.order(buyer, foreign)
        local, local_id, _ = self.actor('store')
        super_admin, _, _ = self.actor('super')
        foreign_ids = [item['id'] for item in self.notifications(super_admin)['items']
                       if item['id'].startswith(f"order:{order['id']}:") or item['id'].startswith(f'inventory:{foreign}:')]
        self.assertEqual(len(foreign_ids), 2)
        for identifier in foreign_ids:
            self.ok(self.request(local, 'POST', READ, {'ids': [identifier]}), 404)
        self.assertEqual(self.read_rows(local_id), [])

    def test_query_thresholds_reject_nonintegers_and_out_of_range_values(self):
        client, _, _ = self.actor()
        for key, values in {'stock_threshold': ('-1', '1000001', '1.5', 'true', 'no', ''),
                            'order_min_total': ('-1', '100000001', '1.5', 'true', 'no', '')}.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.ok(self.request(client, 'GET', LIST + '?' + urlencode({key: value})), 422)
        self.notifications(client, stock_threshold=0, order_min_total=0)
        self.notifications(client, stock_threshold=1000000, order_min_total=100000000)

    def test_read_payload_validates_types_lengths_and_extra_fields(self):
        client, user_id, _ = self.actor()
        invalid = [{}, {'ids': []}, {'ids': ['x'] * 101}, {'ids': None}, {'ids': 'security:x'},
                   {'ids': {}}, {'ids': [True]}, {'ids': [1]}, {'ids': [None]}, {'ids': [[]]},
                   {'ids': ['']}, {'ids': ['x' * 161]}, {'ids': ['security:with space']},
                   {'ids': ['security:x'], 'user_id': 999}]
        for payload in invalid:
            with self.subTest(payload=payload):
                self.ok(self.request(client, 'POST', READ, payload), 422)
                self.assertEqual(self.read_rows(user_id), [])

    def test_successful_login_sources_are_private_and_only_new_sources_are_critical(self):
        client, user_id, credentials = self.actor()
        observer, _, _ = self.actor('super')
        for agent in ('Notification browser A', 'Notification browser A', 'Notification browser B', 'Notification browser A'):
            self.password_login(client, credentials, user_agent=agent)
        data = self.notifications(client)
        events = [item for item in data['items'] if item['kind'] == 'security']
        self.assertEqual(len(events), 4)
        self.assertEqual(sum(item['critical'] for item in events), 1)
        self.assertTrue(data['items'][0]['critical'])
        own_ids = {item['id'] for item in events}
        self.assertTrue(all(identifier.startswith('security:') and len(identifier.split(':')[1]) == 32 for identifier in own_ids))
        self.assertFalse(own_ids & self.ids(self.notifications(observer), 'security'))
        self.ok(self.request(observer, 'POST', READ, {'ids': [events[0]['id']]}), 404)
        serialized = json.dumps(data)
        for private in ('Notification browser', credentials['phone'], 'source_hash', 'password_hash'):
            self.assertNotIn(private, serialized)
        with self.database.connection() as connection:
            sources = connection.execute('SELECT source_hash,is_new_source FROM login_events WHERE user_id=?', (user_id,)).fetchall()
        self.assertEqual(len(sources), 4)
        self.assertTrue(all(len(row['source_hash']) == 64 for row in sources))

    def test_failed_password_login_and_token_refresh_do_not_create_security_events(self):
        client, user_id, credentials = self.actor()
        self.password_login(client, credentials)
        with self.database.connection() as connection:
            before = connection.execute('SELECT COUNT(*) FROM login_events WHERE user_id=?', (user_id,)).fetchone()[0]
        captcha = self.ok(self.request(client, 'GET', '/api/auth/captcha'))
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?', (captcha['captcha_id'],)).fetchone()['code']
        self.ok(self.request(client, 'POST', '/api/auth/login', {
            'phone': credentials['phone'], 'password': 'an-incorrect-password',
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        }), 401)
        self.request(client, 'POST', '/api/auth/refresh', {})
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM login_events WHERE user_id=?', (user_id,)).fetchone()[0], before)

    def test_critical_events_survive_the_hundred_item_limit_and_old_order_ids_remain_readable(self):
        client, _, credentials = self.actor()
        order = self.order(client)
        with self.database.connection() as connection:
            columns = [row[1] for row in connection.execute('PRAGMA table_info(orders)')]
            original = dict(connection.execute('SELECT * FROM orders WHERE id=?', (order['id'],)).fetchone())
            for index in range(110):
                row = original | {'id': f'notify-bulk-{index:04d}', 'idempotency_key': f'notify-bulk-key-{index:04d}'}
                connection.execute('INSERT INTO orders (' + ','.join(columns) + ') VALUES (' + ','.join('?' for _ in columns) + ')',
                                   tuple(row[column] for column in columns))
        self.password_login(client, credentials, user_agent='Notification browser A')
        self.password_login(client, credentials, user_agent='Notification browser B')
        data = self.notifications(client)
        self.assertEqual(len(data['items']), 100)
        self.assertTrue(data['items'][0]['critical'])
        hidden_id = 'order:notify-bulk-0000:pending:unfulfilled:none'
        self.assertNotIn(hidden_id, {item['id'] for item in data['items']})
        self.assertEqual(self.ok(self.request(client, 'POST', READ, {'ids': [hidden_id]})), {'read_ids': [hidden_id]})

    def test_disabled_accounts_cannot_list_or_mark_notifications_with_old_cookies(self):
        client, user_id, _ = self.actor()
        order = self.order(client)
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_active=0 WHERE id=?', (user_id,))
        self.ok(self.request(client, 'GET', LIST), 403)
        self.ok(self.request(client, 'POST', READ, {'ids': [f"order:{order['id']}:pending:unfulfilled:none"]}), 403)
        self.assertEqual(self.read_rows(user_id), [])

    def test_previously_displayed_order_and_inventory_states_remain_readable_after_changes(self):
        buyer, _, _ = self.actor()
        order = self.order(buyer)
        admin, _, _ = self.actor('store')
        with self.database.connection() as connection:
            connection.execute('UPDATE products SET stock=5 WHERE id=1')
        before = self.notifications(admin)
        old_order = next(identifier for identifier in self.ids(before, 'order') if identifier.startswith(f"order:{order['id']}:"))
        old_inventory = next(identifier for identifier in self.ids(before, 'inventory') if identifier.startswith('inventory:1:'))
        self.ok(self.request(buyer, 'POST', f"/api/orders/{order['id']}/pay"))
        with self.database.connection() as connection:
            connection.execute('UPDATE products SET stock=4,version=version+1 WHERE id=1')
        changed = self.notifications(admin)
        new_order = next(identifier for identifier in self.ids(changed, 'order') if identifier.startswith(f"order:{order['id']}:"))
        new_inventory = next(identifier for identifier in self.ids(changed, 'inventory') if identifier.startswith('inventory:1:'))
        self.assertNotEqual(new_order, old_order)
        self.assertNotEqual(new_inventory, old_inventory)
        self.assertEqual(self.ok(self.request(admin, 'POST', READ, {'ids': [old_order, old_inventory]})),
                         {'read_ids': [old_order, old_inventory]})
        current = self.notifications(admin)
        self.assertTrue(all(not item['is_read'] for item in current['items'] if item['id'] in {new_order, new_inventory}))

    def test_dashboard_timezone_validates_identifiers_and_preserves_permissions(self):
        self.ok(self.request(self.anonymous, 'GET', '/api/admin/dashboard?timezone_name=UTC'), 401)
        customer, _, _ = self.actor()
        self.ok(self.request(customer, 'GET', '/api/admin/dashboard?timezone_name=UTC'), 403)
        admin, _, _ = self.actor('super')
        default = self.ok(self.request(admin, 'GET', '/api/admin/dashboard'))
        self.assertEqual(default['timezone'], 'Asia/Shanghai')
        utc = self.ok(self.request(admin, 'GET', '/api/admin/dashboard?timezone_name=UTC'))
        self.assertEqual(utc['timezone'], 'UTC')
        for invalid in ('', 'Unknown/Not-a-zone', 'x' * 65, '../UTC'):
            with self.subTest(timezone=invalid):
                self.ok(self.request(admin, 'GET', '/api/admin/dashboard?' + urlencode({'timezone_name': invalid})), 422)

    def test_dashboard_local_day_boundaries_include_dst_short_and_long_days(self):
        buyer, _, _ = self.actor()
        admin, _, _ = self.actor('super')
        original_order = self.order(buyer)
        self.ok(self.request(buyer, 'POST', f"/api/orders/{original_order['id']}/pay"))
        with self.database.connection() as connection:
            columns = [row[1] for row in connection.execute('PRAGMA table_info(orders)')]
            original = dict(connection.execute('SELECT * FROM orders WHERE id=?', (original_order['id'],)).fetchone())
        cases = [
            ('2026-03-08T16:00:00+00:00', '2026-03-08',
             ['2026-03-08T04:59:59Z', '2026-03-08T05:00:00Z', '2026-03-09T03:59:59Z', '2026-03-09T04:00:00Z'], [1, 2]),
            ('2026-11-01T17:00:00+00:00', '2026-11-01',
             ['2026-11-01T03:59:59Z', '2026-11-01T04:00:00Z', '2026-11-02T04:59:59Z', '2026-11-02T05:00:00Z',
              '2026-11-01T05:30:00Z', '2026-11-01T06:30:00Z'], [1, 2, 4, 5]),
        ]
        for instant_text, local_day, timestamps, inside in cases:
            instant = datetime.fromisoformat(instant_text)
            class FrozenDateTime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return instant.astimezone(tz) if tz is not None else instant.replace(tzinfo=None)
            with self.subTest(day=local_day), self.database.connection() as connection:
                connection.execute('DELETE FROM tracking_events')
                connection.execute('DELETE FROM order_items')
                connection.execute('DELETE FROM orders')
                for index, timestamp in enumerate(timestamps):
                    row = original | {'id': f'zone-order-{index:02d}', 'idempotency_key': f'zone-order-key-{index:02d}',
                                      'created_at': timestamp, 'total': (index + 1) * 100}
                    connection.execute('INSERT INTO orders (' + ','.join(columns) + ') VALUES (' + ','.join('?' for _ in columns) + ')',
                                       tuple(row[column] for column in columns))
            with patch('app.admin.datetime', FrozenDateTime):
                report = self.ok(self.request(admin, 'GET', '/api/admin/dashboard?timezone_name=America%2FNew_York'))
            self.assertEqual(report['timezone'], 'America/New_York')
            self.assertEqual(report['summary']['today_orders'], len(inside))
            self.assertEqual(len(report['trend']), 7)
            self.assertEqual(report['trend'][-1]['day'], local_day)
            self.assertEqual(report['trend'][-1]['orders'], len(inside))
            self.assertEqual(report['trend'][-1]['revenue'], sum((index + 1) * 100 for index in inside))
            self.assertEqual(sum(day['orders'] for day in report['trend']), len(timestamps) - 1)


class WSGINotificationTests(_NotificationContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)

    def new_client(self):
        return Client(self.application)

    def request(self, client, method, path, payload=None, *, headers=None, csrf=True):
        headers = dict(headers or {})
        if not csrf:
            headers.setdefault('X-Requested-With', '')
        return client.request(method, path, payload, headers=headers)


@unittest.skipUnless(ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class FastAPINotificationTests(_NotificationContract, unittest.TestCase):
    def open_application(self):
        import httpx2
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        transport = self.enterContext(TestClient(self.application, raise_server_exceptions=False))
        class Browser:
            def __init__(self):
                self.cookies = httpx2.Cookies()

            def request(self, method, path, **kwargs):
                transport.cookies.clear()
                transport.cookies.update(self.cookies)
                response = transport.request(method, path, **kwargs)
                self.cookies = httpx2.Cookies(transport.cookies)
                return response
        self.browser_type = Browser

    def new_client(self):
        return self.browser_type()

    def request(self, client, method, path, payload=None, *, headers=None, csrf=True):
        headers = {'X-Requested-With': 'HeimaMall', **(headers or {})} if csrf else dict(headers or {})
        response = client.request(method, path, json=payload, headers=headers)
        return {'status': response.status_code, 'json': response.json(),
                'headers': response.headers.multi_items()}
