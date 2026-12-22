"""Factory imports, startup limits and declared optional dependency parity."""
import asyncio
from pathlib import Path
import re
import subprocess
import sys
import tomllib
import unittest
from unittest.mock import AsyncMock, patch

from app.dependencies import DEPENDENCY_GROUPS, missing_dependencies, selected_groups
from app.config import validate_security_environment

ROOT = Path(__file__).resolve().parent.parent


class StartupContractTests(unittest.TestCase):
    def test_production_requires_secure_authentication_cookies(self):
        for environment in (
            {'APP_ENV': 'production'},
            {'APP_ENV': 'prod', 'COOKIE_SECURE': '0'},
        ):
            with self.subTest(environment=environment), self.assertRaisesRegex(ValueError, 'COOKIE_SECURE=1'):
                validate_security_environment(environment)
        validate_security_environment({'APP_ENV': 'production', 'COOKIE_SECURE': '1'})
        validate_security_environment({'APP_ENV': 'development', 'COOKIE_SECURE': '0'})

    def test_cookie_secure_accepts_only_explicit_boolean_values(self):
        for value in ('true', 'yes', '2', ''):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '只能设置为 0 或 1'):
                validate_security_environment({'APP_ENV': 'development', 'COOKIE_SECURE': value})

    def test_import_main_does_not_load_environment_or_construct_services(self):
        code = '''
from unittest.mock import patch
with patch('app.config.load_environment', side_effect=AssertionError('environment read')), \
     patch('app.async_database.AsyncDatabase', side_effect=AssertionError('pool created')), \
     patch('app.photo_search.PhotoSearch.from_environment', side_effect=AssertionError('photo service created')):
    import app.main
    assert callable(app.main.create_app)
    assert app.main.app.application is None
'''
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_compatibility_entry_point_initializes_on_first_asgi_call_once(self):
        from app.main import LazyApplication
        inner = AsyncMock()
        lazy = LazyApplication()
        async def invoke():
            await lazy({'type': 'lifespan'}, None, None)
            await lazy({'type': 'http'}, None, None)
        with patch('app.main.create_app', return_value=inner) as factory:
            asyncio.run(invoke())
        factory.assert_called_once_with()
        self.assertEqual(inner.await_count, 2)

    def test_launcher_uses_factory_and_preserves_real_socket_peer(self):
        import run
        with patch('app.config.load_environment'), patch('app.dependencies.missing_dependencies', return_value=[]), \
             patch('sys.argv', ['run.py']), patch('uvicorn.run') as launch:
            run.main()
        self.assertEqual(launch.call_args.args, ('app.main:create_app',))
        self.assertTrue(launch.call_args.kwargs['factory'])
        self.assertFalse(launch.call_args.kwargs['proxy_headers'])
        self.assertEqual(launch.call_args.kwargs['workers'], 1)

    def test_launcher_rejects_multiple_workers_before_auth_or_dependency_checks(self):
        import run
        for backend in ('fastapi', 'auto', 'stdlib'):
            for workers in ('0', '2', '4', '17'):
                with self.subTest(backend=backend, workers=workers), \
                     patch('app.config.load_environment'), \
                     patch('app.dependencies.missing_dependencies') as dependencies, \
                     patch('sys.argv', ['run.py', '--backend', backend, '--workers', workers]), \
                     patch('sys.stderr'), self.assertRaises(SystemExit) as error:
                    run.main()
                self.assertEqual(error.exception.code, 2)
                dependencies.assert_not_called()

    def test_sqlite_and_wsgi_do_not_require_unselected_database_engines(self):
        self.assertEqual(selected_groups('stdlib', {'DATABASE_BACKEND': 'sqlite'}), ('common',))
        self.assertEqual(selected_groups('fastapi', {'DATABASE_BACKEND': 'sqlite'}),
                         ('common', 'fastapi', 'async_sqlite'))
        self.assertEqual(selected_groups('auto', {'DATABASE_BACKEND': 'mysql'}),
                         ('common', 'fastapi', 'mysql', 'async_mysql'))

    def test_optional_dependencies_follow_actual_feature_configuration(self):
        environment = {'DATABASE_BACKEND': 'sqlite', 'REDIS_URL': 'redis://example',
                       'ELASTICSEARCH_URL': 'http://example', 'RABBITMQ_URL': 'amqp://example',
                       'MONGODB_URL': 'mongodb://example', 'OSS_ENDPOINT': 'example:9000',
                       'OSS_ACCESS_KEY': 'test', 'OSS_SECRET_KEY': 'test'}
        groups = selected_groups('fastapi', environment)
        self.assertEqual(set(groups), {'common', 'fastapi', 'async_sqlite', 'cache',
                                      'search', 'search_sync', 'mongodb', 'storage'})
        environment['ELASTICSEARCH_URL'] = ''
        environment['OSS_SECRET_KEY'] = ''
        groups = selected_groups('fastapi', environment)
        self.assertNotIn('search_sync', groups)
        self.assertNotIn('storage', groups)

    def test_a_dedicated_session_redis_selects_the_redis_dependency(self):
        environment = {'DATABASE_BACKEND': 'sqlite', 'REDIS_URL': '',
                       'SESSION_REDIS_URL': 'redis://session-cache.example/0'}
        self.assertIn('cache', selected_groups('stdlib', environment))
        self.assertIn('cache', selected_groups('fastapi', environment))
        environment['SESSION_REDIS_URL'] = ''
        self.assertNotIn('cache', selected_groups('stdlib', environment))

    def test_missing_dependency_report_names_distributions_and_imports(self):
        with patch('app.dependencies.importlib.util.find_spec',
                   side_effect=lambda name: None if name in {'aiosqlite', 'jwt'} else object()):
            self.assertEqual(missing_dependencies('fastapi', {'DATABASE_BACKEND': 'sqlite'}),
                             ['PyJWT (jwt)', 'aiosqlite (aiosqlite)'])

    def test_runtime_dependency_manifest_matches_both_install_declarations(self):
        project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
        package_dependencies = list(project['dependencies'])
        for group in project['optional-dependencies'].values():
            package_dependencies.extend(group)
        requirements = [line.strip() for line in (ROOT / 'requirements.txt').read_text().splitlines()
                        if line.strip() and not line.startswith('#')]
        def normalized(value):
            return re.sub(r'[-_.]+', '-', re.split(r'[<>=!~;\s]', value, maxsplit=1)[0]).lower()
        package = {normalized(value): value for value in package_dependencies}
        flat = {normalized(value): value for value in requirements}
        for dependencies in DEPENDENCY_GROUPS.values():
            for module, declaration in dependencies:
                with self.subTest(module=module):
                    name = normalized(declaration)
                    self.assertIn(name, package)
                    self.assertIn(name, flat)
                    self.assertEqual(package[name], flat[name])
