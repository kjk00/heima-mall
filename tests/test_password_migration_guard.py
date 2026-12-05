"""Migration never imports plaintext or re-hashes an existing verifier."""
import sqlite3
import unittest
from unittest.mock import patch

from app.security import hash_password, is_password_hash, verify_password
from scripts.migrate_sqlite_to_mysql import copy_snapshot


class PasswordMigrationGuardTests(unittest.TestCase):
    def connection(self):
        connection = sqlite3.connect(':memory:')
        self.addCleanup(connection.close)
        connection.execute('CREATE TABLE users(id INTEGER PRIMARY KEY,password_hash TEXT NOT NULL)')
        connection.commit()
        return connection

    def test_plaintext_is_rejected_before_target_is_touched_without_echoing_it(self):
        source = self.connection()
        secret = 'synthetic-plaintext-must-never-be-imported'
        source.execute('INSERT INTO users VALUES (1,?)', (secret,))
        source.commit()
        class UntouchableTarget:
            def execute(self, *args):
                raise AssertionError('Invalid credentials must be rejected before touching the target')
        with self.assertRaises(ValueError) as error:
            copy_snapshot(source, UntouchableTarget())
        self.assertNotIn(secret, str(error.exception))
        self.assertFalse(source.in_transaction)
        self.assertEqual(source.execute('SELECT password_hash FROM users').fetchone()[0], secret)

    def test_valid_hashes_are_copied_verbatim_without_double_hashing(self):
        source, target = self.connection(), self.connection()
        first = hash_password('synthetic-password-for-migration')
        second = hash_password('synthetic-password-for-migration')
        self.assertNotEqual(first, second)
        source.executemany('INSERT INTO users VALUES (?,?)', [(1,first),(2,second)])
        source.commit()
        with patch('scripts.migrate_sqlite_to_mysql.TABLES', ('users',)):
            self.assertEqual(copy_snapshot(source,target), {'users':2})
        self.assertEqual(target.execute('SELECT * FROM users ORDER BY id').fetchall(), [(1,first),(2,second)])
        self.assertTrue(verify_password('synthetic-password-for-migration', first))

    def test_format_check_accepts_legacy_hashes_but_not_placeholders_or_bad_digests(self):
        good = 'pbkdf2_sha256$1000$legacy-salt$' + 'a'*64
        self.assertTrue(is_password_hash(good))
        for value in (None, 123, b'broken', '', 'hash_for_test', 'test123',
                      good.replace('$1000$','$0$'), good[:-1]+'g', good.replace('legacy-salt','')):
            with self.subTest(type=type(value).__name__):
                self.assertFalse(is_password_hash(value))


if __name__ == '__main__':
    unittest.main()
