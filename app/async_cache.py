"""Awaitable Redis catalog caching with bounded stampede waits and failover."""
import asyncio
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import random
import secrets
import sqlite3
import time
from app.cache import CacheUnavailable
from app.errors import MallError
from sqlalchemy.exc import SQLAlchemyError

LOGGER = logging.getLogger(__name__)


class AsyncRedisBackend:
    def __init__(self, url):
        from redis.asyncio import Redis
        from redis.asyncio.retry import Retry
        from redis.backoff import NoBackoff
        from redis.exceptions import RedisError
        self.errors = RedisError
        self.client = Redis.from_url(url, decode_responses=True, max_connections=64,
            socket_connect_timeout=0.1, socket_timeout=0.1,
            retry=Retry(NoBackoff(), 0), retry_on_timeout=False)

    async def command(self, method, *args, **kwargs):
        try:
            return await getattr(self.client, method)(*args, **kwargs)
        except (self.errors, UnicodeError) as error:
            raise CacheUnavailable() from error

    async def get(self, key):
        return await self.command('get', key)

    async def put(self, key, value, ttl):
        return await self.command('set', key, value, ex=ttl)

    async def acquire(self, key, token):
        return await self.command('set', key, token, nx=True, ex=5)

    async def release(self, key, token):
        return await self.command('eval',
            "if redis.call('GET',KEYS[1]) == ARGV[1] then return redis.call('DEL',KEYS[1]) else return 0 end", 1, key, token)

    async def close(self):
        await self.client.aclose()


