"""Verify dialect, result shape, transaction contract and migration rollback."""
from decimal import Decimal
from datetime import date
from concurrent.futures import ThreadPoolExecutor
import asyncio
import importlib.util
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.async_contract import SyncConnectionAdapter
from app.database import Database, transaction
from app.features import page_data
from app.mysql import MySQLConnection, MySQLDatabase, Result, translate_sql
from app import system_settings
from app.errors import MallError
from app.schemas import SystemSettingsInput
from scripts.migrate_sqlite_to_mysql import TABLES, copy_snapshot
from app.config import load_environment
from app.server import MallApplication
from tests.client import Client


class MySQLContractTests(unittest.TestCase):
    def test_executemany_uses_driver_batch_and_preserves_result_metadata(self):
        calls = []

        class Cursor:
            rowcount = 3
            lastrowid = 41
            description = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def executemany(self, sql, parameters):
                calls.append((sql, parameters))

        class Driver:
            class IntegrityError(Exception):
                pass

            class MySQLError(Exception):
                pass

        raw = SimpleNamespace(cursor=lambda: Cursor())
        connection = MySQLConnection(raw, Driver)
        result = connection.executemany('INSERT INTO products(name) VALUES (?)', [('one',), ('two',), ('three',)])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], [('one',), ('two',), ('three',)])
        self.assertEqual((result.rowcount, result.lastrowid), (3, 41))

    def test_executemany_maps_integrity_errors_to_sqlite_contract(self):
        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def executemany(self, sql, parameters):
                raise Driver.IntegrityError('duplicate')

        class Driver:
            class IntegrityError(Exception):
                pass

            class MySQLError(Exception):
                pass

        connection = MySQLConnection(SimpleNamespace(cursor=lambda: Cursor()), Driver)
        with self.assertRaisesRegex(sqlite3.IntegrityError, '约束冲突'):
            connection.executemany('INSERT INTO products(name) VALUES (?)', [('same',), ('same',)])

    def test_paginated_count_uses_a_mysql_compatible_derived_table(self):
        with sqlite3.connect(':memory:') as raw:
            raw.row_factory = sqlite3.Row
            raw.execute('CREATE TABLE discussions(id INTEGER, product_id INTEGER, is_visible INTEGER)')
            raw.executemany('INSERT INTO discussions VALUES (?,?,?)',
                            [(1,1,1),(2,1,1),(3,1,1),(4,1,0),(5,2,1)])
            connection = SyncConnectionAdapter(raw)
            with patch.object(connection, 'execute', AsyncMock(wraps=connection.execute)) as execute:
                result = asyncio.run(page_data(connection,
                    'SELECT id FROM discussions WHERE product_id=? AND is_visible=1 ORDER BY id DESC',
                    (1,), page=2, page_size=2))
            count_sql, parameters = execute.call_args_list[0].args
            # MySQL error 1248: every derived table must have its own alias.
            self.assertRegex(translate_sql(count_sql), r'\)\s+(?:AS\s+)?[A-Za-z_]\w*\s*$')
            self.assertEqual(parameters, (1,))
            self.assertEqual(result, {'items':[{'id':1}], 'total':3, 'page':2, 'page_size':2})

    def test_local_environment_preserves_exported_values_and_literal_passwords(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'.env'
            path.write_text("MYSQL_HOST=127.0.0.1\nMYSQL_PASSWORD='literal#value$not-expanded'\n")
            with patch.dict(os.environ, {'MYSQL_HOST':'exported-host'}, clear=True):
                load_environment(path)
                self.assertEqual(os.environ['MYSQL_HOST'], 'exported-host')
                self.assertEqual(os.environ['MYSQL_PASSWORD'], 'literal#value$not-expanded')

    def test_parameter_translation_preserves_literals_and_percent(self):
        sql = "SELECT '?' AS literal, name FROM products WHERE name LIKE ? AND subtitle='100%'"
        self.assertEqual(translate_sql(sql) % ("'耳机%'",), "SELECT '?' AS literal, name FROM products WHERE name LIKE '耳机%' AND subtitle='100%'")

    def test_upsert_timestamp_date_and_scalar_max_translation(self):
        sql = "INSERT INTO reviews VALUES (?) ON CONFLICT(user_id,product_id) DO UPDATE SET rating=excluded.rating,updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')"
        translated = translate_sql(sql) % (5,)
        self.assertIn('ON DUPLICATE KEY UPDATE rating=VALUES(rating)', translated)
        self.assertIn("DATE_FORMAT(UTC_TIMESTAMP(), '%Y-%m-%dT%H:%i:%sZ')", translated)
        self.assertIn('GREATEST(0,sales-2)', translate_sql('UPDATE products SET sales=MAX(0,sales-?)') % (2,))
        self.assertIn('MAX(id)', translate_sql('SELECT MAX(id) FROM products') % ())
        self.assertIn('INTERVAL 8 HOUR', translate_sql("SELECT date(created_at,'+8 hours') FROM orders") % ())
        self.assertIn('created_seq DESC', translate_sql('SELECT id FROM orders ORDER BY rowid DESC') % ())

    def test_result_rows_support_mapping_index_and_json_numeric_types(self):
        class Cursor:
            rowcount, lastrowid, description = 1, 4, ['a']
            def fetchall(self):
                return [{'total': Decimal('100'), 'rating': Decimal('4.5'), 'day': date(2026,11,17)}]
        result = Result(Cursor())
        row = result.fetchone()
        self.assertEqual((row[0], row['rating'], dict(row)), (100, 4.5, {'total': 100, 'rating': 4.5, 'day': '2026-11-17'}))
        self.assertIsNone(result.fetchone())

    def test_mysql_default_and_explicit_sqlite_fixture_selection(self):
        with patch.dict(os.environ, {'DATABASE_BACKEND': 'mysql'}):
            self.assertIsInstance(Database(), MySQLDatabase)
            self.assertEqual(Database(Path('/tmp/explicit-test.db')).backend, 'sqlite')
        with patch.dict(os.environ, {'DATABASE_BACKEND': 'invalid'}):
            with self.assertRaises(ValueError):
                Database()

    def test_mysql_database_name_validation_rejects_sql_fragments(self):
        with patch.dict(os.environ, {'MYSQL_DATABASE': 'mall`; DROP DATABASE mysql'}):
            with self.assertRaises(ValueError):
                MySQLDatabase()

    def test_mysql_transaction_rollback_preserves_original_failure(self):
        class Connection:
            def __init__(self): self.calls = []
            def begin_transaction(self): self.calls.append('MYSQL BEGIN + INNODB LOCK')
            def execute(self, sql): self.calls.append(sql)
        c = Connection()
        with self.assertRaisesRegex(ValueError, 'injected'), transaction(c):
            raise ValueError('injected')
        self.assertEqual(c.calls, ['MYSQL BEGIN + INNODB LOCK', 'ROLLBACK'])

    def test_migration_refuses_nonempty_target_and_copies_an_empty_target(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path, target_path = Path(directory)/'source.db', Path(directory)/'target.db'
            client = Client(MallApplication(source_path))
            self.assertEqual(client.post('/api/auth/register', {'name':'迁移测试','phone':'13900000001','password':'migration-test-only'})['status'], 201)
            self.assertEqual(client.post('/api/cart', {'product_id':1})['status'], 200)
            response = client.post('/api/orders', {'recipient':'迁移测试','phone':'13900000001','address':'迁移测试独立地址','idempotency_key':'migration-test-order-0001'})
            self.assertEqual(response['status'], 201)
            order_id = response['json']['id']
            self.assertEqual(client.post(f'/api/orders/{order_id}/pay')['status'], 200)
            expected_order = client.get(f'/api/orders/{order_id}')['json']
            with Database(source_path).connection() as connection:
                connection.execute('INSERT INTO system_settings(id,site_name,announcement,catalog_page_size,footer_text,language,version,updated_at) '
                    'VALUES (1,?,?,?,?,?,?,?)', ('迁移后的商城', '自定义公告', 36, '自定义页脚', 'en-US', 7, '2026-12-01T01:02:03Z'))
                connection.execute('UPDATE system_settings SET updated_by=73 WHERE id=1')
            expected_settings = client.get('/api/system/settings')['json']
            Database(target_path).initialize()
            with sqlite3.connect(source_path) as source, Database(target_path).connection() as target:
                with self.assertRaisesRegex(ValueError, '已有业务数据'):
                    copy_snapshot(source, target)
                with transaction(target):
                    for table in reversed(TABLES):
                        target.execute(f'DELETE FROM `{table}`')
                counts = copy_snapshot(source, target)
                self.assertEqual(counts['products'], 20)
                self.assertEqual(counts['stores'], 7)
                self.assertEqual(counts['order_items'], 1)
                self.assertEqual(counts['system_settings'], 1)
                self.assertEqual(target.execute('SELECT updated_by FROM system_settings WHERE id=1').fetchone()[0], 73)
                self.assertFalse(target.execute('PRAGMA foreign_key_check').fetchall())
            restored = Client(MallApplication(target_path))
            restored.cookies = dict(client.cookies)
            self.assertEqual(restored.get('/api/auth/me')['status'], 200)
            self.assertEqual(restored.get(f'/api/orders/{order_id}')['json'], expected_order)
            self.assertEqual(restored.get('/api/system/settings')['json'], expected_settings)

    def test_migration_refuses_a_target_containing_only_site_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path, target_path = Path(directory)/'source.db', Path(directory)/'target.db'
            Database(source_path).initialize()
            Database(target_path).initialize()
            with sqlite3.connect(source_path) as source, Database(target_path).connection() as target:
                with transaction(target):
                    for table in reversed(TABLES):
                        target.execute(f'DELETE FROM `{table}`')
                    target.execute('INSERT INTO system_settings(id,site_name,announcement,catalog_page_size,footer_text,version,updated_at) '
                        'VALUES (1,?,?,?,?,?,?)', ('已有配置', '', 24, '', 2, '2026-12-01T00:00:00Z'))
                with self.assertRaisesRegex(ValueError, '已有业务数据'):
                    copy_snapshot(source, target)
                self.assertEqual(target.execute('SELECT site_name,version FROM system_settings').fetchone()['site_name'], '已有配置')
                self.assertEqual(target.execute('SELECT COUNT(*) FROM products').fetchone()[0], 0)

    def test_migration_of_an_older_source_without_settings_keeps_default_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path, target_path = Path(directory)/'source.db', Path(directory)/'target.db'
            Database(source_path).initialize()
            Database(target_path).initialize()
            with Database(source_path).connection() as source:
                source.execute('DROP TABLE system_settings')
            with sqlite3.connect(source_path) as source, Database(target_path).connection() as target:
                with transaction(target):
                    for table in reversed(TABLES):
                        target.execute(f'DELETE FROM `{table}`')
                counts = copy_snapshot(source, target)
                self.assertEqual(counts['system_settings'], 0)
                self.assertEqual(counts['products'], 20)
                self.assertEqual(target.execute('SELECT COUNT(*) FROM system_settings').fetchone()[0], 0)
                self.assertEqual(source.execute('PRAGMA table_info(system_settings)').fetchall(), [])
            restored = Client(MallApplication(target_path))
            settings = restored.get('/api/system/settings')['json']
            self.assertEqual((settings['site_name'], settings['catalog_page_size'], settings['version'], settings['updated_at']),
                             ('黑马商城', 24, 0, None))

    def test_sqlite_upgrade_preserves_legacy_settings_and_adds_locale_and_audit_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / 'legacy-settings.db')
            database.initialize()
            with database.connection() as connection:
                connection.execute('ALTER TABLE system_settings DROP COLUMN updated_by')
                connection.execute('ALTER TABLE system_settings DROP COLUMN language')
                connection.execute('INSERT INTO system_settings '
                    '(id,site_name,announcement,catalog_page_size,footer_text,version,updated_at) '
                    'VALUES (1,?,?,?,?,?,?)', ('旧配置须保留', '旧公告', 48, '旧页脚', 17, '2026-11-30T12:34:56Z'))
                before = dict(connection.execute('SELECT * FROM system_settings WHERE id=1').fetchone())
            database.initialize()
            database.initialize()  # Upgrade remains idempotent.
            with database.connection() as connection:
                after = dict(connection.execute('SELECT * FROM system_settings WHERE id=1').fetchone())
            self.assertEqual(after, before | {'language': 'zh-CN', 'updated_by': 0})

    def test_migration_of_legacy_settings_without_locale_or_audit_keeps_source_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            source_path, target_path = Path(directory) / 'legacy.db', Path(directory) / 'target.db'
            Database(source_path).initialize()
            Database(target_path).initialize()
            with Database(source_path).connection() as connection:
                connection.execute('ALTER TABLE system_settings DROP COLUMN updated_by')
                connection.execute('ALTER TABLE system_settings DROP COLUMN language')
                connection.execute('INSERT INTO system_settings '
                    '(id,site_name,announcement,catalog_page_size,footer_text,version,updated_at) '
                    'VALUES (1,?,?,?,?,?,?)', ('迁移旧设置', '保留公告', 36, '保留页脚', 9, '2026-11-30T00:00:00Z'))
            before = source_path.read_bytes()
            with sqlite3.connect(source_path) as source, Database(target_path).connection() as target:
                with transaction(target):
                    for table in reversed(TABLES):
                        target.execute(f'DELETE FROM {table}')
                counts = copy_snapshot(source, target)
                self.assertEqual(counts['system_settings'], 1)
                restored = dict(target.execute('SELECT * FROM system_settings WHERE id=1').fetchone())
                self.assertEqual((restored['site_name'], restored['version'], restored['language'], restored['updated_by']),
                                 ('迁移旧设置', 9, 'zh-CN', 0))
                columns = [column[1] for column in source.execute('PRAGMA table_info(system_settings)')]
                self.assertNotIn('updated_by', columns)
                self.assertNotIn('language', columns)
            self.assertEqual(source_path.read_bytes(), before, 'Migration must not upgrade or mutate the source backup')

    def test_mysql_settings_upgrade_adds_locale_and_audit_and_widens_short_varchar(self):
        from app.mysql import system_settings_migrations
        old = [{'column_name': 'updated_at', 'data_type': 'varchar', 'maximum_length': 20}]
        statements = system_settings_migrations(old)
        self.assertTrue(any('ADD' in sql.upper() and 'UPDATED_BY' in sql.upper()
                            and 'BIGINT' in sql.upper() and 'DEFAULT 0' in sql.upper() for sql in statements), statements)
        self.assertTrue(any('ADD' in sql.upper() and 'LANGUAGE' in sql.upper()
                            and "DEFAULT 'ZH-CN'" in sql.upper() for sql in statements), statements)
        self.assertTrue(any('UPDATED_AT' in sql.upper() and 'VARCHAR(32)' in sql.upper() for sql in statements), statements)
        for kind, length in (('varchar', 32), ('varchar', 64), ('datetime', None)):
            current = [{'column_name': 'language', 'data_type': 'varchar', 'maximum_length': 10},
                       {'column_name': 'updated_by', 'data_type': 'bigint', 'maximum_length': None},
                       {'column_name': 'updated_at', 'data_type': kind, 'maximum_length': length}]
            self.assertEqual(system_settings_migrations(current), [], 'Existing wider/native timestamps must not be shrunk')

    @unittest.skipUnless(importlib.util.find_spec('pymysql'), 'PyMySQL is not installed')
    def test_mysql_transaction_status_bypasses_public_cache_without_caching_uncommitted_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'identity-only'
            path.write_text('identity')
            raw = SimpleNamespace(server_status=2)  # AUTOCOMMIT, no active transaction.
            connection = MySQLConnection(raw, None)
            adapter = SyncConnectionAdapter(connection, path)
            current = [dict(system_settings.DEFAULT_SETTINGS)]
            reads = []
            def execute(sql, parameters=()):
                reads.append(sql)
                return SimpleNamespace(fetchone=lambda: current[0])
            system_settings._clear_cache()
            self.addCleanup(system_settings._clear_cache)
            with patch.object(connection, 'execute', side_effect=execute):
                original = asyncio.run(system_settings.system_settings(adapter))
                self.assertFalse(connection.in_transaction)
                raw.server_status = 3  # IN_TRANS | AUTOCOMMIT.
                self.assertTrue(connection.in_transaction)
                current[0] = current[0] | {'site_name': '事务中尚未提交', 'version': 1}
                self.assertEqual(asyncio.run(system_settings.system_settings(adapter))['site_name'], '事务中尚未提交')
                self.assertEqual(len(reads), 2, 'Active MySQL transactions must bypass a warm public cache')
                raw.server_status = 2
                self.assertEqual(asyncio.run(system_settings.system_settings(adapter)), original,
                                 'An uncommitted transaction read must never poison the public cache')
                self.assertEqual(len(reads), 2)


MYSQL_SETTINGS_ENABLED = os.getenv('MYSQL_SETTINGS_TESTS') == '1' or os.getenv('MYSQL_TESTS') == '1'


@unittest.skipUnless(MYSQL_SETTINGS_ENABLED,
                     '设置MYSQL_SETTINGS_TESTS=1，在随机临时MySQL专库验证系统设置并发与升级')
class MySQLSystemSettingsIntegrationTests(unittest.TestCase):
    """All DDL/DML is confined to a random schema, never MYSQL_DATABASE from .env."""
    def setUp(self):
        load_environment()
        self.name = 'heima_settings_test_' + secrets.token_hex(12)
        self.enterContext(patch.dict(os.environ, {
            'DATABASE_BACKEND': 'mysql', 'MYSQL_DATABASE': self.name,
            'MYSQL_INITIALIZE_SCHEMA': '1', 'REDIS_URL': '', 'ELASTICSEARCH_URL': '',
            'RABBITMQ_URL': '', 'OSS_ENDPOINT': '', 'PHOTO_SEARCH_API_KEY': '',
        }))
        self.database = MySQLDatabase()
        self.assertEqual(self.database.name, self.name)
        self.addCleanup(self.drop_temporary_schema)
        self.database.initialize(seed=False, create_schema=True)
        self.users = []
        with self.database.connection() as connection:
            for index in range(2):
                result = connection.execute('INSERT INTO users(phone,name,password_hash,role,is_super_admin) VALUES (?,?,?,?,?)',
                    (f'1390000880{index}', f'独立并发管理员{index}', 'not-used-by-direct-storage-contract', 'admin', 1))
                self.users.append({'id': result.lastrowid, 'role': 'admin', 'is_active': 1, 'is_super_admin': 1})
        system_settings._clear_cache()
        self.addCleanup(system_settings._clear_cache)

    def drop_temporary_schema(self):
        if self.database.name != self.name or not self.name.startswith('heima_settings_test_'):
            raise AssertionError('Refusing to clean any schema other than this fixture random database')
        with self.database.connection(include_database=False) as connection:
            connection.execute(f'DROP DATABASE IF EXISTS {self.name}')

    def payload(self, version, side):
        return SystemSettingsInput(site_name=f'MySQL并发{version}-{side}', announcement='独立临时库',
                                   catalog_page_size=36, footer_text='不访问实际商城数据', version=version)

    def assert_round(self, version, results, connection_ids):
        self.assertEqual(len(set(connection_ids)), 2, 'Both contenders must use different physical MySQL connections')
        self.assertEqual(sorted(result['status'] for result in results), [200, 409], results)
        winner = next(result for result in results if result['status'] == 200)
        self.assertEqual(winner['saved']['version'], version + 1)
        with self.database.connection() as connection:
            rows = connection.execute('SELECT * FROM system_settings').fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['site_name'], rows[0]['version'], rows[0]['updated_by']),
                         (winner['saved']['site_name'], version + 1, winner['actor']))
        self.assertEqual(set(winner['saved']), set(system_settings.PUBLIC_FIELDS))

    def test_sync_two_connections_compete_on_initial_and_existing_settings_versions(self):
        for version in (0, 1):
            barrier = threading.Barrier(2)
            def save(side):
                with self.database.connection() as raw:
                    connection_id = raw.execute('SELECT CONNECTION_ID() AS id').fetchone()['id']
                    barrier.wait(timeout=10)
                    try:
                        saved = asyncio.run(system_settings.update_system_settings(
                            self.payload(version, side), self.users[side], SyncConnectionAdapter(raw, self.database.path)))
                        return {'status': 200, 'saved': saved, 'actor': self.users[side]['id'], 'connection': connection_id}
                    except MallError as error:
                        return {'status': error.status_code, 'detail': error.detail, 'connection': connection_id}
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(save, range(2)))
            self.assert_round(version, results, [result['connection'] for result in results])

    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'aiomysql', 'greenlet')),
                         'Async MySQL dependencies are not installed')
    def test_async_two_connections_compete_on_initial_and_existing_settings_versions(self):
        from sqlalchemy.ext.asyncio import AsyncSession
        from app.async_database import AsyncConnection, AsyncDatabase
        async def scenario():
            database = AsyncDatabase()
            try:
                for version in (0, 1):
                    barrier = asyncio.Barrier(2)
                    async def save(side):
                        # Keep each physical connection checked out across the
                        # preflight query, barrier, and save. A normal pooled
                        # session releases its connection on each auto-commit.
                        async with database.engine.connect() as physical:
                            async with AsyncSession(bind=physical, expire_on_commit=False) as session:
                                connection = AsyncConnection(session, database.backend, database.path)
                                connection_id = (await connection.execute('SELECT CONNECTION_ID() AS id')).fetchone()['id']
                                await asyncio.wait_for(barrier.wait(), 10)
                                try:
                                    saved = await system_settings.update_system_settings(self.payload(version, side), self.users[side], connection)
                                    result = {'status': 200, 'saved': saved, 'actor': self.users[side]['id'], 'connection': connection_id}
                                except MallError as error:
                                    result = {'status': error.status_code, 'detail': error.detail, 'connection': connection_id}
                                actual_id = (await connection.execute('SELECT CONNECTION_ID() AS id')).fetchone()['id']
                                self.assertEqual(actual_id, connection_id)
                                return result
                    results = await asyncio.wait_for(asyncio.gather(save(0), save(1)), 30)
                    self.assert_round(version, results, [result['connection'] for result in results])
            finally:
                await database.close()
        asyncio.run(scenario())

    def test_sync_and_async_initializers_upgrade_legacy_settings_without_losing_rows(self):
        async_available = all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'aiomysql', 'greenlet'))
        for adapter in ('sync', 'async') if async_available else ('sync',):
            with self.subTest(adapter=adapter), self.database.connection() as connection:
                connection.execute('DELETE FROM system_settings')
                connection.execute('ALTER TABLE system_settings DROP COLUMN updated_by')
                checks = connection.execute(
                    'SELECT tc.CONSTRAINT_NAME AS name FROM information_schema.TABLE_CONSTRAINTS tc '
                    'JOIN information_schema.CHECK_CONSTRAINTS cc ON cc.CONSTRAINT_SCHEMA=tc.CONSTRAINT_SCHEMA '
                    'AND cc.CONSTRAINT_NAME=tc.CONSTRAINT_NAME WHERE tc.TABLE_SCHEMA=? AND tc.TABLE_NAME=? '
                    "AND tc.CONSTRAINT_TYPE='CHECK' AND cc.CHECK_CLAUSE LIKE '%language%'",
                    (self.name, 'system_settings')).fetchall()
                for check in checks:
                    name = check['name'].replace('`', '``')
                    connection.execute(f'ALTER TABLE system_settings DROP CHECK `{name}`')
                connection.execute('ALTER TABLE system_settings DROP COLUMN language')
                connection.execute('ALTER TABLE system_settings MODIFY updated_at VARCHAR(20) NOT NULL')
                connection.execute('INSERT INTO system_settings '
                    '(id,site_name,announcement,catalog_page_size,footer_text,version,updated_at) '
                    'VALUES (1,?,?,?,?,?,?)', ('真实MySQL旧行', '保留', 48, '不覆盖', 23, '2026-11-30T01:02:03Z'))
                if adapter == 'sync':
                    self.database.initialize(seed=False, create_schema=True)
                else:
                    from app.async_database import AsyncDatabase
                    async def upgrade():
                        database = AsyncDatabase()
                        try: await database.initialize()
                        finally: await database.close()
                    asyncio.run(upgrade())
                row = connection.execute('SELECT * FROM system_settings WHERE id=1').fetchone()
                self.assertEqual((row['site_name'], row['version'], row['language'], row['updated_by']),
                                 ('真实MySQL旧行', 23, 'zh-CN', 0))
                length = connection.execute('SELECT CHARACTER_MAXIMUM_LENGTH AS length FROM information_schema.COLUMNS '
                    'WHERE TABLE_SCHEMA=? AND TABLE_NAME=? AND COLUMN_NAME=?', (self.name, 'system_settings', 'updated_at')).fetchone()['length']
                self.assertGreaterEqual(length, 32)


if __name__ == '__main__':
    unittest.main()
