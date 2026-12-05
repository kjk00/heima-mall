import hashlib
import hmac
import secrets
import re
import time
import asyncio

SESSION_SECONDS = 7 * 24 * 60 * 60
PASSWORD_ITERATIONS = 600_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), PASSWORD_ITERATIONS).hex()
    return f'pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest}'


def password_hash_parameters(encoded):
    """Parse supported verifiers without deriving or exposing a password."""
    try:
        algorithm, rounds, salt, expected = encoded.split('$')
        rounds = int(rounds)
        if (algorithm != 'pbkdf2_sha256' or not salt
                or re.fullmatch(r'[0-9a-f]{64}', expected) is None
                or not 1 <= rounds <= 10_000_000):
            return None
        return rounds, salt, expected
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def is_password_hash(encoded):
    """Check the stored verifier format; never interpret plaintext as a hash."""
    return password_hash_parameters(encoded) is not None


def verify_password(password: str, encoded: str) -> bool:
    try:
        parameters = password_hash_parameters(encoded)
        if parameters is None:
            return False
        rounds, salt, expected = parameters
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), rounds).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session(connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    await connection.execute('DELETE FROM sessions WHERE expires_at <= ?', (now,))
    await connection.execute('INSERT INTO sessions(token_hash,user_id,expires_at) VALUES (?,?,?)', (token_hash(token), user_id, now + SESSION_SECONDS))
    return token


async def hash_password_async(password):
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(password, encoded):
    return await asyncio.to_thread(verify_password, password, encoded)

