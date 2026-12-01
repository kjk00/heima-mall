"""Keep the enterprise Cookie gate strict without depending on header order."""
from http.cookies import SimpleCookie
import unittest
from unittest.mock import patch

import scripts.enterprise_quality as enterprise_quality


class EnterpriseCookieGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        enterprise_quality.AcceptanceTests.setUpClass()

    def setUp(self):
        self.gate = enterprise_quality.AcceptanceTests(
            'test_session_cookie_secure_flags_and_logout_revocation')
        self.addCleanup(self.gate.doCleanups)
        self.gate.setUp()

    @staticmethod
    def session_headers(headers, transform):
        result = []
        for name, value in headers:
            cookies = SimpleCookie()
            if name.lower() == 'set-cookie':
                cookies.load(value)
            if 'heima_session' in cookies:
                value = transform(cookies['heima_session'])
            result.append((name, value))
        return result

    def run_gate(self, transform=lambda headers: headers):
        login = self.gate.client.login

        def transformed_login(*args, **kwargs):
            response = login(*args, **kwargs)
            self.assertEqual(response['status'], 200)
            response['headers'] = transform(response['headers'])
            return response

        with patch.object(self.gate.client, 'login', side_effect=transformed_login):
            self.gate.test_session_cookie_secure_flags_and_logout_revocation()

    def test_real_secure_session_after_three_cookie_deletions_passes(self):
        def inspect(headers):
            cookies = []
            for name, value in headers:
                if name.lower() == 'set-cookie':
                    parsed = SimpleCookie()
                    parsed.load(value)
                    cookies.extend(parsed.items())
            self.assertEqual([name for name, _ in cookies], [
                'heima_access', 'heima_refresh', 'heima_wechat_state',
                'heima_session'])
            self.assertTrue(all(cookie['max-age'] == '0'
                                for _, cookie in cookies[:-1]))
            session = cookies[-1][1]
            self.assertTrue(session.value)
            self.assertTrue(session['secure'])
            return headers

        self.run_gate(inspect)

    def test_header_order_and_case_do_not_change_gate(self):
        self.run_gate(lambda headers: [
            ('sEt-CoOkIe' if name.lower() == 'set-cookie' else name, value)
            for name, value in reversed(headers)])

    def test_missing_session_rejected_even_with_secure_other_cookies(self):
        def without_session(headers):
            return [(name, value + '; Secure')
                    if name.lower() == 'set-cookie' else (name, value)
                    for name, value in headers
                    if not (name.lower() == 'set-cookie'
                            and value.startswith('heima_session='))]

        with self.assertRaises(AssertionError):
            self.run_gate(without_session)

    def test_similar_cookie_name_cannot_replace_session(self):
        with self.assertRaises(AssertionError):
            self.run_gate(lambda headers: self.session_headers(
                headers, lambda cookie: cookie.OutputString().replace(
                    'heima_session=', 'heima_session_backup=', 1)))

    def test_each_missing_security_attribute_is_rejected(self):
        for attribute in ('httponly', 'secure', 'samesite', 'path'):
            def remove(cookie):
                cookie[attribute] = ''
                return cookie.OutputString()

            with self.subTest(attribute=attribute), self.assertRaises(AssertionError):
                self.run_gate(lambda headers: self.session_headers(headers, remove))

    def test_wrong_samesite_or_path_is_rejected(self):
        for attribute, value in (('samesite', 'strict'), ('samesite', 'none'),
                                 ('path', '/api'), ('path', '/api/auth')):
            def change(cookie):
                cookie[attribute] = value
                return cookie.OutputString()

            with self.subTest(attribute=attribute, value=value), self.assertRaises(AssertionError):
                self.run_gate(lambda headers: self.session_headers(headers, change))

    def test_secure_text_in_value_cannot_replace_secure_flag(self):
        def spoof(cookie):
            cookie['secure'] = ''
            value = 'Secure-' + cookie.value
            cookie.set(cookie.key, value, value)
            return cookie.OutputString()

        with self.assertRaises(AssertionError):
            self.run_gate(lambda headers: self.session_headers(headers, spoof))

    def test_secure_unrelated_cookie_cannot_hide_insecure_session(self):
        def insecure_session(cookie):
            cookie['secure'] = ''
            return cookie.OutputString()

        def misleading_headers(headers):
            return [('Set-Cookie', 'unrelated=value; HttpOnly; Secure; '
                     'SameSite=Lax; Path=/; Max-Age=600')] + self.session_headers(
                         headers, insecure_session)

        with self.assertRaises(AssertionError):
            self.run_gate(misleading_headers)

    def test_empty_session_value_is_rejected(self):
        def empty(cookie):
            cookie.set(cookie.key, '', '""')
            return cookie.OutputString()

        with self.assertRaises(AssertionError):
            self.run_gate(lambda headers: self.session_headers(headers, empty))

    def test_nonpositive_or_missing_max_age_is_rejected(self):
        for value in ('0', '-1', ''):
            def expire(cookie):
                cookie['max-age'] = value
                return cookie.OutputString()

            with self.subTest(max_age=value), self.assertRaises(AssertionError):
                self.run_gate(lambda headers: self.session_headers(headers, expire))

    def test_duplicate_session_cookie_is_rejected(self):
        def duplicate(headers):
            session = next(value for name, value in headers
                           if name.lower() == 'set-cookie'
                           and value.startswith('heima_session='))
            cookies = SimpleCookie()
            cookies.load(session)
            cookies['heima_session']['secure'] = ''
            return headers + [('Set-Cookie', cookies['heima_session'].OutputString())]

        with self.assertRaises(AssertionError):
            self.run_gate(duplicate)


if __name__ == '__main__':
    unittest.main()
