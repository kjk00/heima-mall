import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

from scripts import isolated_recovery_drill as drill, recovery_app


class IsolatedRecoveryDrillTests(unittest.TestCase):
    def test_app_mode_cannot_skip_the_object_snapshot(self):
        with self.assertRaises(ValueError):
            drill.run_drill(with_app=True, local_media_only=True)

    def test_only_loopback_ports_are_accepted(self):
        with patch.object(drill, 'command', return_value='127.0.0.1:45001'):
            self.assertEqual(drill.mapped_port('temporary', 9000), 45001)
        with patch.object(drill, 'command', return_value='0.0.0.0:45001'), self.assertRaises(RuntimeError):
            drill.mapped_port('temporary')

    def test_restored_app_isolated_from_host_settings_and_uploads(self):
        from app import config, mysql, search_sync
        host = {'MYSQL_UNIX_SOCKET': '/host.sock', 'SESSION_REDIS_URL': 'redis://host',
                'MONGODB_URL': 'mongodb://host', 'OSS_BUCKET': 'business'}
        services = {'OSS_BUCKET': 'source-unit', 'OSS_ENDPOINT': '127.0.0.1:45001'}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, host):
            work = Path(directory)
            original_root = mysql.ROOT
            with recovery_app.application_environment(work, services, 45002, 'heima_restore_drill_unit', 'unit'):
                config.load_environment()
                settings = mysql.MySQLDatabase()
                self.assertIsNone(settings.socket)
                self.assertEqual(settings.port, 45002)
                self.assertEqual(settings.path.parent, work / 'data')
                self.assertEqual(search_sync.REINDEX_LOCK_DIR, work / 'locks')
                self.assertEqual(os.environ['MYSQL_INITIALIZE_SCHEMA'], '0')
                self.assertEqual(os.environ['OSS_BUCKET'], 'target-unit')
                self.assertNotIn('SESSION_REDIS_URL', os.environ)
                self.assertNotIn('MONGODB_URL', os.environ)
            self.assertEqual(mysql.ROOT, original_root)
            self.assertEqual(os.environ['OSS_BUCKET'], 'business')
            self.assertEqual(services['OSS_BUCKET'], 'source-unit')

    def test_wrapper_source_validates_binary_and_embeds_no_credentials(self):
        self.assertIn('mysqldump', drill.client_wrapper_source('mysqldump', 'heima-drill-src-test'))
        self.assertNotIn('password', drill.client_wrapper_source('mysql', 'heima-drill-src-test').lower())
        with self.assertRaises(ValueError):
            drill.client_wrapper_source('bash', 'heima-drill-src-test')
        with self.assertRaises(ValueError):
            drill.client_wrapper_source('mysql', 'heima-mysql')

    def test_wrapper_preserves_client_args_streams_stdin_and_cleans_remote_cnf(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            fake_docker = directory / 'docker'
            log_file = directory / 'calls.log'
            fake_docker.write_text(
                '#!/usr/bin/env python3\n'
                'import os, sys\n'
                'with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:\n'
                '    f.write(repr(sys.argv[1:]) + "\\n")\n',
                encoding='utf-8')
            fake_docker.chmod(0o700)
            wrapper_dir = drill.write_client_wrappers(directory / 'bin', 'heima-drill-src-unit')
            wrapper = wrapper_dir['mysql']
            cnf = directory / 'client.cnf'
            cnf.write_text('[client]\n', encoding='utf-8')
            sql_file = directory / 'backup.sql'
            sql_file.write_bytes(b'SQL DATA\n')
            environment = os.environ.copy()
            environment['PATH'] = str(directory) + os.pathsep + environment.get('PATH', '')
            environment['FAKE_LOG'] = str(log_file)
            with sql_file.open('rb') as stream:
                result = subprocess.run(
                    [str(wrapper), '--defaults-file=' + str(cnf), '--no-login-paths',
                     '--binary-mode', '--database=heima_restore_x'],
                    stdin=stream, capture_output=True, env=environment, timeout=10)
            self.assertEqual(result.returncode, 0)
            calls = log_file.read_text(encoding='utf-8').splitlines()
            self.assertEqual(len(calls), 4)
            self.assertIn("'cp'", calls[0])
            self.assertIn("'chmod', '600'", calls[1])
            self.assertIn("'--no-login-paths', '--binary-mode', '--database=heima_restore_x'", calls[2])
            self.assertIn("'-i'", calls[2])
            self.assertIn("'rm', '-f'", calls[3])

    def test_failed_run_cleans_container_created_before_cli_error(self):
        run_id = 'unit'
        name = 'heima-drill-src-unit'
        network = 'heima-drill-net-unit'
        selector = 'label=heima.mall.drill=unit'
        failure = subprocess.CalledProcessError(125, ['docker', 'run'])
        with patch.object(drill.shutil, 'which', return_value='/bin/docker'), \
                patch.object(drill.secrets, 'token_hex', return_value=run_id), \
                patch.object(drill, 'command', side_effect=[
                    network, failure, name, run_id, '', network, run_id, '', '', '']) as command:
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                drill.run_drill(with_app=True)
        self.assertIs(caught.exception, failure)
        command.assert_has_calls([
            call(['docker', 'ps', '-a', '--filter', selector, '--format', '{{.Names}}']),
            call(['docker', 'inspect', '--format', '{{index .Config.Labels "heima.mall.drill"}}', name]),
            call(['docker', 'rm', '-f', '-v', name], timeout=60),
            call(['docker', 'network', 'ls', '--filter', selector, '--format', '{{.Name}}']),
            call(['docker', 'network', 'inspect', '--format', '{{index .Labels "heima.mall.drill"}}', network]),
            call(['docker', 'network', 'rm', network], timeout=60),
            call(['docker', 'ps', '-aq', '--filter', selector]),
            call(['docker', 'network', 'ls', '-q', '--filter', selector]),
        ])

    def test_cleanup_refuses_unowned_names_or_labels(self):
        with patch.object(drill, 'container_label', return_value='other-run'), \
             self.assertRaises(RuntimeError):
            drill.remove_container('heima-drill-src-test', 'my-run')
        with patch.object(drill, 'container_label', return_value='my-run'), \
             self.assertRaises(RuntimeError):
            drill.remove_container('heima-mysql', 'my-run')
        with patch.object(drill, 'network_label', return_value='other-run'), \
             self.assertRaises(RuntimeError):
            drill.remove_network('heima-drill-net-test', 'my-run')


class RestoredSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_matching_version_with_stale_sales_fails_drill(self):
        workers = {name: {'status': 'ok'} for name in ('search_sync', 'search_consumer')}
        state = SimpleNamespace(search_engine=SimpleNamespace(alias='test'),
                                runtime_health=SimpleNamespace(snapshot=Mock(return_value={'workers': workers})))
        product = {'id': 1, 'sales': 12, 'version': 3}
        hit = {'_source': product | {'sales': 11}}
        es = SimpleNamespace(search=AsyncMock(return_value={'hits': {'hits': [hit]}}))
        with self.assertRaisesRegex(RuntimeError, 'Indexed sales mismatch'):
            await recovery_app.wait_for_index(state, es, 20, product)


if __name__ == '__main__':
    unittest.main()
