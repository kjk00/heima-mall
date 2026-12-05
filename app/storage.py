"""Object storage for product images: MinIO (S3/OSS-compatible) with local-disk fallback.

Uploads are immutable sha256-named objects. The storefront always references
/media/<key>; the HTTP adapter streams bytes from whichever backend holds them,
so switching MinIO on/off never changes product image URLs. When MinIO is
unconfigured or unreachable, objects fall back to the local uploads directory.
"""
import logging
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from functools import partial
from itertools import islice
from pathlib import Path

from app.errors import MallError

LOGGER = logging.getLogger(__name__)
_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,199}')
_LOCKS = tuple(threading.RLock() for _ in range(64))


class _ObjectBusy(Exception):
    pass


def _key(value):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError('Invalid immutable object key')
    return value


def _sync_directory(directory):
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise OSError('Unsafe storage metadata path')
    # Keep unpublished JSON outside the directory consumed by replay workers.
    staging = path.parent.parent / '.storage-staging'
    staging.mkdir(parents=True, exist_ok=True)
    if staging.is_symlink():
        raise OSError('Unsafe storage staging path')
    with tempfile.NamedTemporaryFile(dir=staging, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(json.dumps(value, separators=(',', ':')).encode())
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
        _sync_directory(path.parent)
        _sync_directory(path.parent.parent)
    finally:
        temporary.unlink(missing_ok=True)


class LocalStorage:
    def __init__(self, root):
        self.root = Path(root)

    def put(self, key, content, content_type):
        path = self._path(key)
        self.root.mkdir(parents=True, exist_ok=True)
        # Publish the immutable object only after the entire file is durable.
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as file:
            temporary = Path(file.name)
            try:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        try:
            # Atomic publication prevents concurrent writers from replacing an
            # immutable key with different bytes.
            try:
                os.link(temporary, path)
            except FileExistsError:
                if self.get(key) != content:
                    raise MallError(409, '图片标识已对应其他内容') from None
            _sync_directory(self.root)
            _sync_directory(self.root.parent)
        finally:
            temporary.unlink(missing_ok=True)

    def _path(self, key):
        path = self.root / _key(key)
        if path.is_symlink():
            raise OSError('Unsafe storage object path')
        return path

    def get(self, key):
        path = self._path(key)
        try:
            descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, 'rb') as file:
            return file.read()

    def exists(self, key):
        return self.get(key) is not None

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)
        if self.root.exists():
            _sync_directory(self.root)


class MinioStorage:
    def __init__(self, endpoint, access_key, secret_key, bucket, secure=False,
                 connect_timeout=1.0, read_timeout=2.0):
        from minio import Minio
        import urllib3
        if not 0 < connect_timeout <= 30 or not 0 < read_timeout <= 30:
            raise ValueError('对象存储连接/读取超时必须大于0且不超过30秒')
        transport = urllib3.PoolManager(
            timeout=urllib3.Timeout(connect=connect_timeout, read=read_timeout),
            retries=urllib3.Retry(total=0, connect=0, read=0, redirect=0, status=0),
            maxsize=8)
        self.client = Minio(endpoint, access_key=access_key, secret_key=secret_key,
                            secure=secure, http_client=transport)
        self.bucket = bucket
        if not self.client.bucket_exists(bucket):
            self.client.make_bucket(bucket)

    def put(self, key, content, content_type):
        import io
        self.client.put_object(self.bucket, key, io.BytesIO(content), length=len(content), content_type=content_type)

    def get(self, key):
        from minio.error import S3Error
        try:
            response = self.client.get_object(self.bucket, key)
        except S3Error as error:
            if error.code == 'NoSuchKey':
                return None
            raise
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    def exists(self, key):
        from minio.error import S3Error
        try:
            self.client.stat_object(self.bucket, key)
            return True
        except S3Error as error:
            if error.code == 'NoSuchKey':
                return False
            raise

    def delete(self, key):
        self.client.remove_object(self.bucket, key)


