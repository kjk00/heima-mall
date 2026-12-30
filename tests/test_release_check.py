import contextlib
import io
import os
import subprocess
import unittest
from unittest.mock import patch

from scripts import release_check


class ReleaseCheckTests(unittest.TestCase):
    def test_list_describes_local_and_external_boundaries(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(release_check.main(['--list']), 0)
        self.assertIn('Python regression suite', output.getvalue())
        self.assertIn('Not started: MySQL', output.getvalue())
        self.assertIn('opt-in via --browser', output.getvalue())

    def test_release_checks_run_in_order_and_stop_on_failure(self):
        with patch.object(release_check, 'command') as run:
            self.assertEqual(release_check.main([]), 0)
        self.assertEqual([entry.args[0] for entry in run.call_args_list], [
            'Python regression suite', 'JavaScript regression suite',
            'Bundled product image integrity', 'Whitespace and patch validation'])

        failure = subprocess.CalledProcessError(2, ['pytest'])
        with patch.object(release_check.subprocess, 'run', side_effect=failure), \
             self.assertRaises(subprocess.CalledProcessError):
            release_check.command('failed stage', ['pytest'])

    def test_browser_flag_is_forwarded_only_when_requested(self):
        with patch.object(release_check, 'command') as run:
            release_check.main(['--browser'])
        js = run.call_args_list[1].args[1]
        self.assertEqual(js[-1], '--browser')

    def test_local_checks_ignore_exported_integration_and_browser_flags(self):
        exports = {'SEARCH_INTEGRATION_TESTS': '1', 'MYSQL_TESTS': '1',
                   'REDIS_TEST_URL': 'redis://example.test/15', 'ADMIN_BROWSER_TESTS': '1'}
        with patch.dict(os.environ, exports), patch.object(release_check, 'command') as run:
            release_check.main([])
            for invocation in run.call_args_list:
                environment = invocation.kwargs['environment']
                for name, value in exports.items():
                    self.assertEqual(environment[name], '')
                    self.assertEqual(os.environ[name], value)


if __name__ == '__main__':
    unittest.main()
