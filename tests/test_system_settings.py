"""Persistent public site settings and super-admin writes through both adapters."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime
import ast
import asyncio
import importlib.util
import inspect
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.database import Database
from app import system_settings as settings_module
from app.async_contract import SyncConnectionAdapter
from app.schemas import SystemSettingsInput
from app.server import MallApplication
from manage_admin import assign_admin
from tests.client import Client

ASGI_AVAILABLE = all(importlib.util.find_spec(name) for name in
    ('fastapi', 'httpx', 'sqlalchemy', 'aiomysql', 'aiosqlite', 'greenlet'))
PUBLIC = '/api/system/settings'
ADMIN = '/api/admin/system/settings'
DEFAULTS = {
    'site_name': '黑马商城', 'announcement': '给日常多一点灵感', 'catalog_page_size': 24,
    'footer_text': '学习演示项目 · 商品与支付仅用于演示', 'language': 'zh-CN',
    'version': 0, 'updated_at': None,
}
INPUT = {key: value for key, value in DEFAULTS.items() if key != 'updated_at'}


class _SystemSettingsContract:
    def setUp(self):
        if hasattr(settings_module, '_clear_cache'):
            settings_module._clear_cache()
            self.addCleanup(settings_module._clear_cache)
        self.enterContext(patch.dict(os.environ, {
            'COOKIE_SECURE': '0', 'TRUSTED_PROXY_NETWORKS': '',
            'AUTH_JWT_SECRET': '', 'SMS_GATEWAY_URL': '', 'SMS_GATEWAY_TOKEN': '',
            'WECHAT_APP_ID': '', 'WECHAT_APP_SECRET': '', 'WECHAT_REDIRECT_URI': '',
        }))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-settings-'))
        self.path = Path(directory) / 'settings.db'
        self.database = Database(self.path)
        self.actor_sequence = 0
        self.open_application()
        self.anonymous = self.new_client()

    def ok(self, response, status=200):
        self.assertEqual(response['status'], status, response)
        return response['json']

    def actor(self, role='super'):
        self.actor_sequence += 1
        credentials = {'name': f'配置测试{self.actor_sequence}',
                       'phone': f'139{self.actor_sequence:08d}', 'password': 'settings-test-password'}
        client = self.new_client()
        registered = self.ok(self.request(client, 'POST', '/api/auth/register', credentials), 201)
        if role != 'customer':
            with self.database.connection() as connection:
                assign_admin(connection, credentials['phone'],
                             store_id=2 if role == 'store' else None, super_admin=role == 'super')
            self.password_login(client, credentials)
        return client, registered['id'], credentials

    def password_login(self, client, credentials):
        captcha = self.ok(self.request(client, 'GET', '/api/auth/captcha'))
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                      (captcha['captcha_id'],)).fetchone()['code']
        self.ok(self.request(client, 'POST', '/api/admin/auth/login', {
            'phone': credentials['phone'], 'password': credentials['password'],
            'captcha_id': captcha['captcha_id'], 'captcha_code': code,
        }))

    def snapshot(self):
        with self.database.connection() as connection:
            return [tuple(row) for row in connection.execute('SELECT * FROM system_settings ORDER BY id')]

    @contextmanager
    def settings_queries(self, failure=None):
        """Count actual setting reads without bypassing either HTTP adapter."""
        classes = [SyncConnectionAdapter]
        if ASGI_AVAILABLE:
            from app.async_database import AsyncConnection
            classes.append(AsyncConnection)
        queries = []
        with ExitStack() as stack:
            for connection_type in classes:
                original = connection_type.execute
                async def execute(connection, sql, parameters=(), _original=original):
                    if 'FROM SYSTEM_SETTINGS' in sql.upper() and sql.lstrip().upper().startswith('SELECT'):
                        queries.append(sql)
                        if failure is not None:
                            raise failure
                    return await _original(connection, sql, parameters)
                stack.enter_context(patch.object(connection_type, 'execute', new=execute))
            yield queries

    def public(self):
        return self.ok(self.request(self.anonymous, 'GET', PUBLIC))

    def test_default_public_and_admin_reads_do_not_write_configuration(self):
        self.assertEqual(self.snapshot(), [])
        for _ in range(2):
            response = self.request(self.anonymous, 'GET', PUBLIC)
            self.assertEqual(self.ok(response), DEFAULTS)
            self.assertFalse(any(key.lower() == 'set-cookie' for key, _ in response['headers']))
        super_admin, _, _ = self.actor()
        self.assertEqual(self.ok(self.request(super_admin, 'GET', ADMIN)), DEFAULTS)
        self.assertEqual(self.snapshot(), [])

    def test_admin_permissions_and_public_read_only_projection(self):
        before = self.snapshot()
        for method in ('GET', 'PUT'):
            self.ok(self.request(self.anonymous, method, ADMIN, INPUT if method == 'PUT' else None), 401)
        for role in ('customer', 'store'):
            client, _, _ = self.actor(role)
            for method in ('GET', 'PUT'):
                with self.subTest(role=role, method=method):
                    self.ok(self.request(client, method, ADMIN, INPUT if method == 'PUT' else None), 403)
            self.assertEqual(self.ok(self.request(client, 'GET', PUBLIC)), DEFAULTS)
        self.assertEqual(self.snapshot(), before)
        self.assertIn(self.request(self.anonymous, 'PUT', PUBLIC, INPUT)['status'], {404, 405})
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(set(self.public()), set(DEFAULTS))

    def test_disabled_super_admin_cannot_read_or_overwrite_with_existing_cookie(self):
        client, user_id, _ = self.actor()
        saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT | {'site_name': '已保存设置'}))
        self.assertEqual(saved['version'], 1)
        with self.database.connection() as connection:
            connection.execute('UPDATE users SET is_active=0 WHERE id=?', (user_id,))
        before = self.snapshot()
        for method in ('GET', 'PUT'):
            self.ok(self.request(client, method, ADMIN,
                                 INPUT | {'version': 1} if method == 'PUT' else None), 403)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.public(), saved)

    def test_saved_values_are_trimmed_versioned_and_persist_after_restart(self):
        client, _, credentials = self.actor()
        payload = INPUT | {'site_name': '  新商城  ', 'announcement': '  今日公告  ',
                           'footer_text': '  新页脚  ', 'catalog_page_size': 36, 'language': 'en-US'}
        saved = self.ok(self.request(client, 'PUT', ADMIN, payload))
        self.assertEqual(saved, {**payload, 'site_name': '新商城', 'announcement': '今日公告',
                                 'footer_text': '新页脚', 'version': 1, 'updated_at': saved['updated_at']})
        self.assertIsInstance(saved['updated_at'], str)
        datetime.fromisoformat(saved['updated_at'].replace('Z', '+00:00'))
        self.assertEqual(self.public(), saved)
        self.assertEqual(set(saved), set(DEFAULTS))
        self.assertEqual(len(self.snapshot()), 1)
        self.open_application()
        self.anonymous = self.new_client()
        self.assertEqual(self.public(), saved)
        restarted_admin = self.new_client()
        self.password_login(restarted_admin, credentials)
        self.assertEqual(self.ok(self.request(restarted_admin, 'GET', ADMIN)), saved)
        updated = self.ok(self.request(restarted_admin, 'PUT', ADMIN, {
            key: value for key, value in saved.items() if key != 'updated_at'
        } | {'site_name': '第二版'}))
        self.assertEqual(updated['version'], 2)
        self.assertEqual(updated['site_name'], '第二版')
        self.assertEqual(updated['language'], 'en-US')

    def test_language_defaults_are_public_persisted_and_restricted_to_supported_locales(self):
        self.assertEqual(self.public()['language'], 'zh-CN')
        client, _, _ = self.actor()
        saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT | {'language': 'en-US'}))
        self.assertEqual(saved['language'], 'en-US')
        self.assertEqual(self.public()['language'], 'en-US')
        self.open_application()
        self.anonymous = self.new_client()
        self.assertEqual(self.public()['language'], 'en-US')
        before = self.snapshot()
        for language in ('en', 'zh', 'EN-US', '', None, 1, True, [], {}):
            with self.subTest(language=language):
                self.ok(self.request(client, 'PUT', ADMIN, INPUT | {'version': 1, 'language': language}), 422)
                self.assertEqual(self.snapshot(), before)

    def test_allowed_page_sizes_and_trimmed_text_boundaries(self):
        client, _, _ = self.actor()
        for version, page_size in enumerate((12, 24, 36, 48)):
            payload = INPUT | {'version': version, 'catalog_page_size': page_size,
                               'site_name': '  ' + '站' * 60 + '  ',
                               'announcement': '通' * 120, 'footer_text': '页' * 200}
            saved = self.ok(self.request(client, 'PUT', ADMIN, payload))
            self.assertEqual(saved['site_name'], '站' * 60)
            self.assertEqual(saved['catalog_page_size'], page_size)
            self.assertEqual(saved['version'], version + 1)
        saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT | {
            'version': 4, 'site_name': '一', 'announcement': '  ', 'footer_text': '  ',
        }))
        self.assertEqual((saved['announcement'], saved['footer_text']), ('', ''))

    def test_invalid_missing_extra_and_coercible_values_never_change_saved_state(self):
        client, _, _ = self.actor()
        saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT))
        valid = INPUT | {'version': 1}
        invalid = [valid | {key: value} for key, values in {
            'site_name': ('', '  ', '站' * 61, None, True, 42, [], {}),
            'announcement': ('通' * 121, None, True, 42, [], {}),
            'footer_text': ('页' * 201, None, False, 42, [], {}),
            'catalog_page_size': (True, False, 24.0, '24', None, 0, 13, 25, 60, [], {}),
            'language': ('en', 'zh', 'EN-US', '', None, 1, True, [], {}),
            'version': (True, False, 1.0, '1', None, -1, [], {}),
        }.items() for value in values]
        # language has a backward-compatible schema default, so omission is valid.
        invalid += [{key: value for key, value in valid.items() if key != missing}
                    for missing in valid if missing != 'language']
        invalid += [valid | {key: 'must-not-be-accepted'} for key in
                    ('extra', 'id', 'updated_at', 'updated_by', 'smtp_password')]
        before = self.snapshot()
        for index, payload in enumerate(invalid):
            with self.subTest(case=index, payload=payload):
                self.ok(self.request(client, 'PUT', ADMIN, payload), 422)
                self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.public(), saved)

    def test_stale_and_ahead_versions_return_conflict_without_overwriting(self):
        client, _, _ = self.actor()
        self.ok(self.request(client, 'PUT', ADMIN, INPUT | {'version': 1}), 409)
        self.assertEqual(self.snapshot(), [])
        saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT | {'site_name': '胜出的内容'}))
        before = self.snapshot()
        for stale in (0, 2, 2 ** 63 - 1, 10 ** 100):
            with self.subTest(version=stale):
                self.ok(self.request(client, 'PUT', ADMIN, INPUT | {
                    'version': stale, 'site_name': '不得覆盖',
                }), 409)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.public(), saved)

    def test_concurrent_first_and_existing_version_each_allow_one_winner(self):
        client, _, _ = self.actor()
        for version in (0, 1):
            barrier = threading.Barrier(2)
            payloads = [INPUT | {'version': version, 'site_name': f'并发{version}-{side}'}
                        for side in ('left', 'right')]
            def save(payload):
                barrier.wait(timeout=10)
                return self.concurrent_put(client, payload)
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(save, payloads))
            self.assertEqual(sorted(response['status'] for response in responses), [200, 409], responses)
            winner = next(response['json'] for response in responses if response['status'] == 200)
            self.assertEqual(winner['version'], version + 1)
            self.assertEqual(self.public(), winner)
            self.assertEqual(len(self.snapshot()), 1)

    def test_writes_require_csrf_marker_and_same_origin(self):
        client, _, _ = self.actor()
        before = self.snapshot()
        for marker, headers in ((False, {}), (False, {'X-Requested-With': 'other'}),
                                (True, {'Origin': 'https://evil.example'})):
            with self.subTest(marker=marker, headers=headers):
                self.ok(self.request(client, 'PUT', ADMIN, INPUT, headers=headers, csrf=marker), 403)
                self.assertEqual(self.snapshot(), before)
        saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT,
                                     headers={'Origin': 'http://testserver'}))
        self.assertEqual(saved['version'], 1)

    def test_missing_settings_table_only_publicly_falls_back_and_recovers_after_short_ttl(self):
        clock = [100.0]
        self.enterContext(patch.object(settings_module, 'monotonic', side_effect=lambda: clock[0]))
        client, _, _ = self.actor()
        with self.database.connection() as connection:
            connection.execute('DROP TABLE system_settings')
        with self.assertNoLogs(level='ERROR'):
            self.assertEqual(self.public(), DEFAULTS)
            self.assertEqual(self.public(), DEFAULTS)
        for method in ('GET', 'PUT'):
            result = self.request(client, method, ADMIN, INPUT if method == 'PUT' else None)
            detail = self.ok(result, 503)['detail']
            self.assertIn('系统设置', detail)
            self.assertRegex(detail, '初始化|升级')
        self.database.initialize()
        with self.database.connection() as connection:
            connection.execute('INSERT INTO system_settings '
                '(id,site_name,announcement,catalog_page_size,footer_text,version,updated_at) '
                'VALUES (1,?,?,?,?,?,?)', ('初始化后立即可读', '', 36, '', 1, '2026-12-01T00:00:00Z'))
        self.assertEqual(self.public(), DEFAULTS, 'Missing-table defaults use the same bounded public TTL')
        clock[0] += settings_module.CACHE_TTL_SECONDS + 0.01
        self.assertEqual(self.public()['site_name'], '初始化后立即可读')

    def test_unrelated_database_errors_and_malformed_schema_do_not_become_defaults(self):
        client, _, _ = self.actor()
        with self.settings_queries(sqlite3.OperationalError('database is locked')):
            for path in (PUBLIC, ADMIN):
                self.ok(self.request(client, 'GET', path), 503)
        with self.database.connection() as connection:
            connection.execute('ALTER TABLE system_settings RENAME TO settings_before_broken_upgrade')
            connection.execute('CREATE TABLE system_settings(id INTEGER PRIMARY KEY)')
        self.ok(self.request(self.anonymous, 'GET', PUBLIC), 503)
        self.ok(self.request(client, 'GET', ADMIN), 503)

    def test_public_cache_ttl_admin_reads_and_committed_save_invalidation(self):
        client, _, _ = self.actor()
        clock = [100.0]
        with patch.object(settings_module, 'monotonic', side_effect=lambda: clock[0]), self.settings_queries() as queries:
            self.assertEqual(self.public(), DEFAULTS)
            reads = len(queries)
            self.assertEqual(reads, 1)
            self.assertEqual(self.public(), DEFAULTS)
            self.assertEqual(len(queries), reads, 'A warm public read must not query the settings row')
            self.ok(self.request(client, 'GET', ADMIN))
            self.assertEqual(len(queries), reads + 1, 'Admin reads must bypass the public cache')
            clock[0] += settings_module.CACHE_TTL_SECONDS + 0.01
            self.public()
            self.assertEqual(len(queries), reads + 2, 'Expired public cache must read storage')
            saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT | {'site_name': '保存后立即更新'}))
            before_public = len(queries)
            self.assertEqual(self.public(), saved)
            self.assertEqual(len(queries), before_public + 1, 'Committed save must invalidate a warm default cache')
            self.ok(self.request(client, 'PUT', ADMIN, INPUT), 409)
            before_public = len(queries)
            self.assertEqual(self.public(), saved)
            self.assertEqual(len(queries), before_public, 'A rejected write must not evict a valid cached version')

    def test_public_cache_does_not_leak_between_databases_and_other_instances_see_saves(self):
        first_path = self.path
        first_client, _, _ = self.actor()
        first_anonymous = self.anonymous
        first_saved = self.ok(self.request(first_client, 'PUT', ADMIN, INPUT | {'site_name': '甲商城'}))
        self.assertEqual(self.public(), first_saved)
        self.open_application()  # A second live application over the same database.
        same_database_admin = self.new_client()
        self.password_login(same_database_admin, {'phone': '13900000001', 'password': 'settings-test-password'})
        second_saved = self.ok(self.request(same_database_admin, 'PUT', ADMIN,
            INPUT | {'site_name': '甲商城第二版', 'version': 1}))
        self.assertEqual(self.ok(self.request(first_anonymous, 'GET', PUBLIC)), second_saved)
        self.path = first_path.with_name('independent-settings.db')
        self.database = Database(self.path)
        self.open_application()
        self.anonymous = self.new_client()
        self.assertEqual(self.public(), DEFAULTS, 'An unrelated database must not inherit another site configuration')
        other_client, _, _ = self.actor()
        other_saved = self.ok(self.request(other_client, 'PUT', ADMIN, INPUT | {'site_name': '乙商城'}))
        self.assertEqual(self.public(), other_saved)
        self.assertEqual(self.ok(self.request(first_anonymous, 'GET', PUBLIC)), second_saved)

    def test_internal_audit_tracks_each_winning_admin_and_is_never_public_or_client_writable(self):
        first, first_id, _ = self.actor()
        second, second_id, _ = self.actor()
        for version, client, expected_id in ((0, first, first_id), (1, second, second_id)):
            saved = self.ok(self.request(client, 'PUT', ADMIN, INPUT | {
                'version': version, 'site_name': f'审计版本{version + 1}'}))
            with self.database.connection() as connection:
                row = dict(connection.execute('SELECT * FROM system_settings WHERE id=1').fetchone())
            self.assertEqual(row['updated_by'], expected_id)
            self.assertEqual(row['version'], version + 1)
            self.assertEqual(set(saved), set(DEFAULTS))
            self.assertEqual(set(self.public()), set(DEFAULTS))
            self.assertEqual(set(self.ok(self.request(client, 'GET', ADMIN))), set(DEFAULTS))
        before = self.snapshot()
        self.ok(self.request(first, 'PUT', ADMIN, INPUT | {'version': 2, 'updated_by': first_id}), 422)
        self.ok(self.request(first, 'PUT', ADMIN, INPUT), 409)
        self.assertEqual(self.snapshot(), before)

    def test_display_fields_reject_controls_and_format_characters_before_trimming(self):
        client, _, _ = self.actor()
        self.ok(self.request(client, 'PUT', ADMIN, INPUT))
        before = self.snapshot()
        controls = [0, 9, 10, 13, 31, 127, 133, 159, 173, 0x200B, 0x200C,
                    0x200D, 0x200E, 0x200F, 0x202A, 0x202E, 0x2060, 0x2066, 0x2069, 0xFEFF]
        for field in ('site_name', 'announcement', 'footer_text'):
            for code in controls:
                with self.subTest(field=field, code=hex(code)):
                    self.ok(self.request(client, 'PUT', ADMIN,
                        INPUT | {'version': 1, field: '前' + chr(code) + '后'}), 422)
            for value in ('\n名称', '名称\t', '\t'):
                with self.subTest(field=field, trimmed_control=value):
                    self.ok(self.request(client, 'PUT', ADMIN,
                        INPUT | {'version': 1, field: value}), 422)
        self.assertEqual(self.snapshot(), before)

    def test_display_limits_count_unicode_code_points_including_non_bmp_emoji(self):
        client, _, _ = self.actor()
        payload = INPUT | {'site_name': '😀' * 60, 'announcement': '😀' * 120, 'footer_text': '😀' * 200}
        saved = self.ok(self.request(client, 'PUT', ADMIN, payload))
        for field, maximum in (('site_name', 60), ('announcement', 120), ('footer_text', 200)):
            self.assertEqual(saved[field], '😀' * maximum)
            self.ok(self.request(client, 'PUT', ADMIN,
                payload | {'version': 1, field: '😀' * (maximum + 1)}), 422)
        composed = self.ok(self.request(client, 'PUT', ADMIN, INPUT | {'version': 1, 'site_name': 'e\u0301' * 30}))
        self.assertEqual(composed['site_name'], 'e\u0301' * 30)
        self.ok(self.request(client, 'PUT', ADMIN,
            INPUT | {'version': 2, 'site_name': 'e\u0301' * 31}), 422)


class WSGISystemSettingsTests(_SystemSettingsContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)

    def new_client(self):
        return Client(self.application)

    def request(self, client, method, path, payload=None, *, headers=None, csrf=True):
        headers = {**(headers or {})}
        if not csrf:
            headers.setdefault('X-Requested-With', '')
        return client.request(method, path, payload, headers=headers)

    def concurrent_put(self, client, payload):
        return self.request(client, 'PUT', ADMIN, payload)


@unittest.skipUnless(ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class FastAPISystemSettingsTests(_SystemSettingsContract, unittest.TestCase):
    def open_application(self):
        import httpx2
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.transport = self.enterContext(TestClient(self.application, raise_server_exceptions=False))
        transport = self.transport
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

    def concurrent_put(self, client, payload):
        # Build an explicit cookie header once per call; do not mutate a shared
        # cookie jar while two real HTTP requests race on the TestClient portal.
        response = self.transport.put(ADMIN, json=payload, headers={
            'X-Requested-With': 'HeimaMall',
            'Cookie': '; '.join(f'{key}={value}' for key, value in client.cookies.items()),
        })
        return {'status': response.status_code, 'json': response.json()}


class SystemSettingsInputValidationTests(unittest.TestCase):
    def test_invalid_language_types_raise_a_validation_error(self):
        for language in (None, 1, True, [], {}):
            with self.subTest(language=language), self.assertRaisesRegex(ValueError, '界面语言'):
                SystemSettingsInput(**(INPUT | {'language': language}))


class SystemSettingsStorageRegressionTests(unittest.TestCase):
    """Storage/cache races use real disposable SQLite rows and connections."""
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-settings-storage-'))
        self.path = Path(self.directory) / 'storage.db'
        self.database = Database(self.path)
        self.database.initialize()
        settings_module._clear_cache()
        self.addCleanup(settings_module._clear_cache)
        self.user = {'id': 81, 'role': 'admin', 'is_active': 1, 'is_super_admin': 1}

    def test_reordering_default_dictionary_cannot_reorder_written_columns(self):
        tree = ast.parse(inspect.getsource(settings_module))
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == 'DEFAULT_SETTINGS'
                                  for target in node.targets))
        self.assertIsInstance(assignment.value, ast.Dict)
        assignment.value.keys.reverse()
        assignment.value.values.reverse()
        namespace = {'__name__': 'app._reordered_system_settings_regression'}
        exec(compile(ast.fix_missing_locations(tree), str(Path(settings_module.__file__)), 'exec'), namespace)
        expected = INPUT | {'site_name': '字段顺序独立', 'announcement': '公告不能交换',
                            'catalog_page_size': 48, 'footer_text': '页脚不能交换'}
        with self.database.connection() as raw:
            connection = SyncConnectionAdapter(raw, self.path)
            first = asyncio.run(namespace['update_system_settings'](SystemSettingsInput(**expected), self.user, connection))
            second = asyncio.run(namespace['update_system_settings'](
                SystemSettingsInput(**(expected | {'version': 1, 'site_name': '第二版顺序独立'})), self.user, connection))
            stored = dict(raw.execute('SELECT * FROM system_settings WHERE id=1').fetchone())
        self.assertEqual({field: first[field] for field in expected if field != 'version'},
                         {field: expected[field] for field in expected if field != 'version'})
        self.assertEqual(second['site_name'], '第二版顺序独立')
        self.assertEqual((stored['announcement'], stored['catalog_page_size'], stored['footer_text'],
                          stored['version'], stored['updated_by']),
                         ('公告不能交换', 48, '页脚不能交换', 2, self.user['id']))

    def test_cached_responses_are_copies_and_replaced_sqlite_files_have_new_identity(self):
        with self.database.connection() as raw:
            connection = SyncConnectionAdapter(raw, self.path)
            saved = asyncio.run(settings_module.update_system_settings(
                SystemSettingsInput(**(INPUT | {'site_name': '原文件设置'})), self.user, connection))
            cached = asyncio.run(settings_module.system_settings(connection))
            cached['site_name'] = '调用者不得污染缓存'
            self.assertEqual(asyncio.run(settings_module.system_settings(connection)), saved)
        os.replace(self.path, self.path.with_suffix('.old'))
        self.database.initialize()
        with self.database.connection() as raw:
            self.assertEqual(asyncio.run(settings_module.system_settings(SyncConnectionAdapter(raw, self.path))), DEFAULTS)

    def test_inflight_old_public_read_cannot_refill_cache_after_a_committed_save(self):
        async def scenario():
            with self.database.connection() as writer_raw, self.database.connection() as reader_raw:
                writer = SyncConnectionAdapter(writer_raw, self.path)
                await settings_module.update_system_settings(SystemSettingsInput(**INPUT), self.user, writer)
                started, release = asyncio.Event(), asyncio.Event()
                class CapturedResult:
                    def __init__(self, row): self.row = row
                    def fetchone(self): return self.row
                class DelayedRead(SyncConnectionAdapter):
                    async def execute(inner, sql, parameters=()):
                        result = await super().execute(sql, parameters)
                        rows = result.fetchall()
                        snapshot = CapturedResult(rows[0] if rows else None)
                        started.set()
                        await release.wait()
                        return snapshot
                pending = asyncio.create_task(settings_module.system_settings(DelayedRead(reader_raw, self.path)))
                await asyncio.wait_for(started.wait(), 2)
                try:
                    saved = await settings_module.update_system_settings(
                        SystemSettingsInput(**(INPUT | {'version': 1, 'site_name': '新版本不得被旧缓存覆盖'})), self.user, writer)
                finally:
                    release.set()
                old = await asyncio.wait_for(pending, 2)
                self.assertEqual(old['version'], 1)
                self.assertEqual(await settings_module.system_settings(writer), saved)
                self.assertEqual(await settings_module.system_settings(writer), saved)
        asyncio.run(scenario())

    def test_failed_commit_rolls_back_audit_and_preserves_the_existing_public_cache(self):
        async def scenario():
            with self.database.connection() as raw:
                writer = SyncConnectionAdapter(raw, self.path)
                saved = await settings_module.update_system_settings(SystemSettingsInput(**INPUT), self.user, writer)
                self.assertEqual(await settings_module.system_settings(writer), saved)
                class FailedCommit(SyncConnectionAdapter):
                    async def commit(inner):
                        raise sqlite3.OperationalError('injected commit failure')
                with self.assertRaisesRegex(sqlite3.OperationalError, 'injected commit failure'):
                    await settings_module.update_system_settings(SystemSettingsInput(**(
                        INPUT | {'version': 1, 'site_name': '必须回滚'})),
                        self.user | {'id': 82}, FailedCommit(raw, self.path))
                stored = dict(raw.execute('SELECT * FROM system_settings WHERE id=1').fetchone())
                self.assertEqual((stored['site_name'], stored['version'], stored['updated_by']),
                                 (DEFAULTS['site_name'], 1, self.user['id']))
                with patch.object(writer, 'execute', side_effect=AssertionError('Rollback must retain the warm public cache')):
                    self.assertEqual(await settings_module.system_settings(writer), saved)
        asyncio.run(scenario())

    def test_missing_table_detection_is_specific_even_through_normalized_driver_causes(self):
        from app.errors import MallError
        class FailingConnection:
            def __init__(self, error): self.error = error
            async def execute(inner, sql, parameters=()): raise inner.error
        def wrapped_mysql(code, message):
            driver_error = Exception(code, message)
            sqlalchemy_error = Exception('driver wrapper')
            sqlalchemy_error.orig = driver_error
            error = sqlite3.OperationalError('异步数据库暂时不可用')
            error.__cause__ = sqlalchemy_error
            return error
        for error in (sqlite3.OperationalError('no such table: system_settings'),
                      sqlite3.OperationalError('no such table: main.system_settings'),
                      wrapped_mysql(1146, "Table 'heima_temp.system_settings' doesn't exist")):
            with self.subTest(missing=str(error)):
                self.assertEqual(asyncio.run(settings_module.system_settings(FailingConnection(error))), DEFAULTS)
                with self.assertRaises(MallError) as raised:
                    asyncio.run(settings_module.admin_system_settings(self.user, FailingConnection(error)))
                self.assertEqual(raised.exception.status_code, 503)
                self.assertIn('初始化', raised.exception.detail)
        for error in (sqlite3.OperationalError('no such column: site_name'),
                      sqlite3.OperationalError('no such table: system_settings_backup'),
                      sqlite3.OperationalError('database is locked'),
                      wrapped_mysql(1146, "Table 'heima_temp.users' doesn't exist"),
                      wrapped_mysql(1142, "SELECT command denied for table 'system_settings'")):
            with self.subTest(unrelated=str(error)):
                with self.assertRaises(type(error)) as raised:
                    asyncio.run(settings_module.system_settings(FailingConnection(error)))
                self.assertIs(raised.exception, error)


if __name__ == '__main__':
    unittest.main()
