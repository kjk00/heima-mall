#!/usr/bin/env python3
"""Run every registered JavaScript test; optionally include real Chromium."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
NODE_TESTS = (
    'test_admin_login.js',
    'test_admin_permissions.js',
    'test_auth_mvp_browser.js',
    'test_auth_mvp_independent_browser.js',
    'test_frontend_fallbacks.js',
    'test_order_expiration.js',
    'test_pages.js',
    'test_personal_preferences.js',
    'test_photo_crop.js',
    'test_photo_search.js',
    'test_system_settings.js',
)
REAL_BROWSER_TESTS = {
    'test_photo_crop_browser.js': 'tests/test_photo_crop_browser.py::PhotoCropRealBrowserTests',
    'test_admin_logs_browser.js': 'tests/test_admin_logs_browser.py::AdminLogsRealBrowserTests',
}


def validate_registry():
    discovered = {path.name for path in (ROOT / 'tests').glob('test_*.js')}
    registered = set(NODE_TESTS) | set(REAL_BROWSER_TESTS)
    if discovered != registered:
        missing = sorted(discovered - registered)
        stale = sorted(registered - discovered)
        raise RuntimeError(f'JavaScript test registry differs from tests/: unclassified={missing}, missing={stale}')


def chrome_executable():
    candidates = (os.getenv('CHROME_BIN'), shutil.which('google-chrome'),
                  shutil.which('chromium'), shutil.which('chromium-browser'),
                  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    return next((str(Path(candidate).resolve()) for candidate in candidates
                 if candidate and Path(candidate).is_file()), None)


def run(command, *, environment=None):
    print('+ ' + ' '.join(map(str, command)), flush=True)
    result = subprocess.run(command, cwd=ROOT, env=environment, timeout=120)
    if result.returncode:
        raise RuntimeError(f'Test command failed with exit status {result.returncode}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', action='store_true',
                        help='Also run the real Chromium/CDP tests through isolated Python fixtures')
    parser.add_argument('--list', action='store_true', help='List all tests and their execution requirements')
    arguments = parser.parse_args(argv)
    validate_registry()
    if arguments.list:
        for name in NODE_TESTS:
            print(f'node/vm: tests/{name}')
        for name, driver in REAL_BROWSER_TESTS.items():
            print(f'chromium/cdp: tests/{name} (driver: {driver})')
        return 0
    node = shutil.which('node')
    if not node:
        raise RuntimeError('Node.js is required; install Node.js 22 or later')
    environment = None
    if arguments.browser:
        chrome = chrome_executable()
        if not chrome:
            raise RuntimeError('Real browser tests require Chrome/Chromium; set CHROME_BIN to its executable')
        run([node, '-e', 'if(typeof WebSocket!=="function"){throw new Error("Node.js 22+ with built-in WebSocket is required")}'])
        environment = dict(os.environ, PHOTO_BROWSER_TESTS='1', ADMIN_BROWSER_TESTS='1', CHROME_BIN=chrome)
    for name in NODE_TESTS:
        run([node, str(ROOT / 'tests' / name)])
    if arguments.browser:
        for driver in REAL_BROWSER_TESTS.values():
            run([sys.executable, '-m', 'pytest', '-q', driver], environment=environment)
    else:
        print('Real Chromium test not selected; add --browser to run the complete JavaScript suite.', flush=True)
    count = len(REAL_BROWSER_TESTS)
    print(f'JavaScript suite passed: {len(NODE_TESTS)} Node/VM files'
          + (f", {count} real Chromium {'file' if count == 1 else 'files'}." if arguments.browser else '.'), flush=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        print(f'JavaScript test runner: {error}', file=sys.stderr)
        sys.exit(1)
