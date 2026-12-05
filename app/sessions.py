"""Optional Redis metadata for database-authoritative cookie sessions.

No Redis entry grants access by itself. Callers must still check the persisted
session, its scope and expiry, and the current active user on every request.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time

from app.cache import RedisBackend

LOGGER = logging.getLogger(__name__)
REQUEST_TIMEOUT = 0.1
CIRCUIT_SECONDS = 30
MAX_JSON_BYTES = 1024
CLIENTS = frozenset({'', 'web', 'admin-store', 'admin-super'})
_TOKEN_HASH = re.compile(r'[0-9a-fA-F]{64}', re.ASCII)
_FIELDS = frozenset({'user_id', 'client', 'expires_at'})
_ENVELOPE_FIELDS = _FIELDS | {'v', 'kind'}
_MAX_USER_ID = (1 << 63) - 1
_MAX_TIMESTAMP = 253402300799  # Last representable UTC second in year 9999.


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError('Duplicate field')
        result[name] = value
    return result


class SessionStore:
    """Awaitable, bounded Redis access; failures only cause database fallback.

    ``asynchronous=False`` adapts the existing synchronous Redis client using
    its own executor, which survives WSGI's per-request ``asyncio.run`` loops.
    A timed-out worker cannot be killed, so its socket timeouts remain enabled
    and only eight synchronous calls may run at once.
    """

    def __init__(self, database_path, backend=None, *, asynchronous=False,
                 clock=None, monotonic=None):
        self.backend = backend
        self.asynchronous = bool(asynchronous)
        path = str(Path(database_path).resolve())
        self.namespace = 'heima:session:' + hashlib.sha256(path.encode()).hexdigest()
        self._clock = time.time if clock is None else clock
        self._monotonic = time.monotonic if monotonic is None else monotonic
        self._lock = threading.Lock()
        self._sync_slots = threading.BoundedSemaphore(8)
        self._executor = (ThreadPoolExecutor(max_workers=8, thread_name_prefix='session-redis')
                          if backend is not None and not self.asynchronous else None)
        self._disabled_until = 0.0
        self._closed = False
        self._configured = backend is not None
        self._healthy = None
        self._stats = dict(hits=0, misses=0, failures=0, writes=0)

    @classmethod
    def from_environment(cls, database_path, *, asynchronous=False):
        # An explicitly empty session setting disables Redis even when the
        # public catalog cache uses REDIS_URL. Never log either URI.
        url = os.environ.get('SESSION_REDIS_URL', os.getenv('REDIS_URL', '')).strip()
        backend = None
        failed = False
        if url:
            try:
                if asynchronous:
                    # Keep the optional SQLAlchemy/async cache dependencies out
                    # of the ordinary WSGI import path when Redis is disabled.
                    from app.async_cache import AsyncRedisBackend
                    backend = AsyncRedisBackend(url)
                else:
                    backend = RedisBackend(url)
            except Exception:
                failed = True
                LOGGER.warning('session_cache_configuration_failed fallback=database')
        store = cls(database_path, backend, asynchronous=asynchronous)
        store._configured = bool(url)
        if failed:
            store._healthy = False
            store._stats['failures'] = 1
        return store

    def _key(self, token_hash):
        if type(token_hash) is not str or _TOKEN_HASH.fullmatch(token_hash) is None:
            return None
        return self.namespace + ':' + token_hash.lower()

    def _metadata(self, value):
        if type(value) is not dict or value.keys() != _FIELDS:
            return None
        user_id, client, expires_at = (value['user_id'], value['client'], value['expires_at'])
        if (type(user_id) is not int or not 0 < user_id <= _MAX_USER_ID
                or type(client) is not str or client not in CLIENTS
                or type(expires_at) is not int or not 0 < expires_at <= _MAX_TIMESTAMP
                or expires_at <= self._clock()):
            return None
        return dict(user_id=user_id, client=client, expires_at=expires_at)

    def _decode(self, raw):
        if type(raw) not in (str, bytes) or len(raw) > MAX_JSON_BYTES:
            return None
        try:
            if type(raw) is bytes:
                raw = raw.decode('utf-8', errors='strict')
            if len(raw.encode('utf-8')) > MAX_JSON_BYTES:
                return None
            value = json.loads(raw, object_pairs_hook=_unique_object)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            return None
        if (type(value) is not dict or value.keys() != _ENVELOPE_FIELDS
                or type(value.get('v')) is not int or value['v'] != 1
                or value.get('kind') != 'legacy'):
            return None
        return self._metadata({name: value[name] for name in _FIELDS})

    def _ready(self):
        with self._lock:
            return (not self._closed and self.backend is not None
                    and self._monotonic() >= self._disabled_until)

    def _count(self, name):
        with self._lock:
            self._stats[name] += 1

    def _trip(self):
        with self._lock:
            now = self._monotonic()
            warn = now >= self._disabled_until
            if warn:
                self._disabled_until = now + CIRCUIT_SECONDS
            self._healthy = False
            self._stats['failures'] += 1
        if warn:
            LOGGER.warning('session_cache_unavailable fallback=database circuit_seconds=30')

    def _succeeded(self):
        with self._lock:
            if self._monotonic() >= self._disabled_until:
                self._healthy = True

    async def _execute(self, method, *arguments):
        try:
            if method == 'close':
                target = getattr(self.backend, 'close', None)
                if target is None:
                    target = self.backend.client.close
            elif method == 'delete':
                target = self.backend.command
                arguments = ('delete', *arguments)
            else:
                target = getattr(self.backend, method)
            async with asyncio.timeout(REQUEST_TIMEOUT):
                if self.asynchronous:
                    result = await target(*arguments)
                else:
                    if not self._sync_slots.acquire(blocking=False):
                        raise TimeoutError()
                    try:
                        future = self._executor.submit(target, *arguments)
                    except BaseException:
                        self._sync_slots.release()
                        raise
                    # This callback belongs to the real worker future: caller
                    # cancellation must not release a still-running worker's
                    # slot, nor leak a slot when a queued future is cancelled.
                    future.add_done_callback(lambda finished: self._sync_slots.release())
                    result = await asyncio.wrap_future(future)
            self._succeeded()
            return True, result
        except asyncio.CancelledError:
            raise
        except Exception:
            # Redis exceptions can contain credentials, hosts and raw tokens.
            # Keep both log text and returned diagnostics entirely structural.
            self._trip()
            return False, None

    async def get(self, token_hash):
        key = self._key(token_hash)
        if key is None or not self._ready():
            self._count('misses')
            return None
        success, raw = await self._execute('get', key)
        value = self._decode(raw) if success else None
        self._count('hits' if value is not None else 'misses')
        return value

    async def put(self, token_hash, metadata):
        key = self._key(token_hash)
        value = self._metadata(metadata)
        if key is None or value is None or not self._ready():
            return False
        # Never replace the persisted deadline with another seven-day window.
        ttl = math.floor(value['expires_at'] - self._clock())
        if ttl < 1:
            return False
        envelope = dict(v=1, kind='legacy', **value)
        raw = json.dumps(envelope, ensure_ascii=True, separators=(',', ':'), allow_nan=False)
        if len(raw.encode('utf-8')) > MAX_JSON_BYTES:
            return False
        success, result = await self._execute('put', key, raw, ttl)
        if success and (result is True or type(result) in (str, bytes) and result in ('OK', b'OK')):
            self._count('writes')
            return True
        if success:
            self._trip()
        return False

    async def delete(self, token_hash):
        key = self._key(token_hash)
        if key is None or not self._ready():
            return False
        success, deleted = await self._execute('delete', key)
        # Missing keys are also a successfully completed, idempotent deletion.
        if success and type(deleted) is int and deleted in (0, 1):
            return True
        if success:
            self._trip()
        return False

    async def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            if self.backend is not None:
                await self._execute('close')
        finally:
            if self._executor is not None:
                self._executor.shutdown(wait=False, cancel_futures=True)

    def snapshot(self):
        with self._lock:
            status = ('closed' if self._closed else 'disabled' if not self._configured
                else 'degraded' if self._healthy is False else 'not_checked'
                if self._healthy is None else 'available')
            return dict(mode='redis' if self._configured else 'database',
                        status=status, **self._stats)


def from_environment(database_path, *, asynchronous=False):
    return SessionStore.from_environment(database_path, asynchronous=asynchronous)
