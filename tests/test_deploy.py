"""Deployment orchestration checks without network, Docker, or real databases."""
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import deploy


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / '.env.example').write_text(
            'DATABASE_BACKEND=mysql\nMYSQL_HOST=127.0.0.1\nMYSQL_PORT=3306\n'
            'MYSQL_USER=root\nMYSQL_PASSWORD=\nAUTH_JWT_SECRET=\nMYSQL_INITIALIZE_SCHEMA=1\n')
        python = self.root / '.venv/bin/python'
        python.parent.mkdir(parents=True)
        python.touch()

    def invoke(self, args, failure=None):
        self.output = io.StringIO()
        with patch.object(deploy, 'ROOT', self.root), patch.dict(os.environ, {}, clear=True), \
                patch.object(deploy, 'run', side_effect=failure) as run, \
                patch.object(deploy.os, 'execve') as execute, \
                redirect_stdout(self.output), redirect_stderr(self.output):
            status = deploy.main(args)
        return status, run, execute

    def test_new_environment_has_private_permissions_and_distinct_random_secrets(self):
        self.assertTrue(deploy.create_environment(self.root))
        path = self.root / '.env'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        values = dict(line.split('=', 1) for line in path.read_text().splitlines())
        self.assertEqual(len(values['MYSQL_PASSWORD']), 48)
        self.assertEqual(len(values['AUTH_JWT_SECRET']), 96)
        self.assertNotEqual(values['MYSQL_PASSWORD'], values['AUTH_JWT_SECRET'])

    def test_existing_configuration_is_preserved_byte_for_byte(self):
        original = b'MYSQL_PASSWORD=existing-secret\n# Keep operator settings\n'
        path = self.root / '.env'
        path.write_bytes(original)
        self.assertFalse(deploy.create_environment(self.root))
        self.assertEqual(path.read_bytes(), original)

    def test_managed_docker_refuses_remote_or_different_database_accounts(self):
        for settings in ({'MYSQL_HOST': 'remote.example'}, {'MYSQL_PORT': '3307'},
                         {'MYSQL_USER': 'restricted'}, {'MYSQL_UNIX_SOCKET': '/tmp/mysql.sock'}):
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, '--existing-services'):
                deploy.validate_configuration({'MYSQL_PASSWORD': 'secret', **settings}, False)

    def test_prepare_waits_for_dependencies_before_database_initialization(self):
        status, run, execute = self.invoke(['--prepare-only'])
        self.assertEqual(status, 0)
        commands = [call.args[0] for call in run.call_args_list]
        wait = next(i for i, command in enumerate(commands) if '--wait' in command)
        check = next(i for i, command in enumerate(commands) if '--initialize' in command)
        self.assertLess(wait, check)
        self.assertEqual(commands[wait][-2:], ['mysql', 'redis'])
        execute.assert_not_called()
        self.assertNotIn('MYSQL_PASSWORD=', self.output.getvalue())

    def test_existing_services_skip_docker_and_respect_disabled_schema_updates(self):
        (self.root / '.env').write_text(
            'DATABASE_BACKEND=mysql\nMYSQL_HOST=db.example\nMYSQL_USER=restricted\n'
            'MYSQL_PASSWORD=secret\nMYSQL_INITIALIZE_SCHEMA=0\n')
        status, run, execute = self.invoke(['--existing-services', '--prepare-only'])
        self.assertEqual(status, 0)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertFalse(any(command[0] == 'docker' for command in commands))
        self.assertTrue(any(command[-1].endswith('check_mysql_async.py') for command in commands))
        self.assertFalse(any('--initialize' in command for command in commands))
        execute.assert_not_called()

    def test_existing_services_require_operator_configuration(self):
        status, run, execute = self.invoke(['--existing-services'])
        self.assertEqual(status, 1)
        self.assertFalse((self.root / '.env').exists())
        run.assert_not_called()
        execute.assert_not_called()

    def test_dependency_failure_stops_before_initialization_or_app_start(self):
        status, run, execute = self.invoke([], subprocess.CalledProcessError(1, ['test-command']))
        self.assertEqual(status, 1)
        self.assertEqual(run.call_count, 1)
        execute.assert_not_called()

    def test_foreground_start_forwards_port_and_keeps_single_worker(self):
        status, run, execute = self.invoke(['--host', '127.0.0.1', '--port', '8001'])
        command = execute.call_args.args[1]
        self.assertEqual(command[-6:], ['--host', '127.0.0.1', '--port', '8001', '--workers', '1'])
        self.assertIn('http://127.0.0.1:8001', self.output.getvalue())

    def test_production_requires_secure_cookies_before_running_commands(self):
        (self.root / '.env').write_text('MYSQL_PASSWORD=secret\nAPP_ENV=production\nCOOKIE_SECURE=0\n')
        status, run, execute = self.invoke([])
        self.assertEqual(status, 1)
        run.assert_not_called()
        execute.assert_not_called()


if __name__ == '__main__':
    unittest.main()
