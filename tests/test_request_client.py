"""Shared trusted-proxy identity rules without sockets or external services."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.request_client import client_host, request_scheme


def request(peer='127.0.0.1', forwarded=None, headers=None):
    if headers is None:
        headers = {} if forwarded is None else {'x-forwarded-for': forwarded}
    return SimpleNamespace(client=None if peer is None else SimpleNamespace(host=peer),
                           headers=headers)


class RequestClientTests(unittest.TestCase):
    def resolve(self, value, **environment):
        with patch.dict(os.environ, environment, clear=True):
            return client_host(value)

    def test_default_ignores_forwarded_addresses_even_for_loopback(self):
        self.assertEqual(self.resolve(request(forwarded='198.51.100.1')), '127.0.0.1')

    def test_trusted_proxy_separates_real_clients(self):
        for address in ('198.51.100.1', '198.51.100.2'):
            with self.subTest(address=address):
                self.assertEqual(self.resolve(request(forwarded=address),
                                              TRUSTED_PROXY_NETWORKS='127.0.0.1/32'), address)

    def test_untrusted_socket_peer_cannot_change_its_identity(self):
        self.assertEqual(self.resolve(request('203.0.113.9', '198.51.100.1'),
                                      TRUSTED_PROXY_NETWORKS='127.0.0.1/32'), '203.0.113.9')

    def test_chain_uses_first_untrusted_address_from_right(self):
        value = request('10.0.0.9', '192.0.2.99, 198.51.100.3, 10.0.0.8')
        self.assertEqual(self.resolve(value, TRUSTED_PROXY_NETWORKS='10.0.0.0/8'), '198.51.100.3')

    def test_entirely_trusted_chain_keeps_socket_peer(self):
        self.assertEqual(self.resolve(request('10.0.0.9', '10.0.0.7, 10.0.0.8'),
                                      TRUSTED_PROXY_NETWORKS='10.0.0.0/8'), '10.0.0.9')

    def test_ipv6_chain_and_canonical_spelling(self):
        value = request('2001:db8:0:0:0:0:0:9', '2001:DB8:1:0::1, 2001:db8::8')
        self.assertEqual(self.resolve(value, TRUSTED_PROXY_NETWORKS='2001:db8::/64'),
                         '2001:db8:1::1')

    def test_ipv4_mapped_ipv6_is_the_same_client_and_proxy(self):
        for peer in ('127.0.0.1', '::ffff:127.0.0.1'):
            for address in ('198.51.100.1', '::ffff:198.51.100.1', '::ffff:c633:6401'):
                with self.subTest(peer=peer, address=address):
                    self.assertEqual(self.resolve(request(peer, address),
                                                  TRUSTED_PROXY_NETWORKS='127.0.0.1/32'),
                                     '198.51.100.1')
        self.assertEqual(self.resolve(request('::ffff:127.0.0.1')), '127.0.0.1')

    def test_mapped_ipv6_network_matches_normal_ipv4_peer(self):
        self.assertEqual(self.resolve(request(forwarded='198.51.100.1'),
                                      TRUSTED_PROXY_NETWORKS='::ffff:127.0.0.0/104'), '198.51.100.1')

    def test_legacy_proxy_configuration_is_used_only_if_general_key_is_missing(self):
        value = request(forwarded='198.51.100.1')
        self.assertEqual(self.resolve(value, PHOTO_SEARCH_TRUSTED_PROXY='127.0.0.1/32'), '198.51.100.1')
        for setting in ('', ' ', '10.0.0.0/8', 'invalid'):
            with self.subTest(setting=setting):
                self.assertEqual(self.resolve(value, TRUSTED_PROXY_NETWORKS=setting,
                                              PHOTO_SEARCH_TRUSTED_PROXY='127.0.0.1/32'), '127.0.0.1')

    def test_invalid_trusted_network_configuration_fails_closed(self):
        for setting in ('invalid', '127.0.0.1/33', '127.0.0.1/32,invalid',
                        '127.0.0.1/32,', ',127.0.0.1/32', 'fe80::%eth0/64'):
            with self.subTest(setting=setting):
                self.assertEqual(self.resolve(request(forwarded='198.51.100.1'),
                                              TRUSTED_PROXY_NETWORKS=setting), '127.0.0.1')

    def test_invalid_missing_or_oversized_forwarded_chain_keeps_socket_peer(self):
        values = (None, '', ' ', ',', 'unknown', '198.51.100.1,invalid',
                  'invalid,198.51.100.1', '198.51.100.1,', '198.51.100.1:443',
                  '[2001:db8::1]', 'fe80::1%eth0', '"198.51.100.1"',
                  ','.join(['198.51.100.1'] * 33), '1' * 4097)
        for forwarded in values:
            with self.subTest(forwarded=forwarded):
                self.assertEqual(self.resolve(request(forwarded=forwarded),
                                              TRUSTED_PROXY_NETWORKS='127.0.0.1/32'), '127.0.0.1')

    def test_missing_or_invalid_peer_uses_stable_unknown_bucket(self):
        for peer in (None, '', 'testclient', 'invalid-peer', 'fe80::1%eth0', 42):
            with self.subTest(peer=peer):
                self.assertEqual(self.resolve(request(peer, '198.51.100.1'),
                                              TRUSTED_PROXY_NETWORKS='127.0.0.1/32'), 'unknown')
        self.assertEqual(self.resolve(SimpleNamespace()), 'unknown')

    def test_missing_headers_or_non_mapping_headers_keep_socket_peer(self):
        for headers in (None, {}, ['invalid']):
            with self.subTest(headers=headers):
                value = SimpleNamespace(client=SimpleNamespace(host='127.0.0.1'), headers=headers)
                self.assertEqual(self.resolve(value, TRUSTED_PROXY_NETWORKS='127.0.0.1/32'), '127.0.0.1')

    def test_duplicate_forwarded_headers_fail_closed(self):
        class Headers(dict):
            def getlist(self, name):
                return ['198.51.100.1', '198.51.100.2']
        value = request(headers=Headers({'x-forwarded-for': '198.51.100.1'}))
        self.assertEqual(self.resolve(value, TRUSTED_PROXY_NETWORKS='127.0.0.1/32'), '127.0.0.1')

    def test_header_whitespace_and_header_name_case_are_supported(self):
        value = request(headers={'X-Forwarded-For': ' 198.51.100.1 , 10.0.0.1 '})
        self.assertEqual(self.resolve(value, TRUSTED_PROXY_NETWORKS='127.0.0.1,10.0.0.0/8'), '198.51.100.1')

    def test_resolution_does_not_change_environment(self):
        environment = {'TRUSTED_PROXY_NETWORKS': '127.0.0.1/32', 'OTHER': 'unchanged'}
        with patch.dict(os.environ, environment, clear=True):
            client_host(request(forwarded='198.51.100.1'))
            self.assertEqual(dict(os.environ), environment)

    def test_forwarded_scheme_uses_same_trusted_peer_policy(self):
        for peer, trusted, expected in (('127.0.0.1', '127.0.0.1/32', 'https'),
                                        ('203.0.113.9', '127.0.0.1/32', 'http'),
                                        ('127.0.0.1', '', 'http'),
                                        ('127.0.0.1', 'invalid', 'http'),
                                        (None, '127.0.0.1/32', 'http')):
            with self.subTest(peer=peer, trusted=trusted), patch.dict(os.environ, {'TRUSTED_PROXY_NETWORKS': trusted}, clear=True):
                self.assertEqual(request_scheme(request(peer, headers={'x-forwarded-proto': 'https'})), expected)

    def test_forwarded_scheme_rejects_noncanonical_or_duplicate_values(self):
        with patch.dict(os.environ, {'TRUSTED_PROXY_NETWORKS': '127.0.0.1'}, clear=True):
            for value in (None, '', 'HTTPS', ' https', 'https ', 'https,http', 'ftp', ['https']):
                with self.subTest(value=value):
                    self.assertEqual(request_scheme(request(headers={'x-forwarded-proto': value})), 'http')
            class Headers(dict):
                def getlist(self, name):
                    return ['https', 'https']
            self.assertEqual(request_scheme(request(headers=Headers({'x-forwarded-proto': 'https'}))), 'http')

    def test_forwarded_scheme_preserves_default_and_ignores_forwarded_host(self):
        with patch.dict(os.environ, {'TRUSTED_PROXY_NETWORKS': '127.0.0.1'}, clear=True):
            self.assertEqual(request_scheme(request(headers={'X-Forwarded-Proto': 'http'}), 'https'), 'http')
            self.assertEqual(request_scheme(request(headers={'x-forwarded-host': 'evil.test'}), 'https'), 'https')


if __name__ == '__main__':
    unittest.main()
