"""Opt-in real Chromium checks for admin logs/audit and buyer checkout on an isolated SQLite app.

Run ADMIN_BROWSER_TESTS=1 .venv/bin/python -m pytest tests/test_admin_logs_browser.py -q
"""
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest

import uvicorn

from app.main import create_app
from app.security import hash_password

ROOT = Path(__file__).resolve().parents[1]
PHONE = '13800007654'
PASSWORD = 'BrowserDrill!2026x'


def chrome_executable():
    candidates = [os.getenv('CHROME_BIN'), shutil.which('google-chrome'), shutil.which('chromium'),
                  shutil.which('chromium-browser'),
                  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome']
    return next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)


@unittest.skipUnless(os.getenv('ADMIN_BROWSER_TESTS') == '1', 'Set ADMIN_BROWSER_TESTS=1 for real Chrome')
class AdminLogsRealBrowserTests(unittest.TestCase):
    def test_logs_audit_permission_recovery_and_buyer_checkout(self):
        chrome, node = chrome_executable(), shutil.which('node')
        if not chrome or not node:
            self.skipTest('Chrome and Node.js are required')
        import tests  # Keep tests/__init__ external-service isolation active.

        with tempfile.TemporaryDirectory(prefix='heima-admin-browser-') as directory:
            directory = Path(directory)
            from PIL import Image
            Image.new('RGB', (1600, 900), (45, 90, 150)).save(directory / 'gallery-a.png')
            Image.new('RGB', (900, 1600), (140, 90, 45)).save(directory / 'gallery-b.png')
            db_path = directory / 'mall.db'
            application = create_app(db_path)
            config = uvicorn.Config(application, host='127.0.0.1', port=0, log_level='warning', access_log=False)
            server = uvicorn.Server(config)
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', 0))
            listener.listen(128)
            port = listener.getsockname()[1]
            thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 20
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(server.started, 'Isolated FastAPI server did not start')

                with sqlite3.connect(db_path) as connection:
                    store_id = connection.execute('SELECT id FROM stores ORDER BY id LIMIT 1').fetchone()[0]
                    stock = connection.execute('SELECT stock FROM products WHERE id=6').fetchone()[0]
                    connection.execute(
                        'INSERT INTO users(phone,name,password_hash,role,store_id,is_super_admin,is_active) '
                        "VALUES (?,?,?,'admin',NULL,1,1)",
                        (PHONE, '浏览器验收管理员', hash_password(PASSWORD)))
                    user_id = connection.execute('SELECT id FROM users WHERE phone=?', (PHONE,)).fetchone()[0]
                    prefix = 'n4' + secrets.token_hex(4)
                    for index in range(24):
                        action = 'order_cancel' if index >= 18 else 'product_update'
                        connection.execute(
                            'INSERT INTO audit_logs(created_at,actor_id,action,entity_type,entity_id,'
                            'before_json,after_json,trace_id) VALUES (?,?,?,?,?,?,?,?)',
                            ('2026-12-24T02:00:%02dZ' % index, user_id, action,
                             'order' if action == 'order_cancel' else 'product',
                             f'{prefix}-entity-{index:03d}', '{"stock":10}', '{"stock":11}',
                             'trace' + secrets.token_hex(12)))
                    connection.commit()

                logger = logging.getLogger('app.browser_acceptance')
                for index in range(23):
                    logger.warning('%s-log-%03d simulated runtime warning', prefix, index)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if application.state.log_buffer.page(q=prefix)['total'] == 23:
                        break
                    time.sleep(0.05)
                self.assertEqual(application.state.log_buffer.page(q=prefix)['total'], 23)

                result = subprocess.run(
                    [node, str(ROOT / 'tests/test_admin_logs_browser.js'),
                     f'http://127.0.0.1:{port}', str(db_path), str(directory), chrome,
                     os.sys.executable, prefix, PHONE, PASSWORD, str(store_id)],
                    cwd=ROOT, capture_output=True, text=True, timeout=120)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                output = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertEqual(output['logs_and_audit_flows'], 5)
                self.assertEqual(output['csp_violations'], 0)
                self.assertEqual(output['script_errors'], 0)
                with sqlite3.connect(db_path) as connection:
                    self.assertEqual(connection.execute('SELECT product_id,quantity FROM order_items').fetchall(), [(6, 2)])
                    self.assertEqual(connection.execute('SELECT stock FROM products WHERE id=6').fetchone()[0], stock - 2)
                    self.assertEqual(connection.execute('SELECT COUNT(*) FROM cart_items').fetchone()[0], 0)
            finally:
                server.should_exit = True
                thread.join(timeout=15)
                if thread.is_alive():
                    server.force_exit = True
                    thread.join(timeout=5)
                listener.close()
