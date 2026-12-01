"""Both HTTP adapters key authentication limits by trusted client addresses."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from tests.client import Client


# The accepted status may be an authentication error: it must still consume the
# real route's IP limit before validating credentials or captcha contents.
ENDPOINTS = (
    ('GET', '/api/auth/captcha', 30, 200),
    ('POST', '/api/auth/login', 20, 400),
    ('POST', '/api/admin/auth/login', 20, 400),
    ('POST', '/api/auth/sms/send', 5, 200),
    ('POST', '/api/auth/sms/login', 20, 401),
    ('POST', '/api/auth/wechat/start', 10, 200),
)


class _RateLimitProxyContract:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'COOKIE_SECURE': '0',
            'AUTH_JWT_SECRET': 'proxy-limit-test-only-' + 'a' * 40,
            'SMS_GATEWAY_URL': 'https://sms.example.test/send',
            'SMS_GATEWAY_TOKEN': 'proxy-limit-sms-stub',
            'WECHAT_APP_ID': 'wx-proxy-test',
            'WECHAT_APP_SECRET': 'proxy-wechat-stub',
            'WECHAT_REDIRECT_URI': 'https://mall.example.test/',
            'TRUSTED_PROXY_NETWORKS': '10.0.0.0/8',
            'PHOTO_SEARCH_TRUSTED_PROXY': '',
        }))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-proxy-limit-'))
        self.path = Path(directory) / 'mall.db'
        self.open_application()
        self.service = self.application.state.auth_mvp
        self.service.deliver_sms = AsyncMock()
        self.sequence = 0

    def reset_limits(self):
        self.application.state.captcha_attempts.clear()
        self.application.state.login_attempts.clear()
        self.service.attempts.clear()
        self.service.codes.clear()
        self.service.states.clear()

    def hit(self, endpoint, peer, forwarded):
        self.sequence += 1
        method, path, _, _ = endpoint
        phone = f'139{self.sequence:08d}'
        if path.endswith('/captcha'):
            payload = None
        elif path.endswith('/sms/send'):
            # Distinct phones ensure this exercises the IP bucket, not the
            # independent per-phone SMS throttle. Delivery is a local stub.
            payload = {'phone': phone}
        elif path.endswith('/sms/login'):
            payload = {'phone': phone, 'code': '123456'}
        elif path.endswith('/wechat/start'):
            payload = {}
        else:
            payload = {'phone': phone, 'password': 'wrong-password',
                       'captcha_id': 'absent-captcha-id', 'captcha_code': 'ABCD'}
        headers = {'X-Forwarded-For': forwarded}
        return self.request(method, path, payload, headers=headers, remote_addr=peer)

    def exhaust(self, endpoint, peer, forwarded):
        for _ in range(endpoint[2]):
            response = self.hit(endpoint, peer, forwarded)
            self.assertEqual(response['status'], endpoint[3], response)
        self.assertEqual(self.hit(endpoint, peer, forwarded)['status'], 429)

    def test_untrusted_peers_cannot_rotate_forwarded_headers_to_bypass_limits(self):
        for endpoint in ENDPOINTS:
            with self.subTest(path=endpoint[1]):
                self.reset_limits()
                self.exhaust(endpoint, '198.51.100.5', '203.0.113.10')
                self.assertEqual(self.hit(endpoint, '198.51.100.5',
                                          '203.0.113.200')['status'], 429)
                # A different socket peer keeps its own budget, even when the
                # attacker copied the same untrusted forwarded identity.
                self.assertEqual(self.hit(endpoint, '198.51.100.6',
                                          '203.0.113.10')['status'], endpoint[3])

    def test_trusted_proxy_isolates_clients_and_ignores_spoofed_leftmost_hops(self):
        for endpoint in ENDPOINTS:
            with self.subTest(path=endpoint[1]):
                self.reset_limits()
                self.exhaust(endpoint, '10.0.0.2',
                             '203.0.113.10, 198.51.100.5, 10.0.0.1')
                self.assertEqual(self.hit(endpoint, '10.0.0.2',
                    '203.0.113.200, 198.51.100.5, 10.0.0.1')['status'], 429)
                self.assertEqual(self.hit(endpoint, '10.0.0.2',
                    '::ffff:198.51.100.5, 10.0.0.1')['status'], 429)
                self.assertEqual(self.hit(endpoint, '10.0.0.2',
                    '203.0.113.10, 198.51.100.6, 10.0.0.1')['status'], endpoint[3])

    def test_explicit_empty_trust_disables_legacy_proxy_configuration(self):
        with patch.dict(os.environ, {
            'TRUSTED_PROXY_NETWORKS': '',
            'PHOTO_SEARCH_TRUSTED_PROXY': '10.0.0.0/8',
        }):
            for endpoint in ENDPOINTS:
                with self.subTest(path=endpoint[1]):
                    self.reset_limits()
                    self.exhaust(endpoint, '10.0.0.2', '198.51.100.5')
                    self.assertEqual(self.hit(endpoint, '10.0.0.2',
                                              '198.51.100.6')['status'], 429)

    def test_https_origin_requires_a_trusted_proxy_and_exact_forwarded_protocol(self):
        cases = (
            ('10.0.0.2', 'https', 'https://testserver', 200),
            ('198.51.100.5', 'https', 'https://testserver', 403),
            ('198.51.100.5', 'https', 'http://testserver', 200),
            ('10.0.0.2', '', 'https://testserver', 403),
            ('10.0.0.2', 'https', 'http://testserver', 403),
            ('10.0.0.2', 'https', 'https://evil.example', 403),
            ('10.0.0.2', 'https,http', 'https://testserver', 403),
            ('10.0.0.2', 'HTTPS', 'https://testserver', 403),
            ('10.0.0.2', ' https ', 'https://testserver', 403),
        )
        for peer, protocol, origin, expected in cases:
            with self.subTest(peer=peer, protocol=protocol, origin=origin):
                response = self.request('POST', '/api/auth/logout', {}, headers={
                    'Origin': origin, 'X-Forwarded-Proto': protocol,
                    # Forwarded host is never an authority for the origin check.
                    'X-Forwarded-Host': 'evil.example',
                }, remote_addr=peer)
                self.assertEqual(response['status'], expected, response)
        with patch.dict(os.environ, {'TRUSTED_PROXY_NETWORKS': '',
                                    'PHOTO_SEARCH_TRUSTED_PROXY': '10.0.0.0/8'}):
            response = self.request('POST', '/api/auth/logout', {}, headers={
                'Origin': 'https://testserver', 'X-Forwarded-Proto': 'https',
            }, remote_addr='10.0.0.2')
            self.assertEqual(response['status'], 403, response)


class WSGIRateLimitProxyTests(_RateLimitProxyContract, unittest.TestCase):
    def open_application(self):
        from app.server import MallApplication
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)
        self.client = Client(self.application)

    def request(self, method, path, payload, headers, remote_addr):
        return self.client.request(method, path, payload, headers=headers, remote_addr=remote_addr)


class FastAPIRateLimitProxyTests(_RateLimitProxyContract, unittest.TestCase):
    def open_application(self):
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        self.client = self.enterContext(TestClient(self.application, client=('127.0.0.1', 12345)))

    def request(self, method, path, payload, headers, remote_addr):
        with patch.object(self.client._transport, 'client', (remote_addr, 12345)):
            response = self.client.request(method, path, json=payload, headers={
                'X-Requested-With': 'HeimaMall', **headers,
            })
        return {'status': response.status_code, 'json': response.json()}


if __name__ == '__main__':
    unittest.main()
