#!/usr/bin/env python3
"""Run the repeatable local release checks without touching configured services."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OPT_IN_SETTINGS = (
    'MYSQL_TESTS', 'MYSQL_ASYNC_TESTS', 'MYSQL_AUTH_TESTS', 'MYSQL_COMMERCE_TESTS',
    'MYSQL_SEARCH_SYNC_TESTS', 'MYSQL_SETTINGS_TESTS', 'MONGODB_TESTS',
    'PRODUCT_SERVICES_TESTS', 'SEARCH_INTEGRATION_TESTS', 'REDIS_TEST_URL',
    'SESSION_STORE_REDIS_TEST_URL', 'PHOTO_BROWSER_TESTS', 'ADMIN_BROWSER_TESTS',
)


def command(label, arguments, *, environment=None, timeout=300):
    print(f'== {label} ==', flush=True)
    print('+ ' + ' '.join(map(str, arguments)), flush=True)
    subprocess.run(arguments, cwd=ROOT, env=environment, timeout=timeout, check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', action='store_true',
                        help='Include the real Chrome/CDP regression (requires Chrome and Node 22+)')
    parser.add_argument('--list', action='store_true', help='List checks and external-service boundaries')
    arguments = parser.parse_args(argv)

    checks = [
        ('Python regression suite', [sys.executable, '-m', 'pytest', '-q']),
        ('JavaScript regression suite', [sys.executable, 'scripts/test_javascript.py']
         + (['--browser'] if arguments.browser else [])),
        ('Bundled product image integrity', [sys.executable, 'scripts/check_product_images.py']),
        ('Whitespace and patch validation', ['git', 'diff', '--check']),
    ]
    if arguments.list:
        for label, argv in checks:
            print(f'{label}: ' + ' '.join(argv))
        print('Not started: MySQL, MongoDB, Elasticsearch, RabbitMQ, OSS/MinIO, production app or deployment.')
        print('Real browser: ' + ('included' if arguments.browser else 'opt-in via --browser'))
        print('Real backup/restore drill (separate, creates and removes disposable containers): scripts/isolated_recovery_drill.py')
        return 0

    # Explicit blanks also prevent load_environment() from restoring .env values.
    # The JavaScript runner enables its own browser fixtures only for --browser.
    environment = os.environ.copy()
    environment.update(dict.fromkeys(OPT_IN_SETTINGS, ''))
    for label, argv in checks:
        command(label, argv, environment=environment)
    print('Release checks passed. External services and deployment were not touched.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        status = error.returncode if isinstance(error, subprocess.CalledProcessError) else 124
        print(f'Release check stopped with exit status {status}; later checks were not run.',
              file=sys.stderr)
        sys.exit(status or 1)
