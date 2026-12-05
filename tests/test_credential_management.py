"""Keep administrator passwords out of persistent exports and CLI output."""
from contextlib import redirect_stderr, redirect_stdout
import getpass
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import warnings
from unittest.mock import patch

from app.database import Database
from app.security import verify_password
from manage_admin import generate_store_admins, main, prompt_store_password


class CredentialManagementTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.repository = self.root / 'repository'
        self.repository.mkdir()
        self.enterContext(patch('manage_admin.ROOT', self.repository))
        self.database = Database(self.root / 'mall.db')
        self.database.initialize()
        self.output = self.repository / 'data/private/accounts.md'

    def admin_count(self, connection):
        return connection.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]

    def generate(self, connection, output=None, *, password_provider=None):
        return generate_store_admins(connection, output or self.output,
            password_provider=password_provider or (lambda store: 'fixture-admin-password'))

    def test_generation_restricts_directory_and_file_permissions(self):
        private = self.output.parent
        private.mkdir(parents=True, mode=0o755)
        private.chmod(0o755)
        with self.database.connection() as connection:
            self.assertGreater(self.generate(connection), 0)
        self.assertEqual(private.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)

    def test_repository_exports_outside_private_directory_are_rejected(self):
        candidates = [self.repository / 'accounts.md',
                      self.repository / 'data/store-admin-accounts.md',
                      self.output.parent / '../accounts.md']
        with self.database.connection() as connection:
            before = self.admin_count(connection)
            for output in candidates:
                with self.subTest(output=str(output)):
                    with self.assertRaises(ValueError):
                        self.generate(connection, output)
                    self.assertFalse(output.resolve().exists())
                    self.assertEqual(self.admin_count(connection), before)

    def test_existing_export_is_never_overwritten(self):
        self.output.parent.mkdir(parents=True)
        self.output.write_text('existing private export', encoding='utf-8')
        with self.database.connection() as connection:
            before = self.admin_count(connection)
            with self.assertRaises(FileExistsError):
                self.generate(connection)
            self.assertEqual(self.admin_count(connection), before)
        self.assertEqual(self.output.read_text(), 'existing private export')

    def test_failed_generation_rolls_back_accounts_and_removes_partial_export(self):
        with self.database.connection() as connection:
            before = self.admin_count(connection)
            with patch('manage_admin.hash_password', side_effect=['fixture-hash', RuntimeError('failed')]):
                with self.assertRaises(RuntimeError):
                    self.generate(connection)
            self.assertEqual(self.admin_count(connection), before)
        self.assertFalse(self.output.exists())

    def test_export_cannot_follow_symlink_into_public_repository_directory(self):
        public = self.repository / 'public'
        public.mkdir()
        self.output.parent.parent.mkdir(parents=True)
        self.output.parent.symlink_to(public, target_is_directory=True)
        with self.database.connection() as connection:
            before = self.admin_count(connection)
            with self.assertRaises(ValueError):
                self.generate(connection)
            self.assertEqual(self.admin_count(connection), before)
        self.assertFalse((public / self.output.name).exists())

    def test_export_and_output_contain_neither_passwords_nor_hashes(self):
        passwords = {}
        def provide(store):
            passwords[store['id']] = f"fixture-password-for-store-{store['id']}"
            return passwords[store['id']]
        stdout, stderr = io.StringIO(), io.StringIO()
        with self.database.connection() as connection:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                count = self.generate(connection, password_provider=provide)
            rows = connection.execute("SELECT phone,store_id,password_hash FROM users WHERE role='admin'").fetchall()
        self.assertEqual(count, len(passwords))
        report = self.output.read_text(encoding='utf-8')
        self.assertIn('| 店铺编号 | 店铺 | 账号昵称 | 手机号 |', report)
        self.assertNotIn('| 密码 |', report)
        self.assertIn('/admin/login', report)
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')
        for row in rows:
            password = passwords[row['store_id']]
            self.assertTrue(verify_password(password, row['password_hash']))
            self.assertNotEqual(password, row['password_hash'])
            self.assertNotIn(password, report)
            self.assertNotIn(row['password_hash'], report)
            self.assertIn(row['phone'], report)

    def test_noninteractive_generation_fails_before_file_or_account_writes(self):
        with self.database.connection() as connection, \
                patch('manage_admin.sys.stdin', io.StringIO()), \
                patch('manage_admin.sys.stderr', io.StringIO()), \
                patch('manage_admin.getpass.getpass') as prompt, \
                patch('manage_admin.hash_password') as hash_password:
            before = self.admin_count(connection)
            with self.assertRaisesRegex(ValueError, '交互终端'):
                generate_store_admins(connection, self.output)
            self.assertEqual(self.admin_count(connection), before)
            prompt.assert_not_called()
            hash_password.assert_not_called()
        self.assertFalse(self.output.parent.exists())

    def test_noninteractive_cli_fails_before_database_initialization(self):
        stderr = io.StringIO()
        with patch('manage_admin.sys.argv', ['manage_admin.py', '--generate-store-admins']), \
                patch('manage_admin.sys.stdin', io.StringIO()), redirect_stderr(stderr), \
                patch('app.config.load_environment') as load_environment, \
                patch('manage_admin.Database') as database:
            with self.assertRaises(SystemExit) as result:
                main()
            self.assertEqual(result.exception.code, 2)
            database.assert_not_called()
            load_environment.assert_not_called()
        self.assertIn('交互终端', stderr.getvalue())
        self.assertFalse(self.output.parent.exists())

    def test_hidden_prompt_requires_confirmation_and_preserves_password_exactly(self):
        password = ' fixture-password-with-spaces '
        with patch('manage_admin.require_password_terminal'), \
                patch('manage_admin.getpass.getpass', side_effect=[password, password]) as prompt:
            self.assertEqual(prompt_store_password({'id': 2, 'name': 'fixture-store'}), password)
        self.assertEqual(prompt.call_count, 2)
        self.assertTrue(all(password not in str(call) for call in prompt.call_args_list))

    def test_mismatched_confirmation_cancels_before_any_output(self):
        with self.database.connection() as connection, \
                patch('manage_admin.require_password_terminal'), \
                patch('manage_admin.getpass.getpass', side_effect=['fixture-password', 'different-password']):
            before = self.admin_count(connection)
            with self.assertRaisesRegex(ValueError, '不一致'):
                generate_store_admins(connection, self.output)
            self.assertEqual(self.admin_count(connection), before)
        self.assertFalse(self.output.parent.exists())

    def test_getpass_warning_cannot_fall_back_to_echoing_a_password(self):
        def warn_before_read(*args, **kwargs):
            warnings.warn('fixture: cannot hide terminal input', getpass.GetPassWarning)
            self.fail('getpass must stop before reading an echoed password')
        with self.database.connection() as connection, \
                patch('manage_admin.require_password_terminal'), \
                patch('manage_admin.getpass.getpass', side_effect=warn_before_read) as prompt:
            before = self.admin_count(connection)
            with self.assertRaisesRegex(ValueError, '安全读取'):
                generate_store_admins(connection, self.output)
            self.assertEqual(self.admin_count(connection), before)
            self.assertEqual(prompt.call_count, 1)
        self.assertFalse(self.output.parent.exists())

    def test_cancelled_input_never_creates_accounts_or_report(self):
        for error in (EOFError, KeyboardInterrupt):
            with self.subTest(error=error.__name__), self.database.connection() as connection, \
                    patch('manage_admin.require_password_terminal'), \
                    patch('manage_admin.getpass.getpass', side_effect=error):
                before = self.admin_count(connection)
                with self.assertRaisesRegex(ValueError, '取消'):
                    generate_store_admins(connection, self.output)
                self.assertEqual(self.admin_count(connection), before)
            self.assertFalse(self.output.parent.exists())

    def test_invalid_provider_password_is_rejected_before_file_or_database_writes(self):
        for password in (None, '', 'short', 'x' * 129):
            with self.subTest(length=len(password) if isinstance(password, str) else None), \
                    self.database.connection() as connection:
                before = self.admin_count(connection)
                with self.assertRaisesRegex(ValueError, '8 至 128'):
                    self.generate(connection, password_provider=lambda store: password)
                self.assertEqual(self.admin_count(connection), before)
            self.assertFalse(self.output.parent.exists())

    def test_report_write_failure_rolls_back_accounts_and_removes_partial_file(self):
        with self.database.connection() as connection, \
                patch('manage_admin.os.fsync', side_effect=OSError('fixture report flush failure')):
            before = self.admin_count(connection)
            with self.assertRaises(OSError):
                self.generate(connection)
            self.assertEqual(self.admin_count(connection), before)
        self.assertFalse(self.output.exists())

    def test_no_pending_stores_need_no_password_input_or_new_output(self):
        with self.database.connection() as connection:
            self.generate(connection)
            before = [tuple(row) for row in connection.execute('SELECT * FROM users ORDER BY id')]
            with patch('manage_admin.prompt_store_password') as prompt:
                self.assertEqual(generate_store_admins(connection, self.output), 0)
                prompt.assert_not_called()
            self.assertEqual([tuple(row) for row in connection.execute('SELECT * FROM users ORDER BY id')], before)

    @unittest.skipUnless(shutil.which('git'), 'Git is required to check credential ignore rules')
    def test_git_ignores_credentials_but_preserves_environment_example(self):
        repository = Path(__file__).resolve().parent.parent
        paths = ['data/private/accounts.md', 'data/store-admin-accounts.md',
                 'data/store-admin-accounts-backup.md', 'mima.txt', '.mima.txt.swp',
                 '.env', '.env.local', '.env.production', '.coverage', '.coverage.local',
                 'reports/mysql-connection-history.jsonl', 'reports/mysql-connection-recheck.json',
                 'reports/async-enterprise-quality-results.json',
                 'reports/blackbox-whitebox-test-report.md', 'reports/enterprise-acceptance.log',
                 'reports/enterprise-coverage-summary.txt', 'reports/enterprise-quality-results.json',
                 'reports/frontend-stress.html', '.env.example']
        result = subprocess.run(
            ['git', 'check-ignore', '--no-index', '--stdin'],
            input='\n'.join(paths) + '\n', text=True, capture_output=True,
            cwd=repository, check=True)
        self.assertEqual(set(result.stdout.splitlines()), set(paths[:-1]))
