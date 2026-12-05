"""One handler registry drives both HTTP adapters and schema introspection."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.modules import MODULES
from app import routes, server
from tests.client import Client


ROOT = Path(__file__).resolve().parent.parent
FASTAPI_AVAILABLE = all(importlib.util.find_spec(name) for name in
                        ('fastapi', 'httpx', 'jinja2', 'sqlalchemy', 'aiosqlite', 'greenlet'))


async def registry_probe(connection, q=''):
    return {'registry_probe': q}


def override_settings_module():
    replacement = SimpleNamespace(**{**vars(MODULES['system_settings']),
                                      'system_settings': registry_probe})
    return patch.dict(MODULES, {'system_settings': replacement})


class ModuleRegistryTests(unittest.TestCase):
    def test_every_module_route_resolves_through_the_shared_registry(self):
        self.assertEqual(set(MODULES), {route.module for route in routes.ROUTES if route.module})
        for route in routes.ROUTES:
            if route.module:
                with self.subTest(method=route.method, path=route.path):
                    self.assertTrue(callable(getattr(MODULES[route.module], route.operation)))
        self.assertIs(routes.MODULES, MODULES)
        self.assertIs(server.MODULES, MODULES)

    def test_registry_import_does_not_depend_on_route_or_http_adapters(self):
        result = subprocess.run([sys.executable, '-c',
            "import sys; from app.modules import MODULES; "
            "assert not {'app.main', 'app.server', 'app.routes'}.intersection(sys.modules)"],
            cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_openapi_introspection_uses_the_current_registry_handler(self):
        with override_settings_module():
            operation = routes.openapi_document()['paths']['/api/system/settings']['get']
        query = next(item for item in operation['parameters'] if item['name'] == 'q')
        self.assertEqual(query['in'], 'query')
        self.assertEqual(query['schema'], {'type': 'string', 'maxLength': 100})

    def test_wsgi_dispatch_uses_the_current_registry_handler(self):
        with tempfile.TemporaryDirectory(prefix='heima-module-registry-') as directory:
            application = server.MallApplication(Path(directory) / 'mall.db')
            try:
                with override_settings_module():
                    result = Client(application).get('/api/system/settings?q=shared-wsgi')
                self.assertEqual(result['status'], 200, result)
                self.assertEqual(result['json'], {'registry_probe': 'shared-wsgi'})
            finally:
                application.state.photo_search.close()

    @unittest.skipUnless(FASTAPI_AVAILABLE, 'FastAPI adapter dependencies are not installed')
    def test_fastapi_dispatch_uses_the_same_registry_and_handler_signature(self):
        from fastapi.testclient import TestClient
        from app import main
        self.assertIs(main.MODULES, MODULES)
        with tempfile.TemporaryDirectory(prefix='heima-module-registry-') as directory, \
             override_settings_module():
            with TestClient(main.create_app(Path(directory) / 'mall.db')) as client:
                result = client.get('/api/system/settings?q=shared-asgi')
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json(), {'registry_probe': 'shared-asgi'})

    def test_settings_schema_documents_codepoint_limits_without_exposing_audit_fields(self):
        schemas = routes.openapi_document()['components']['schemas']
        for schema_name in ('SystemSettingsInput', 'SystemSettings'):
            properties = schemas[schema_name]['properties']
            for name, limit in (('site_name', 60), ('announcement', 120), ('footer_text', 200)):
                with self.subTest(schema=schema_name, field=name):
                    self.assertEqual(properties[name]['maxLength'], limit)
                    self.assertIn(f'{limit} 个 Unicode 码点', properties[name]['description'])
                    self.assertIn('Cc', properties[name]['description'])
                    self.assertIn('Cf', properties[name]['description'])
            self.assertNotIn('updated_by', properties)


if __name__ == '__main__':
    unittest.main()