class AsyncCatalogCache:
    OPERATIONS = frozenset({'product','products','categories','store','stores'})

    def __init__(self, path, backend=None, ttl=30):
        if not 1 <= ttl <= 3600:
            raise ValueError('REDIS_CACHE_TTL_SECONDS必须为1–3600秒')
        self.backend, self.ttl = backend, ttl
        self.namespace = 'heima:catalog:' + hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:32]
        self.locks = [asyncio.Lock() for _ in range(128)]
        self.disabled_until = 0
        self.read_limit = int(os.getenv('CATALOG_READ_CONCURRENCY', '8'))
        self.read_wait = float(os.getenv('CATALOG_READ_QUEUE_SECONDS', '0.2'))
        self.snapshot_ttl = float(os.getenv('CATALOG_SNAPSHOT_SECONDS', '300'))
        if not 1 <= self.read_limit <= 64 or not 0 < self.read_wait <= 5 or not 0 <= self.snapshot_ttl <= 3600:
            raise ValueError('商品浏览兜底配置无效')
        self.read_limit = min(self.read_limit, max(1, int(os.getenv('DB_POOL_SIZE', '32')) - 2))
        self.admission = asyncio.Semaphore(self.read_limit)
        self.snapshots = OrderedDict()
        self.snapshot_bytes = 0
        self.stats = {'snapshot_reads': 0, 'read_rejected': 0, 'database_failures': 0}

    @classmethod
    def from_environment(cls, path):
        url = os.getenv('REDIS_URL','').strip()
        backend = AsyncRedisBackend(url) if url else None
        return cls(path, backend, int(os.getenv('REDIS_CACHE_TTL_SECONDS','30')))

    def trip(self):
        if time.monotonic() >= self.disabled_until:
            LOGGER.warning('异步Redis缓存不可用，已回源数据库')
        self.disabled_until = time.monotonic() + 2

    async def cached(self, key):
        raw = await self.backend.get(key)
        if raw is None:
            return None
        try:
            envelope = json.loads(raw)
            if isinstance(envelope,dict) and envelope.get('format') == 1 and isinstance(envelope.get('value'),(dict,list)):
                return envelope['value']
        except (ValueError,TypeError):
            pass
        return None

    def _snapshot_key(self, operation, arguments):
        # Explicitly public operations only. Never retain auth, carts, or orders.
        return hashlib.sha256(json.dumps([operation, arguments], sort_keys=True,
            ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()

    def _remember(self, key, value):
        if not self.snapshot_ttl:
            return
        raw = json.dumps(value, ensure_ascii=False).encode()
        if len(raw) > 1024 * 1024:
            return
        old = self.snapshots.pop(key, None)
        if old:
            self.snapshot_bytes -= old[3]
        self.snapshots[key] = (time.monotonic(), datetime.now(timezone.utc).isoformat(),
                               deepcopy(value), len(raw))
        self.snapshot_bytes += len(raw)
        while len(self.snapshots) > 128 or self.snapshot_bytes > 16 * 1024 * 1024:
            _, removed = self.snapshots.popitem(last=False)
            self.snapshot_bytes -= removed[3]

    def _fallback(self, key, reason, on_degraded):
        saved = self.snapshots.get(key)
        if not saved or time.monotonic() - saved[0] > self.snapshot_ttl:
            raise MallError(503, '商品服务暂时不可用，请稍后重试')
        metadata = dict(read_only=True, snapshot_at=saved[1], reason=reason)
        value = deepcopy(saved[2])
        if isinstance(value, dict):
            value['_fallback'] = metadata
            for item in value.get('items', [value]):
                if isinstance(item, dict) and 'stock' in item:
                    item.update(stock=0, read_only=True)
        if on_degraded:
            on_degraded(metadata)
        self.stats['snapshot_reads'] += 1
        return value

    async def read(self, connection, operation, arguments, loader, *, on_degraded=None):
        if operation not in self.OPERATIONS:
            return await loader()
        # Store(s) may contain optional personalization; snapshot only known
        # anonymous product/category payloads, with exact query separation.
        key = self._snapshot_key(operation, arguments) if operation in {'categories', 'products', 'product'} else None
        acquired = False
        try:
            try:
                async with asyncio.timeout(self.read_wait):
                    await self.admission.acquire()
                acquired = True
            except TimeoutError:
                self.stats['read_rejected'] += 1
                if key is not None:
                    return self._fallback(key, 'catalog_busy', on_degraded)
                raise MallError(503, '商品查询繁忙，请稍后重试')
            try:
                value = await self._read(connection, operation, arguments, loader)
            except (sqlite3.OperationalError, SQLAlchemyError, TimeoutError):
                self.stats['database_failures'] += 1
                if key is not None:
                    return self._fallback(key, 'database_unavailable', on_degraded)
                raise
            except MallError:
                # A confirmed 404/removal must not later be resurrected from a snapshot.
                if key is not None:
                    removed = self.snapshots.pop(key, None)
                    if removed:
                        self.snapshot_bytes -= removed[3]
                raise
            if key is not None:
                self._remember(key, value)
            return value
        finally:
            if acquired:
                self.admission.release()

    async def _read(self, connection, operation, arguments, loader):
        if operation not in self.OPERATIONS or self.backend is None or time.monotonic() < self.disabled_until:
            return await loader()
        state = (await connection.execute('SELECT generation,revision FROM catalog_cache_state WHERE id=1')).fetchone()
        digest = hashlib.sha256(json.dumps([operation,arguments],sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        key = f'{self.namespace}:{state["generation"]}:r{state["revision"]}:{digest}'
        try:
            cached = await self.cached(key)
            if cached is not None:
                return cached
        except CacheUnavailable:
            self.trip()
            return await loader()
        lock = self.locks[int(digest[:8],16) % len(self.locks)]
        try:
            async with asyncio.timeout(0.2):
                await lock.acquire()
        except TimeoutError:
            return await loader()
        try:
            try:
                cached = await self.cached(key)
                if cached is not None:
                    return cached
                token = secrets.token_hex(16)
                acquired = await self.backend.acquire(key+':lock',token)
            except CacheUnavailable:
                self.trip()
                return await loader()
            if not acquired:
                deadline = time.monotonic()+0.2
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.01)
                    try:
                        cached = await self.cached(key)
                    except CacheUnavailable:
                        self.trip()
                        break
                    if cached is not None:
                        return cached
                return await loader()
            try:
                value = await loader()
                try:
                    await self.backend.put(key,json.dumps({'format':1,'value':value},ensure_ascii=False),
                        self.ttl+random.randint(0,max(1,self.ttl//5)))
                except CacheUnavailable:
                    self.trip()
                return value
            finally:
                try:
                    await self.backend.release(key+':lock',token)
                except CacheUnavailable:
                    self.trip()
        finally:
            lock.release()

    async def close(self):
        if self.backend:
            await self.backend.close()
