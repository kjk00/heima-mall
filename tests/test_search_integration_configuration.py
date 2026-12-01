"""Verify opt-in search configuration in fresh processes without service access."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SERVICE_KEYS = ('ELASTICSEARCH_URL', 'RABBITMQ_URL')
FILE_VALUES = {
    'ELASTICSEARCH_URL': 'http://configured-es.example.test:19200',
    'RABBITMQ_URL': 'amqp://configured-user:stub@configured-mq.example.test:15672/',
}
EXPORTED_VALUES = {
    'ELASTICSEARCH_URL': 'http://exported-es.example.test:29200',
    'RABBITMQ_URL': 'amqp://exported-user:stub@exported-mq.example.test:25672/',
}
PROBE = '''
import json
import os
from pathlib import Path
import sys
import app.config as configuration
configuration.ROOT = Path(sys.argv[1])
import tests
before = dict(os.environ)
try:
    import tests.test_search_integration as integration
    result = {
        'enabled': integration.ENABLED,
        'urls': {'ELASTICSEARCH_URL': integration.ES_URL,
                 'RABBITMQ_URL': integration.MQ_URL},
        'fixture_urls': {key: integration.ENV[key]
                         for key in ('ELASTICSEARCH_URL', 'RABBITMQ_URL')},
    }
    if len(sys.argv) > 2:
        result['alternate_urls'] = integration.search_integration_environment(sys.argv[2])
except Exception as error:
    result = {'error': type(error).__name__, 'detail': str(error)}
result['environment_unchanged'] = before == dict(os.environ)
result['isolated_urls'] = {key: os.environ.get(key) for key in
                         ('ELASTICSEARCH_URL', 'RABBITMQ_URL', 'REDIS_URL',
                          'MONGODB_URL', 'OSS_ENDPOINT', 'PHOTO_SEARCH_API_KEY')}
result['unrelated_setting'] = os.environ.get('SEARCH_CONFIG_UNRELATED')
print(json.dumps(result))
'''


class SearchIntegrationConfigurationTests(unittest.TestCase):
    def probe(self, *, enabled=True, exports=None, content=None, alternate=None):
        environment = dict(os.environ)
        for key in (*SERVICE_KEYS, 'SEARCH_INTEGRATION_TESTS', 'SEARCH_CONFIG_UNRELATED'):
            environment.pop(key, None)
        if enabled:
            environment['SEARCH_INTEGRATION_TESTS'] = '1'
        environment['REDIS_URL'] = 'redis://exported-redis.example.test:16379/0'
        environment.update(exports or {})
        with tempfile.TemporaryDirectory(prefix='heima-search-config-') as directory:
            root = Path(directory)
            if content is not None:
                (root / '.env').write_text(content, encoding='utf-8')
            command = [sys.executable, '-c', PROBE, str(root)]
            if alternate is not None:
                alternate_file = root / 'alternate.env'
                alternate_file.write_text(alternate, encoding='utf-8')
                command.append(str(alternate_file))
            completed = subprocess.run(command, cwd=ROOT, env=environment,
                                       capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertTrue(result['environment_unchanged'], result)
        self.assertTrue(all(value == '' for value in result['isolated_urls'].values()), result)
        self.assertIsNone(result['unrelated_setting'], result)
        return result

    @staticmethod
    def env_file(values):
        return ''.join(f'{key}={value}\n' for key, value in values.items()) + (
            'SEARCH_CONFIG_UNRELATED=must-not-leak\n'
            'REDIS_URL=redis://file-redis.example.test:16379/0\n')

    def assert_urls(self, result, expected):
        self.assertNotIn('error', result, result)
        self.assertEqual(result['urls'], expected)
        self.assertEqual(result['fixture_urls'], expected)

    def test_default_import_stays_isolated_and_does_not_read_env_file(self):
        result = self.probe(enabled=False, exports=EXPORTED_VALUES,
                            content='this is not valid environment syntax\n')
        self.assertFalse(result['enabled'])
        self.assert_urls(result, dict.fromkeys(SERVICE_KEYS, ''))

    def test_opt_in_reads_dotenv_only_within_temporary_environment(self):
        self.assert_urls(self.probe(content=self.env_file(FILE_VALUES)), FILE_VALUES)

    def test_exported_values_override_dotenv_after_package_isolation(self):
        self.assert_urls(self.probe(exports=EXPORTED_VALUES,
                                    content=self.env_file(FILE_VALUES)), EXPORTED_VALUES)

    def test_partial_exports_preserve_priority_for_each_service(self):
        for exported_key in SERVICE_KEYS:
            with self.subTest(exported_key=exported_key):
                expected = FILE_VALUES | {exported_key: EXPORTED_VALUES[exported_key]}
                self.assert_urls(self.probe(
                    exports={exported_key: EXPORTED_VALUES[exported_key]},
                    content=self.env_file(FILE_VALUES)), expected)

    def test_missing_dotenv_and_exports_use_documented_local_defaults(self):
        self.assert_urls(self.probe(), {
            'ELASTICSEARCH_URL': 'http://127.0.0.1:9200',
            'RABBITMQ_URL': 'amqp://guest:guest@127.0.0.1:5672/',
        })

    def test_explicit_empty_exports_fail_clearly_instead_of_using_dotenv(self):
        for key in SERVICE_KEYS:
            for value in ('', '   '):
                with self.subTest(key=key, value=value):
                    result = self.probe(exports={key: value},
                                        content=self.env_file(FILE_VALUES))
                    self.assertEqual(result.get('error'), 'ValueError', result)
                    self.assertIn(key, result['detail'])

    def test_explicit_empty_dotenv_values_fail_clearly(self):
        for key in SERVICE_KEYS:
            with self.subTest(key=key):
                result = self.probe(content=self.env_file(FILE_VALUES | {key: ''}))
                self.assertEqual(result.get('error'), 'ValueError', result)
                self.assertIn(key, result['detail'])

    def test_explicit_configuration_path_is_honored_without_global_leakage(self):
        result = self.probe(content=self.env_file(FILE_VALUES),
                            alternate=self.env_file(EXPORTED_VALUES))
        self.assert_urls(result, FILE_VALUES)
        self.assertEqual(result['alternate_urls'], EXPORTED_VALUES)

    def test_configuration_parse_failure_restores_the_isolated_environment(self):
        result = self.probe(content=self.env_file(FILE_VALUES) + 'invalid config line\n')
        self.assertEqual(result.get('error'), 'ValueError', result)


if __name__ == '__main__':
    unittest.main()
