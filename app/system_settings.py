"""Public site presentation settings, editable only by super administrators."""
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
from threading import Lock
from time import monotonic

from app.admin import require_super_admin
from app.async_contract import transaction
from app.errors import MallError


DEFAULT_SETTINGS = {
    'site_name': '黑马商城',
    'announcement': '给日常多一点灵感',
    'catalog_page_size': 24,
    'footer_text': '学习演示项目 · 商品与支付仅用于演示',
    'language': 'zh-CN',
    'version': 0,
    'updated_at': None,
}
PUBLIC_FIELDS = ('site_name', 'announcement', 'catalog_page_size', 'footer_text', 'language', 'version', 'updated_at')
EDITABLE_FIELDS = ('site_name', 'announcement', 'catalog_page_size', 'footer_text', 'language')
SELECT_SETTINGS = f'SELECT {",".join(PUBLIC_FIELDS)} FROM system_settings WHERE id=1'
INSERT_FIELDS = ('id', *EDITABLE_FIELDS, 'version', 'updated_at', 'updated_by')
INSERT_SETTINGS = (f'INSERT INTO system_settings({",".join(INSERT_FIELDS)}) '
                   f'VALUES ({",".join("?" for _ in INSERT_FIELDS)})')
UPDATE_SETTINGS = ('UPDATE system_settings SET '
                   + ','.join(f'{field}=?' for field in EDITABLE_FIELDS)
                   + ',version=version+1,updated_at=?,updated_by=? WHERE id=1 AND version=?')

CACHE_TTL_SECONDS = 5
_CACHE_LIMIT = 128
_cache = OrderedDict()
_cache_lock = Lock()
_UNINITIALIZED = '系统设置存储尚未初始化，请升级或初始化数据库'


def _clear_cache():
    with _cache_lock:
        _cache.clear()


def _cache_key(connection):
    path = getattr(connection, 'path', None)
    if path is None or str(path) == ':memory:':
        return None
    path = Path(path).resolve()
    try:
        identity = path.stat()
    except OSError:
        # MySQL paths are stable identities derived from host/socket/database,
        # rather than files. SQLite replacements get a new inode/cache key.
        return (str(path), None)
    return (str(path), identity.st_dev, identity.st_ino)


def _in_transaction(connection):
    return (getattr(connection, 'explicit', False)
            or getattr(getattr(connection, 'connection', None), 'in_transaction', False))


def _missing_settings_table(error):
    """Recognize only this absent table through the normalized driver errors."""
    pending, seen = [error], set()
    while pending and len(seen) < 8:
        current = pending.pop()
        if not isinstance(current, BaseException) or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, sqlite3.OperationalError) and re.fullmatch(
                r'no such table: (?:main\.)?system_settings', str(current), re.IGNORECASE):
            return True
        args = current.args
        if len(args) > 1 and args[0] == 1146:
            match = re.fullmatch(r"Table '([^']+)' doesn't exist", str(args[1]), re.IGNORECASE)
            if match and match[1].rsplit('.', 1)[-1].lower() == 'system_settings':
                return True
        pending.extend((getattr(current, '__cause__', None), getattr(current, 'orig', None)))
    return False


async def _read_settings(connection):
    row = (await connection.execute(SELECT_SETTINGS)).fetchone()
    return ({field: row[field] for field in PUBLIC_FIELDS} if row
            else {field: DEFAULT_SETTINGS[field] for field in PUBLIC_FIELDS})


async def _admin_settings(connection):
    try:
        return await _read_settings(connection)
    except Exception as error:
        if _missing_settings_table(error):
            raise MallError(503, _UNINITIALIZED) from error
        raise


async def system_settings(connection):
    # WSGI requests use different threads/event loops, so protect only the
    # small cache operations with a thread lock and never hold it across await.
    key = None if _in_transaction(connection) else _cache_key(connection)
    started, token = monotonic(), object()
    if key is not None:
        with _cache_lock:
            cached = _cache.get(key)
            if cached and cached[1] > started:
                _cache.move_to_end(key)
                return dict(cached[2])
            _cache[key] = (token, 0, None)
            _cache.move_to_end(key)
            while len(_cache) > _CACHE_LIMIT:
                _cache.popitem(last=False)
    try:
        settings = await _read_settings(connection)
    except Exception as error:
        if not _missing_settings_table(error):
            raise
        settings = {field: DEFAULT_SETTINGS[field] for field in PUBLIC_FIELDS}
    if key is not None:
        with _cache_lock:
            cached = _cache.get(key)
            # Saving/eviction/reloading replaces the token. An earlier read
            # must not refill a stale value after the successful save.
            if cached and cached[0] is token:
                _cache[key] = (token, started + CACHE_TTL_SECONDS, dict(settings))
    return settings


async def admin_system_settings(user, connection):
    require_super_admin(user)
    return await _admin_settings(connection)


async def update_system_settings(payload, user, connection):
    require_super_admin(user)
    # The shared transaction guard serializes concurrent first saves in MySQL;
    # SQLite's BEGIN IMMEDIATE provides the same contract without a default row.
    async with transaction(connection):
        current = await _admin_settings(connection)
        if current['version'] != payload.version:
            raise MallError(409, '系统设置已被其他管理员修改，请刷新后重试')
        values = tuple(getattr(payload, field) for field in EDITABLE_FIELDS)
        updated_at = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        updated_by = user['id']
        if current['version'] == 0:
            await connection.execute(INSERT_SETTINGS, (1, *values, 1, updated_at, updated_by))
        else:
            result = await connection.execute(
                UPDATE_SETTINGS, (*values, updated_at, updated_by, payload.version))
            if result.rowcount != 1:
                raise MallError(409, '系统设置已被其他管理员修改，请刷新后重试')
        saved = await _admin_settings(connection)
    # Invalidation is deliberately after the transaction context commits. A
    # failed commit/rollback must neither publish nor invalidate cached data.
    key = _cache_key(connection)
    if key is not None:
        with _cache_lock:
            _cache.pop(key, None)
    return saved
