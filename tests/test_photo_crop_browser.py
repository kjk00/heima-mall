"""Crop security contract plus opt-in Chrome checks against the real storefront.

Run PHOTO_BROWSER_TESTS=1 python -m pytest tests/test_photo_crop_browser.py -q
to include the browser check (Node.js with WebSocket and Chrome are required).
All application state and input images live in a disposable test directory.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock
from wsgiref.simple_server import WSGIRequestHandler, make_server

from PIL import Image, ImageDraw

from app.photo_search import PhotoSearch
from app.server import MallApplication
from tests.client import Client

ROOT = Path(__file__).resolve().parents[1]


class PhotoCropHeaderTests(unittest.TestCase):
    def test_both_adapters_allow_blob_images_without_relaxing_script_policy(self):
        from fastapi.testclient import TestClient
        from app.main import create_app

        with tempfile.TemporaryDirectory() as directory:
            wsgi = Client(MallApplication(Path(directory) / 'wsgi.db')).get('/')
            wsgi_headers = {key.lower(): value for key, value in wsgi['headers']}
            with TestClient(create_app(Path(directory) / 'asgi.db')) as client:
                asgi = client.get('/')
            policies = [wsgi_headers['content-security-policy'],
                        asgi.headers['content-security-policy']]
            self.assertEqual(*policies)
            for adapter, policy in zip(('WSGI', 'ASGI'), policies):
                with self.subTest(adapter=adapter):
                    directives = {parts[0]: parts[1:] for directive in policy.split(';')
                                  if (parts := directive.split())}
                    self.assertEqual(set(directives['img-src']), {"'self'", 'data:', 'blob:'})
                    self.assertEqual(directives['script-src'], ["'self'"])
                    self.assertEqual(directives['default-src'], ["'self'"])
                    self.assertEqual(directives['object-src'], ["'none'"])
                    self.assertEqual(directives['frame-ancestors'], ["'none'"])


def chrome_executable():
    candidates = [os.getenv('CHROME_BIN'), shutil.which('google-chrome'),
                  shutil.which('chromium'),
                  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome']
    return next((candidate for candidate in candidates if candidate and Path(candidate).is_file()), None)


@unittest.skipUnless(os.getenv('PHOTO_BROWSER_TESTS') == '1', 'Set PHOTO_BROWSER_TESTS=1 for real Chrome')
class PhotoCropRealBrowserTests(unittest.TestCase):
    def test_upload_crop_search_with_real_headers_and_all_storefront_scripts(self):
        chrome, node = chrome_executable(), shutil.which('node')
        if not chrome or not node:
            self.skipTest('Chrome and Node.js are required')
        class QuietHandler(WSGIRequestHandler):
            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory(prefix='heima-crop-browser-') as directory:
            directory = Path(directory)
            source = Image.new('RGBA', (1600, 1000), (0, 0, 0, 0))
            draw = ImageDraw.Draw(source)
            draw.rectangle((800, 0, 1599, 499), fill=(230, 40, 40, 255))
            draw.rectangle((0, 500, 799, 999), fill=(40, 200, 70, 255))
            draw.rectangle((800, 500, 1599, 999), fill=(40, 60, 230, 255))
            image = directory / 'photo.png'
            source.save(image)
            application = MallApplication(directory / 'mall-test.db')
            application.state.photo_search = PhotoSearch('local-test-key')
            application.state.photo_search.request_keywords = AsyncMock(return_value=['耳机'])
            server = make_server('127.0.0.1', 0, application, handler_class=QuietHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    [node, str(ROOT / 'tests/test_photo_crop_browser.js'),
                     f'http://127.0.0.1:{server.server_port}', str(image), str(directory), chrome],
                    cwd=ROOT, capture_output=True, text=True, timeout=90)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                output = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertEqual(output['viewports_passed'], 3)
                self.assertEqual(output['csp_violations'], [])
                self.assertEqual(output['script_errors'], [])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
                application.state.photo_search.close()


if __name__ == '__main__':
    unittest.main()
