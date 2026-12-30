"""No real database, environment files, object store or production media are used."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import backup_recovery as backup

SOURCE_UUID = '11111111-1111-1111-1111-111111111111'
TARGET_UUID = '22222222-2222-2222-2222-222222222222'
SYNTHETIC_PASSWORD = 'synthetic-only-client-password'


class BackupRecoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='heima-backup-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.media = self.root / 'uploads'
        self.media.mkdir()
        (self.media / 'synthetic.jpg').write_bytes(b'not-a-real-user-image')
        self.destination = self.root / 'backups'
        self.source = SimpleNamespace(host='127.0.0.1', port=3306, name='synthetic_shop',
                                      user='synthetic_reader', password=SYNTHETIC_PASSWORD, socket=None)
        self.target = SimpleNamespace(host='127.0.0.1', port=33307, name='heima_restore_unit_test',
                                      user='synthetic_restore', password=SYNTHETIC_PASSWORD, socket=None)
        self.identity = SOURCE_UUID
        self.scheduler = 'OFF'
        self.tables = str(len(backup.REQUIRED_TABLES))
        self.violations = '0'
        self.nontransactional = '0'
        self.business_databases = '0'
        self.fail_dump = self.existing_database = False
        self.commands = []
        self.option_paths = []
        self.enterContext(patch.dict(os.environ, {'OSS_ENDPOINT': '', 'OSS_ACCESS_KEY': '',
            'OSS_SECRET_KEY': '', 'MYSQL_PASSWORD': SYNTHETIC_PASSWORD,
            'RESTORE_MYSQL_PASSWORD': SYNTHETIC_PASSWORD, 'MYSQL_PWD': SYNTHETIC_PASSWORD}))
        self.enterContext(patch.object(backup, 'load_environment', side_effect=AssertionError('Do not load real .env')))
        self.enterContext(patch('app.mysql.MySQLDatabase.connect', side_effect=AssertionError('Real database forbidden')))
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('Network forbidden')))
        self.process = self.enterContext(patch.object(backup.subprocess, 'run', side_effect=self.client))

    def client(self, command, **kwargs):
        self.commands.append(command)
        self.assertNotIn(SYNTHETIC_PASSWORD, repr(command))
        self.assertFalse(any(key.startswith(('MYSQL_', 'RESTORE_MYSQL_', 'OSS_')) for key in kwargs['env']))
        self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
        self.assertEqual(command[2], '--no-login-paths')
        options = Path(command[1].removeprefix('--defaults-file='))
        self.option_paths.append(options)
        self.assertEqual(stat.S_IMODE(options.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(options.parent.stat().st_mode), 0o700)
        self.assertIn('password="' + SYNTHETIC_PASSWORD + '"', options.read_text())
        self.assertGreater(len(options.read_text().splitlines()), 5)
        if command[0] == 'mysqldump':
            self.assertIn('--single-transaction', command)
            self.assertIn('--routines', command)
            self.assertIn('--events', command)
            self.assertIn('--triggers', command)
            self.assertIn('--set-gtid-purged=OFF', command)
            self.assertNotIn('--databases', command)
            if self.fail_dump:
                return SimpleNamespace(returncode=2, stdout=None)
            kwargs['stdout'].write(b'CREATE TABLE synthetic_snapshot(id INT);\n')
            return SimpleNamespace(returncode=0, stdout=None)
        sql = next((arg.removeprefix('--execute=') for arg in command if arg.startswith('--execute=')), '')
        value, code = '', 0
        if sql == 'SELECT @@server_uuid':
            value = self.identity
        elif sql == 'SELECT @@event_scheduler':
            value = self.scheduler
        elif 'information_schema.SCHEMATA' in sql:
            value = self.business_databases
        elif "ENGINE<>'InnoDB'" in sql:
            value = self.nontransactional
        elif sql.startswith('CREATE DATABASE'):
            code = int(self.existing_database)
        elif 'information_schema.TABLES' in sql:
            value = self.tables
        elif 'stock<0' in sql:
            value = self.violations
        elif kwargs.get('stdin') is not None:
            self.assertIn(b'synthetic_snapshot', kwargs['stdin'].read())
        return SimpleNamespace(returncode=code, stdout=(value + '\n').encode())

    def create(self, **kwargs):
        result = backup.backup(self.source, self.destination, self.media, **kwargs)
        return Path(result['backup']), result

    def recovery(self, source, **kwargs):
        self.identity = TARGET_UUID
        return backup.restore_check(self.source, self.target, source, self.root / 'restored-media',
                                    confirmed=True, **kwargs)

    def test_backup_is_private_checksummed_and_does_not_retain_credentials(self):
        snapshot, result = self.create()
        manifest = backup.verify_backup(snapshot)
        self.assertEqual(result['status'], 'backup-complete')
        self.assertFalse(result['replica_verified'])
        self.assertEqual(manifest['source_database'], self.source.name)
        self.assertEqual(manifest['media']['object_store']['coverage'], 'not-configured')
        self.assertEqual(set(manifest['files']), {'database.sql', 'media/local/synthetic.jpg'})
        self.assertNotIn(SYNTHETIC_PASSWORD, (snapshot / 'manifest.json').read_text())
        for path in [self.destination, snapshot, *snapshot.rglob('*')]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
        self.assertTrue(all(not path.exists() for path in self.option_paths))
        self.assertFalse(list(self.destination.glob('.partial-*')))

    def test_client_failure_never_publishes_partial_snapshot(self):
        self.fail_dump = True
        with self.assertRaises(backup.BackupError):
            self.create()
        self.assertFalse(list(self.destination.glob('backup-*')))
        self.assertFalse(list(self.destination.glob('.partial-*')))
        self.assertTrue(all(not path.exists() for path in self.option_paths))

    def test_missing_media_or_nontransactional_tables_fail_closed(self):
        with self.assertRaises(backup.BackupError):
            backup.backup(self.source, self.destination, self.root / 'missing')
        self.assertFalse(self.process.called)
        self.nontransactional = '1'
        with self.assertRaises(backup.BackupError):
            self.create()
        self.assertFalse(any(command[0] == 'mysqldump' for command in self.commands))

    def test_checksum_detects_tamper_missing_and_extra_files(self):
        for mutation in ('changed', 'missing', 'extra'):
            with self.subTest(mutation=mutation):
                snapshot, _ = self.create()
                if mutation == 'changed':
                    (snapshot / 'database.sql').write_bytes(b'tampered')
                elif mutation == 'missing':
                    (snapshot / 'media/local/synthetic.jpg').unlink()
                else:
                    (snapshot / 'unlisted.txt').write_text('extra')
                with self.assertRaises(backup.BackupError):
                    backup.verify_backup(snapshot)

    def test_paths_symlinks_and_overlap_cannot_escape_snapshot(self):
        for value in ('../outside', '/absolute', 'nested/../outside', 'nested//file', 'a' + chr(92) + 'b'):
            with self.subTest(value=value), self.assertRaises(backup.BackupError):
                backup.safe_relative(value)
        (self.media / 'escape').symlink_to(self.root / 'outside')
        with self.assertRaises(backup.BackupError):
            self.create()
        with self.assertRaises(backup.BackupError):
            backup.backup(self.source, self.media / 'recursive', self.media)
        with self.assertRaises(backup.BackupError):
            backup.private_directory(self.root / 'new' / '..' / 'escaped')

    def test_malicious_manifest_cannot_write_outside_backup(self):
        snapshot, _ = self.create()
        path = snapshot / 'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['files']['../outside'] = dict(manifest['files']['database.sql'])
        path.write_text(json.dumps(manifest))
        with self.assertRaises(backup.BackupError):
            backup.verify_backup(snapshot)

    def test_local_only_is_explicit_in_manifest_and_partial_object_config_fails(self):
        with patch.dict(os.environ, {'OSS_ENDPOINT': 'synthetic.invalid', 'OSS_ACCESS_KEY': '', 'OSS_SECRET_KEY': ''}):
            with self.assertRaises(backup.BackupError):
                self.create()
            snapshot, result = self.create(local_media_only=True)
        self.assertEqual(result['object_store'], 'excluded-by-operator')
        self.assertEqual(backup.verify_backup(snapshot)['media']['object_store']['coverage'], 'excluded-by-operator')

    def test_configured_bucket_is_read_only_copied_and_failures_never_publish(self):
        response = Mock()
        response.stream.return_value = [b'synthetic-object']
        client = Mock()
        client.list_objects.return_value = [SimpleNamespace(is_dir=False, object_name='nested/object.jpg', size=16)]
        client.get_object.return_value = response
        module = SimpleNamespace(Minio=Mock(return_value=client))
        with patch.dict(sys.modules, {'minio': module}), patch.dict(os.environ, {
                'OSS_ENDPOINT': 'synthetic.invalid', 'OSS_ACCESS_KEY': 'synthetic-access', 'OSS_SECRET_KEY': 'synthetic-secret'}):
            snapshot, result = self.create()
            self.assertEqual((snapshot / 'media/object_store/nested/object.jpg').read_bytes(), b'synthetic-object')
            self.assertEqual(result['object_store'], 'configured-bucket-current-objects')
            self.assertFalse(client.make_bucket.called)
            self.assertFalse(client.put_object.called)
            response.close.assert_called_once()
            response.release_conn.assert_called_once()
            client.list_objects.side_effect = RuntimeError('synthetic-secret must not leak')
            with self.assertRaisesRegex(backup.BackupError, '^对象存储备份失败'):
                self.create()
        self.assertEqual(len(list(self.destination.glob('backup-*'))), 1)

    def test_retention_counts_only_verified_same_database_snapshots(self):
        first, _ = self.create(keep=2)
        second, _ = self.create(keep=2)
        self.source.name = 'another_synthetic_database'
        other, _ = self.create(keep=1)
        self.source.name = 'synthetic_shop'
        unrelated = self.destination / 'operator-notes'
        unrelated.mkdir()
        damaged = self.destination / 'backup-20000101T000000Z-aaaaaaaaaaaa'
        damaged.mkdir()
        latest, _ = self.create(keep=1)
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.assertTrue(all(path.exists() for path in (other, unrelated, damaged, latest)))

    def test_replica_mount_must_be_present_and_copied_contents_are_verified(self):
        replica = self.root / 'replica'
        replica.mkdir()
        with patch.object(backup.os.path, 'ismount', return_value=False):
            with self.assertRaises(backup.BackupError):
                self.create(replica=replica)
        self.assertFalse(self.process.called)
        with patch.object(backup.os.path, 'ismount', return_value=True):
            snapshot, result = self.create(replica=replica)
        self.assertTrue(result['replica_verified'])
        self.assertEqual(backup.verify_backup(replica / snapshot.name), backup.verify_backup(snapshot))

    def test_retention_skips_bad_timestamps_and_compares_offsets_as_instants(self):
        now = datetime.now(timezone.utc)
        invalid, _ = self.create()
        future, _ = self.create()
        older, _ = self.create()
        timestamps = [(invalid, 'invalid'), (future, (now + timedelta(days=1)).isoformat()),
                      (older, (now - timedelta(hours=1)).astimezone(timezone(timedelta(hours=8))).isoformat())]
        for snapshot, value in timestamps:
            manifest = backup.read_manifest(snapshot)
            (snapshot / 'manifest.json').write_text(json.dumps(manifest | {'created_at': value}))
        latest, _ = self.create(keep=1)
        self.assertTrue(all(path.exists() for path in (latest, invalid, future)))
        self.assertFalse(older.exists())

    def test_failed_replica_keeps_local_backup_and_skips_retention(self):
        old, _ = self.create()
        replica = self.root / 'replica'
        replica.mkdir()
        with patch.object(backup.os.path, 'ismount', return_value=True), \
                patch.object(backup, 'replicate', side_effect=backup.BackupError('副本失败')):
            with self.assertRaises(backup.BackupError):
                self.create(replica=replica, keep=1)
        self.assertTrue(old.exists())
        self.assertEqual(len(list(self.destination.glob('backup-*'))), 2)

    def test_cron_lock_prevents_overlapping_runs(self):
        backup.private_directory(self.destination)
        with backup.backup_lock(self.destination):
            with self.assertRaises(backup.BackupError):
                with backup.backup_lock(self.destination):
                    self.fail('A second lock must not succeed')

    def test_new_parent_directories_are_private(self):
        directory = self.root / 'new-parent' / 'nested' / 'leaf'
        backup.private_directory(directory)
        for path in (directory, directory.parent, directory.parent.parent):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_connect_timeout_is_scoped_to_mysql_group_for_mysqldump_compatibility(self):
        with backup.credential_file(self.source) as path:
            text = path.read_text(encoding='utf-8')
        client_part, mysql_part = text.split('\n[mysql]\n')
        self.assertNotIn('connect-timeout', client_part)
        self.assertIn('connect-timeout=5', mysql_part)

    def test_server_switch_during_dump_never_publishes(self):
        with patch.object(backup, 'server_uuid', side_effect=[SOURCE_UUID, TARGET_UUID]):
            with self.assertRaisesRegex(backup.BackupError, '实例发生变化'):
                self.create()
        self.assertFalse(list(self.destination.glob('backup-*')))

    def test_restore_same_physical_instance_is_rejected_even_with_another_host(self):
        snapshot, _ = self.create()
        self.commands.clear()
        self.target.host = 'different-name-for-same-host.invalid'
        with self.assertRaisesRegex(backup.BackupError, '源MySQL实例'):
            backup.restore_check(self.source, self.target, snapshot, self.root / 'restored', confirmed=True)
        self.assertFalse(any('CREATE DATABASE' in ' '.join(command) for command in self.commands))

    def test_restore_requires_isolated_name_confirmation_and_new_media(self):
        snapshot, _ = self.create()
        self.process.reset_mock()
        with self.assertRaises(backup.BackupError):
            backup.restore_check(self.source, self.target, snapshot, self.root / 'restored')
        self.target.name = self.source.name
        with self.assertRaises(backup.BackupError):
            self.recovery(snapshot)
        self.target.name = 'heima_restore_safe;DROP DATABASE synthetic_shop'
        with self.assertRaises(backup.BackupError):
            self.recovery(snapshot)
        self.target.name = 'heima_restore_unit_test'
        with self.assertRaises(backup.BackupError):
            backup.restore_check(self.source, self.target, snapshot, self.media, confirmed=True)
        self.assertFalse(self.process.called)

    def test_restore_never_overwrites_existing_database_or_runs_events(self):
        for cause in ('existing', 'scheduler', 'business_database'):
            snapshot, _ = self.create()
            self.commands.clear()
            self.existing_database = cause == 'existing'
            self.scheduler = 'ON' if cause == 'scheduler' else 'OFF'
            self.business_databases = '1' if cause == 'business_database' else '0'
            with self.subTest(cause=cause), self.assertRaises(backup.BackupError):
                self.recovery(snapshot)
            self.assertFalse(any('--binary-mode' in command for command in self.commands))
            self.assertFalse(any('DROP DATABASE' in ' '.join(command) for command in self.commands))
            self.identity = SOURCE_UUID

    def test_restore_rejects_symlinked_media_parent_before_database_writes(self):
        snapshot, _ = self.create()
        linked = self.root / 'linked-media-parent'
        linked.symlink_to(self.root / 'uploads', target_is_directory=True)
        self.commands.clear()
        with self.assertRaises(backup.BackupError):
            backup.restore_check(self.source, self.target, snapshot, linked / 'new-copy', confirmed=True)
        self.assertEqual(self.commands, [])

    def test_restore_checks_core_tables_and_consistency_then_copies_media_privately(self):
        snapshot, _ = self.create()
        result = self.recovery(snapshot)
        self.assertEqual(result['status'], 'restore-check-complete')
        copied = self.root / 'restored-media/local/synthetic.jpg'
        self.assertEqual(copied.read_bytes(), (self.media / 'synthetic.jpg').read_bytes())
        self.assertEqual(stat.S_IMODE(copied.stat().st_mode), 0o600)
        self.assertTrue(all(not path.exists() for path in self.option_paths))

    def test_restore_failure_leaves_no_successful_media_copy(self):
        for cause in ('tables', 'stock'):
            snapshot, _ = self.create()
            self.tables = '0' if cause == 'tables' else str(len(backup.REQUIRED_TABLES))
            self.violations = '1' if cause == 'stock' else '0'
            with self.subTest(cause=cause), self.assertRaises(backup.BackupError):
                self.recovery(snapshot)
            self.assertFalse((self.root / 'restored-media').exists())
            self.identity = SOURCE_UUID

    def test_cli_verify_is_offline_and_does_not_load_environment(self):
        snapshot, _ = self.create()
        output = io.StringIO()
        self.process.reset_mock()
        with redirect_stdout(output):
            self.assertEqual(backup.main(['verify', '--backup', str(snapshot)]), 0)
        self.assertEqual(json.loads(output.getvalue())['status'], 'verified')
        self.assertFalse(self.process.called)

    def test_verify_and_restore_reject_inconsistent_metadata_before_mysql(self):
        snapshot, _ = self.create()
        manifest = backup.read_manifest(snapshot)
        self.process.reset_mock()
        for change in ({'media': None},
                       {'media': {'local': 'included', 'object_store': {
                           'coverage': 'configured-bucket-current-objects', 'objects': 1}}},
                       {'source_server_uuid': None}, {'source_database': 'invalid/name'},
                       {'created_at': '2026-01-01T00:00:00'}):
            with self.subTest(change=change):
                (snapshot / 'manifest.json').write_text(json.dumps(manifest | change))
                with redirect_stderr(io.StringIO()) as errors, redirect_stdout(io.StringIO()):
                    self.assertEqual(backup.main(['verify', '--backup', str(snapshot)]), 1)
                self.assertEqual(json.loads(errors.getvalue())['status'], 'failed')
                with self.assertRaises(backup.BackupError):
                    self.recovery(snapshot)
                self.process.assert_not_called()
                self.assertFalse((self.root / 'restored-media').exists())

    def test_changed_replica_manifest_prevents_publication_and_retention(self):
        replica = self.root / 'replica'
        replica.mkdir()
        copy_tree = backup.copy_tree

        def copy_with_changed_metadata(source, destination):
            copy_tree(source, destination)
            if destination.parent == replica:
                manifest = backup.read_manifest(destination)
                (destination / 'manifest.json').write_text(json.dumps(manifest | {'source_database': 'other'}))

        with patch.object(backup.os.path, 'ismount', return_value=True):
            first, _ = self.create(replica=replica)
            with patch.object(backup, 'copy_tree', side_effect=copy_with_changed_metadata):
                with self.assertRaisesRegex(backup.BackupError, '清单不一致'):
                    self.create(replica=replica, keep=1)
        self.assertEqual(list(replica.glob('backup-*')), [replica / first.name])
        self.assertFalse(list(replica.glob('.partial-*')))
        self.assertTrue(first.exists())
        self.assertEqual(len(list(self.destination.glob('backup-*'))), 2)

    def test_mount_lost_during_dump_stops_before_replica_writes(self):
        replica = self.root / 'replica'
        replica.mkdir()
        with patch.object(backup.os.path, 'ismount', side_effect=[True, False]):
            with self.assertRaisesRegex(backup.BackupError, '挂载'):
                self.create(replica=replica)
        self.assertEqual(list(replica.iterdir()), [])
        self.assertEqual(len(list(self.destination.glob('backup-*'))), 1)

    def check_latest(self, *options, success=True):
        output, errors = io.StringIO(), io.StringIO()
        args = ['check-latest', '--destination', str(self.destination), '--source-uuid', SOURCE_UUID,
                '--source-database', 'synthetic_shop', '--max-age-seconds', '3600', *options]
        self.process.reset_mock()
        with redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(backup.main(args), 0 if success else 1, errors.getvalue())
        self.process.assert_not_called()
        self.assertEqual(errors.getvalue() if success else output.getvalue(), '')
        message = output.getvalue() if success else errors.getvalue()
        self.assertNotIn(SYNTHETIC_PASSWORD, message)
        self.assertNotIn(str(self.root), message)
        result = json.loads(message)
        self.assertEqual(result['status'], 'backup-healthy' if success else 'failed')
        return result

    def test_latest_is_read_only_and_scoped_to_instance_and_database(self):
        self.check_latest(success=False)
        self.assertFalse(self.destination.exists())
        snapshot, _ = self.create()
        self.identity = TARGET_UUID
        self.create()
        self.identity = SOURCE_UUID
        self.source.name = 'other_shop'
        self.create()
        (self.destination / '.partial-backup-in-progress').mkdir()
        before = {p: p.stat().st_mtime_ns for p in self.destination.rglob('*')}
        result = self.check_latest()
        self.assertEqual(result['snapshot'], snapshot.name)
        self.assertEqual(result['files'], 2)
        self.assertFalse(result['replica_verified'])
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.destination.rglob('*')})
        self.check_latest('--source-database', 'absent', success=False)

    def test_latest_uses_manifest_time_and_rejects_invalid_future_and_stale_snapshots(self):
        snapshot, _ = self.create()
        path = snapshot / 'manifest.json'
        manifest = backup.read_manifest(snapshot)
        now = datetime.now(timezone.utc)
        for value in (None, 'invalid', now.replace(tzinfo=None).isoformat(),
                      (now + timedelta(days=1)).isoformat(), (now - timedelta(hours=2)).isoformat()):
            with self.subTest(value=value):
                path.write_text(json.dumps(manifest | {'created_at': value}))
                self.assertIn('时间', self.check_latest(success=False)['detail'])
        offset_time = (now - timedelta(minutes=5)).astimezone(timezone(timedelta(hours=8)))
        path.write_text(json.dumps(manifest | {'created_at': offset_time.isoformat()}))
        self.assertGreaterEqual(self.check_latest()['age_seconds'], 300)
        newer, _ = self.create()
        self.assertEqual(self.check_latest()['snapshot'], newer.name)
        (newer / 'database.sql').write_bytes(b'broken')
        self.assertIn('校验失败', self.check_latest(success=False)['detail'])
        (newer / 'manifest.json').write_text('{"format":"bad","format":"' + backup.FORMAT + '"}')
        self.assertIn('清单', self.check_latest(success=False)['detail'])

    def test_latest_rechecks_publication_after_hashing(self):
        snapshot, _ = self.create()
        verify = backup.verify_backup

        def publish_during_check(path):
            manifest = verify(path)
            next_path = self.destination / 'backup-20300101T000000Z-ffffffffffff'
            backup.copy_tree(snapshot, next_path)
            updated = manifest | {'created_at': (backup.completion_time(manifest) + timedelta(seconds=1)).isoformat()}
            (next_path / 'manifest.json').write_text(json.dumps(updated))
            return manifest

        with patch.object(backup, 'verify_backup', side_effect=publish_during_check):
            self.assertIn('重试', self.check_latest(success=False)['detail'])

    def test_latest_checks_object_coverage_and_space_thresholds(self):
        snapshot, _ = self.create(local_media_only=True)
        self.assertIn('对象存储', self.check_latest('--require-object-store', success=False)['detail'])
        with patch.object(backup.shutil, 'disk_usage', return_value=SimpleNamespace(free=500)):
            self.assertEqual(self.check_latest('--min-free-bytes', '500')['free_bytes'], {'primary': 500})
            self.assertIn('空间不足', self.check_latest('--min-free-bytes', '501', success=False)['detail'])
        for option, value in (('--min-free-bytes', '-1'), ('--max-age-seconds', '0'), ('--source-uuid', 'bad')):
            with self.subTest(option=option):
                self.check_latest(option, value, success=False)
        manifest = backup.read_manifest(snapshot)
        manifest['media']['object_store'] = {'coverage': 'configured-bucket-current-objects', 'objects': 1}
        (snapshot / 'manifest.json').write_text(json.dumps(manifest))
        self.assertIn('文件数量', self.check_latest('--require-object-store', success=False)['detail'])

    def test_latest_requires_verified_matching_replica_and_live_mount(self):
        replica = self.root / 'replica'
        replica.mkdir()
        args = ['--replica-mount', str(replica), '--min-free-bytes', '100']
        with patch.object(backup.os.path, 'ismount', return_value=True):
            self.create(replica=replica)
            latest, _ = self.create()
            self.assertIn('副本缺失', self.check_latest(*args, success=False)['detail'])
            backup.replicate(latest, replica)
            self.assertTrue(self.check_latest(*args)['replica_verified'])
            with patch.object(backup.os.path, 'ismount', side_effect=[True, False]):
                self.assertIn('挂载', self.check_latest(*args, success=False)['detail'])
            with patch.object(backup.shutil, 'disk_usage', side_effect=[SimpleNamespace(free=500), SimpleNamespace(free=99)]):
                self.assertIn('副本挂载点', self.check_latest(*args, success=False)['detail'])
            copy = replica / latest.name
            manifest = backup.read_manifest(copy)
            (copy / 'manifest.json').write_text(json.dumps(manifest | {'source_database': 'another'}))
            self.assertIn('清单不一致', self.check_latest(*args, success=False)['detail'])
            (copy / 'database.sql').write_bytes(b'broken')
            self.assertIn('校验失败', self.check_latest(*args, success=False)['detail'])
        self.assertIn('挂载', self.check_latest(*args, success=False)['detail'])

    def test_client_errors_and_option_escaping_do_not_echo_secrets(self):
        with patch.object(backup.subprocess, 'run', side_effect=subprocess.TimeoutExpired(
                cmd=['mysql', SYNTHETIC_PASSWORD], timeout=1)):
            with self.assertRaises(backup.BackupError) as caught:
                backup.run_client('mysql', Path('/synthetic/client.cnf'), [])
        self.assertNotIn(SYNTHETIC_PASSWORD, str(caught.exception))
        self.assertEqual(backup.option_value('a' + chr(10) + chr(34) + chr(92)),
                         chr(34) + 'a' + chr(92) + 'n' + chr(92) + chr(34) + chr(92) * 2 + chr(34))
        with self.assertRaises(backup.BackupError):
            backup.option_value('bad' + chr(0))


if __name__ == '__main__':
    unittest.main()