class ObjectStorage:
    def __init__(self, root, primary=None, primary_factory=None):
        self.local = LocalStorage(root)
        self.primary = primary
        self._primary_factory = primary_factory
        self._connect_lock = threading.Lock()
        self._reconcile_lock = threading.Lock()
        self.disabled_until = 0.0
        self.warned_until = 0.0

    @classmethod
    def from_environment(cls, root):
        endpoint = os.getenv('OSS_ENDPOINT', '').strip()
        access = os.getenv('OSS_ACCESS_KEY', '').strip()
        secret = os.getenv('OSS_SECRET_KEY', '').strip()
        factory = None
        if endpoint and access and secret:
            # Keep the original configuration even if the initial connection
            # fails, so subsequent requests can recover without restarting.
            factory = partial(MinioStorage, endpoint, access, secret, os.getenv('OSS_BUCKET', 'heima-mall'),
                              secure=os.getenv('OSS_SECURE', '0') == '1',
                              connect_timeout=float(os.getenv('OSS_CONNECT_TIMEOUT_SECONDS', '1')),
                              read_timeout=float(os.getenv('OSS_READ_TIMEOUT_SECONDS', '2')))
        instance = cls(root, primary_factory=factory)
        instance._healthy()
        return instance

    def _trip(self):
        now = time.monotonic()
        if now >= self.warned_until:
            LOGGER.warning('MinIO对象存储暂时不可用，图片已降级为本地磁盘存储')
            self.warned_until = now + 30
        self.disabled_until = now + 5

    @property
    def _remote_configured(self):
        return self.primary is not None or self._primary_factory is not None

    def _metadata(self, directory, key):
        path = self.local.root / directory / _key(key)
        if path.parent.is_symlink() or path.is_symlink():
            raise OSError('Unsafe storage metadata path')
        return path

    def _deleted(self, key):
        return self._metadata('.storage-deleted', key).is_file()

    @contextmanager
    def _guard(self, key, *, required=True, blocking=True):
        """Bounded thread locks plus file locks shared by worker processes."""
        import fcntl
        digest = hashlib.sha256((str(self.local.root.resolve()) + '/' + _key(key)).encode()).digest()
        index = int.from_bytes(digest[:2], 'big') % len(_LOCKS)
        lock = _LOCKS[index]
        if not lock.acquire(blocking=blocking):
            raise _ObjectBusy('Storage object is in use')
        try:
            descriptor = None
            try:
                directory = self.local.root / '.storage-locks'
                directory.mkdir(parents=True, exist_ok=True)
                if directory.is_symlink():
                    raise OSError('Unsafe storage lock directory')
                descriptor = os.open(directory / str(index), os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
                fcntl.flock(descriptor, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except OSError as error:
                if descriptor is not None:
                    os.close(descriptor)
                    descriptor = None
                if not blocking and isinstance(error, BlockingIOError):
                    raise _ObjectBusy('Storage object is in use') from None
                if required:
                    raise
            try:
                yield descriptor is not None
            finally:
                if descriptor is not None:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                    os.close(descriptor)
        finally:
            lock.release()

    def _record(self, key, operation, **values):
        _atomic_json(self._metadata('.storage-pending', key), {'operation': operation, **values})

    def _clear_record(self, key):
        path = self._metadata('.storage-pending', key)
        if path.exists():
            path.unlink()
            _sync_directory(path.parent)

    @staticmethod
    def _unavailable():
        return MallError(503, '图片存储暂时不可用，请稍后重试')

    def _healthy(self):
        if time.monotonic() < self.disabled_until:
            return False
        if self.primary is not None:
            return True
        if self._primary_factory is None or not self._connect_lock.acquire(blocking=False):
            return False
        try:
            # Another request may have connected (or failed) before we acquired
            # the lock. Requests arriving during a retry use local storage.
            if time.monotonic() < self.disabled_until:
                return False
            if self.primary is None:
                try:
                    self.primary = self._primary_factory()
                except Exception:
                    self._trip()
            return self.primary is not None
        finally:
            self._connect_lock.release()

    def put(self, key, content, content_type='application/octet-stream'):
        _key(key)
        try:
            with self._guard(key):
                if self._deleted(key):
                    raise MallError(409, '图片已删除，请使用新的图片标识')
                # A local copy and retry intent must be durable before the
                # primary can publish a successful new upload.
                self.local.put(key, content, content_type)
                if not self._remote_configured:
                    return key
                self._record(key, 'put', content_type=content_type, size=len(content),
                             sha256=hashlib.sha256(content).hexdigest())
                if self._healthy():
                    try:
                        self.primary.put(key, content, content_type)
                    except Exception:
                        self._trip()
                    else:
                        self._clear_record(key)
                return key
        except OSError:
            raise self._unavailable() from None

    def get(self, key):
        _key(key)
        healthy = self._healthy()
        try:
            with self._guard(key, required=False) as can_cache:
                if self._deleted(key):
                    return None
                local_error = False
                try:
                    data = self.local.get(key)
                except OSError:
                    data, local_error = None, True
                if data is not None:
                    return data
                if healthy:
                    try:
                        data = self.primary.get(key)
                    except Exception:
                        self._trip()
                        raise self._unavailable() from None
                    if data is not None:
                        if can_cache:
                            try:
                                self.local.put(key, data, 'application/octet-stream')
                            except (OSError, MallError):
                                LOGGER.warning('远端图片可读，本地副本暂时无法写入')
                        return data
                    if not local_error:
                        return None
                if self._remote_configured or local_error:
                    raise self._unavailable()
                return None
        except OSError:
            raise self._unavailable() from None

    def exists(self, key):
        return self.get(key) is not None

    def delete(self, key):
        _key(key)
        try:
            with self._guard(key):
                # Retain tombstones after remote deletion: delayed uploads and
                # restart recovery must never resurrect a deleted image URL.
                _atomic_json(self._metadata('.storage-deleted', key), {'deleted': True})
                if self._remote_configured:
                    self._record(key, 'delete')
                self.local.delete(key)
                if self._remote_configured and self._healthy():
                    try:
                        self.primary.delete(key)
                    except Exception:
                        self._trip()
                    else:
                        self._clear_record(key)
                elif not self._remote_configured:
                    self._clear_record(key)
        except OSError:
            raise self._unavailable() from None

    def reconcile_pending(self, limit=16):
        """Replay at most limit durable intents; suitable for asyncio.to_thread.

        Stop on the first failure. Immutable writes and per-key file locks make
        overlapping worker/restart retries safe. Never scan the upload tree.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('补传批量必须是1到100之间的整数')
        stats = dict(processed=0, uploaded=0, deleted=0, failed=0, skipped=0,
                     more_pending=False, available=False)
        if not self._reconcile_lock.acquire(blocking=False):
            stats['skipped'] = 1
            return stats
        try:
            directory = self.local.root / '.storage-pending'
            if directory.is_symlink():
                raise OSError('Unsafe storage pending directory')
            try:
                with os.scandir(directory) as entries:
                    pending = list(islice(entries, limit + 1))
            except FileNotFoundError:
                pending = []
            stats['more_pending'] = bool(pending)
            stats['available'] = self._healthy()
            if not stats['available']:
                return stats
            for entry in pending[:limit]:
                stats['processed'] += 1
                try:
                    key = _key(entry.name)
                    with self._guard(key, blocking=False):
                        path = self._metadata('.storage-pending', key)
                        try:
                            with path.open('rb') as file:
                                record = json.loads(file.read(4097))
                        except FileNotFoundError:
                            stats['skipped'] += 1
                            continue
                        if self._deleted(key):
                            self.local.delete(key)
                            self.primary.delete(key)
                            operation = 'deleted'
                        elif record['operation'] == 'put':
                            content = self.local.get(key)
                            if (content is None or len(content) != record['size'] or
                                    hashlib.sha256(content).hexdigest() != record['sha256']):
                                raise OSError('Pending local copy is missing or changed')
                            self.primary.put(key, content, record['content_type'])
                            operation = 'uploaded'
                        else:
                            raise ValueError('Invalid storage retry operation')
                        self._clear_record(key)
                        stats[operation] += 1
                except _ObjectBusy:
                    stats['skipped'] += 1
                except Exception:
                    stats['failed'] += 1
                    self._trip()
                    stats['available'] = False
                    return stats
            stats['more_pending'] = len(pending) > limit or stats['skipped'] > 0
            return stats
        except OSError:
            stats['failed'] += 1
            return stats
        finally:
            self._reconcile_lock.release()

    @staticmethod
    def url(key):
        return '/media/' + key
