"""Private MySQL/media snapshots and guarded recovery checks, never a production restore."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.config import load_environment
from app.mysql import MySQLDatabase

FORMAT = 'heima-private-backup-v1'
BACKUP_NAME = re.compile(r'backup-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}')
ISOLATED_NAME = re.compile(r'heima_restore_[a-zA-Z0-9_]{1,48}')
UUID = re.compile(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}')
REQUIRED_TABLES = ('users', 'products', 'orders', 'order_items', 'sessions', 'stores')


class BackupError(RuntimeError):
    """Only fixed, non-secret messages may be surfaced from this tool."""


def private_directory(path):
    path = Path(path).absolute()
    if '..' in path.parts:
        raise BackupError('目标路径不能含上级目录跳转')
    for parent in (*reversed(path.parents), path):
        if parent.is_symlink():
            raise BackupError('目标路径不能含符号链接')
        if not parent.exists():
            parent.mkdir(mode=0o700)
    if not path.is_dir():
        raise BackupError('目标必须是目录')
    path.chmod(0o700)
    return path


def private_file(path):
    path = Path(path)
    private_directory(path.parent)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(descriptor, 'wb')


def safe_relative(value):
    if not isinstance(value, str) or not value or chr(92) in value:
        raise BackupError('备份含不安全文件路径')
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {'', '.', '..'} for part in value.split('/')):
        raise BackupError('备份含不安全文件路径')
    return Path(*path.parts)


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def regular_files(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise BackupError('备份或媒体源必须是普通目录')
    files = []
    for directory, directories, names in os.walk(root, followlinks=False):
        for name in (*directories, *names):
            mode = (Path(directory) / name).lstat().st_mode
            if stat.S_ISLNK(mode) or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise BackupError('备份或媒体中不能有链接、设备或特殊文件')
        files.extend(Path(directory) / name for name in names)
    return sorted(files)


def copy_private(source, destination):
    descriptor = os.open(source, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(descriptor, 'rb') as reader, private_file(destination) as writer:
        before = os.fstat(reader.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise BackupError('只允许备份普通媒体文件')
        shutil.copyfileobj(reader, writer, 1024 * 1024)
        writer.flush()
        os.fsync(writer.fileno())
        after = os.fstat(reader.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise BackupError('媒体文件在复制时变化，请暂停媒体变更后重试')


def copy_tree(source, destination):
    private_directory(destination)
    for path in regular_files(source):
        copy_private(path, Path(destination) / path.relative_to(source))


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def sync_tree(root):
    for directory, _, _ in os.walk(root, topdown=False):
        sync_directory(directory)


def option_value(value):
    value = str(value)
    if chr(0) in value:
        raise BackupError('数据库配置含不支持的字符')
    escaped = {92: chr(92) * 2, 34: chr(92) + '"', 10: chr(92) + 'n',
               13: chr(92) + 'r', 9: chr(92) + 't'}
    value = ''.join(escaped.get(ord(character), character) for character in value)
    return '"' + value + '"'


@contextmanager
def credential_file(settings):
    with tempfile.TemporaryDirectory(prefix='heima-backup-client-') as directory:
        root = private_directory(Path(directory).resolve())
        path = root / 'client.cnf'
        entries = {'user': settings.user, 'password': settings.password,
                   'host': settings.host, 'port': settings.port,
                   'default-character-set': 'utf8mb4', 'connect-timeout': 5}
        entries['protocol'] = 'SOCKET' if settings.socket else 'TCP'
        if settings.socket:
            entries['socket'] = settings.socket
        with private_file(path) as stream:
            stream.write(('[client]\n' + ''.join(key + '=' + option_value(value) + '\n'
                                                 for key, value in entries.items())).encode())
        yield path


def client_environment():
    return {key: value for key, value in os.environ.items()
            if not (key.startswith(('MYSQL_', 'RESTORE_MYSQL_', 'OSS_'))
                    or key in {'MYSQL_PWD', 'MYSQL_TEST_LOGIN_FILE'})}


def run_client(binary, defaults, arguments, *, input_file=None, output_file=None, timeout=1800):
    try:
        result = subprocess.run([str(binary), '--defaults-file=' + str(defaults), '--no-login-paths',
                                 *arguments], stdin=input_file,
                                stdout=output_file if output_file is not None else subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=client_environment(),
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise BackupError('数据库客户端不可用或超时；未完成的备份不能用于恢复') from None
    if result.returncode:
        raise BackupError('数据库客户端失败；请在受限运维环境检查配置与权限')
    return result.stdout.decode('utf-8').strip() if output_file is None else ''


def query(binary, defaults, sql, database=None):
    arguments = ['--batch', '--skip-column-names']
    if database:
        arguments.append('--database=' + database)
    return run_client(binary, defaults, [*arguments, '--execute=' + sql], timeout=30)


def server_uuid(binary, defaults):
    identity = query(binary, defaults, 'SELECT @@server_uuid')
    if not UUID.fullmatch(identity):
        raise BackupError('无法确认MySQL实例标识，已停止操作')
    return identity.lower()


def object_store_snapshot(destination, local_only=False):
    endpoint, access, secret = (os.getenv(key, '').strip()
                                for key in ('OSS_ENDPOINT', 'OSS_ACCESS_KEY', 'OSS_SECRET_KEY'))
    if local_only:
        return {'coverage': 'excluded-by-operator', 'objects': 0}
    if not any((endpoint, access, secret)):
        return {'coverage': 'not-configured', 'objects': 0}
    if not all((endpoint, access, secret)):
        raise BackupError('对象存储配置不完整；不能声明媒体备份完整')
    try:
        from minio import Minio
        import urllib3
        connect = float(os.getenv('OSS_CONNECT_TIMEOUT_SECONDS', '1'))
        read = float(os.getenv('OSS_READ_TIMEOUT_SECONDS', '2'))
        if not 0 < connect <= 30 or not 0 < read <= 30:
            raise BackupError('对象存储连接/读取超时必须大于0且不超过30秒')
        transport = urllib3.PoolManager(timeout=urllib3.Timeout(connect=connect, read=read),
            retries=urllib3.Retry(total=0, connect=0, read=0, redirect=0, status=0))
        client = Minio(endpoint, access_key=access, secret_key=secret,
                       secure=os.getenv('OSS_SECURE', '0') == '1', http_client=transport)
        bucket = os.getenv('OSS_BUCKET', 'heima-mall')
        count = 0
        private_directory(destination)
        for item in client.list_objects(bucket, recursive=True):
            if item.is_dir:
                continue
            relative = safe_relative(item.object_name)
            response = client.get_object(bucket, item.object_name)
            try:
                with private_file(Path(destination) / relative) as stream:
                    size = 0
                    for block in response.stream(1024 * 1024):
                        stream.write(block)
                        size += len(block)
                    stream.flush()
                    os.fsync(stream.fileno())
                if size != item.size:
                    raise BackupError('对象存储文件在备份时变化，请暂停媒体变更后重试')
            finally:
                response.close()
                response.release_conn()
            count += 1
        return {'coverage': 'configured-bucket-current-objects', 'objects': count}
    except BackupError:
        raise
    except Exception:
        raise BackupError('对象存储备份失败；不会发布不完整备份') from None


def write_manifest(root, metadata):
    files = {}
    for path in regular_files(root):
        files[path.relative_to(root).as_posix()] = {'size': path.stat().st_size, 'sha256': file_digest(path)}
    manifest = {'format': FORMAT, **metadata, 'files': files}
    with private_file(Path(root) / 'manifest.json') as stream:
        stream.write((json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode())
        stream.flush()
        os.fsync(stream.fileno())
    return manifest


def verify_backup(root):
    root = Path(root)
    all_files = regular_files(root)
    try:
        manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise BackupError('清单缺失或格式错误') from None
    if not isinstance(manifest, dict) or manifest.get('format') != FORMAT:
        raise BackupError('不支持的备份格式')
    entries = manifest.get('files')
    if not isinstance(entries, dict) or 'database.sql' not in entries:
        raise BackupError('备份缺少数据库校验项')
    expected = {'manifest.json'}
    for name, entry in entries.items():
        relative = safe_relative(name)
        if name != 'database.sql' and not name.startswith(('media/local/', 'media/object_store/')):
            raise BackupError('清单含不支持的备份文件')
        if (not isinstance(entry, dict) or type(entry.get('size')) is not int or entry['size'] < 0
                or not re.fullmatch('[a-f0-9]{64}', str(entry.get('sha256', '')))):
            raise BackupError('文件校验项格式错误')
        path = root / relative
        if not path.is_file() or path.stat().st_size != entry['size'] or file_digest(path) != entry['sha256']:
            raise BackupError('备份校验失败；拒绝恢复或复制')
        expected.add(name)
    if {path.relative_to(root).as_posix() for path in all_files} != expected:
        raise BackupError('备份中存在未登记文件')
    if entries['database.sql']['size'] == 0:
        raise BackupError('数据库备份为空')
    return manifest


@contextmanager
def backup_lock(destination):
    lock = Path(destination) / '.backup.lock'
    descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        os.fchmod(stream.fileno(), 0o600)
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError('同一备份目标已有任务运行') from None
        yield


def prune_backups(destination, keep, source_uuid, source_database):
    if not 1 <= keep <= 10000:
        raise BackupError('保留数量必须为1–10000')
    backups = []
    for path in Path(destination).iterdir():
        if path.is_symlink() or not path.is_dir() or not BACKUP_NAME.fullmatch(path.name):
            continue
        try:
            manifest = verify_backup(path)
        except BackupError:
            continue
        if (manifest.get('source_server_uuid') == source_uuid
                and manifest.get('source_database') == source_database
                and isinstance(manifest.get('created_at'), str)):
            backups.append((manifest['created_at'], path))
    for _, path in sorted(backups, key=lambda item: (item[0], item[1].name), reverse=True)[keep:]:
        shutil.rmtree(path)
    sync_directory(destination)


def backup(settings, destination, media_root, *, mysql='mysql', mysqldump='mysqldump',
           keep=7, replica=None, local_media_only=False):
    destination, media_root = Path(destination).absolute(), Path(media_root).absolute()
    if '..' in destination.parts or '..' in media_root.parts:
        raise BackupError('目标路径不能含上级目录跳转')
    if (destination == Path.home() or destination == ROOT or destination in ROOT.parents
            or media_root == destination or media_root.is_relative_to(destination)
            or destination.is_relative_to(media_root)):
        raise BackupError('备份目标不能覆盖项目、主目录或与媒体目录重叠')
    if not 1 <= keep <= 10000:
        raise BackupError('保留数量必须为1–10000')
    if not media_root.is_dir() or media_root.is_symlink():
        raise BackupError('本地媒体目录不存在；请明确正确路径，空媒体也须创建目录')
    if replica is not None:
        replica = Path(replica).absolute()
        if replica.is_symlink() or not replica.is_dir() or not os.path.ismount(replica):
            raise BackupError('副本目标必须是已挂载目录；挂载不可用时拒绝写入本机占位目录')
        if replica == destination or replica.is_relative_to(destination) or destination.is_relative_to(replica):
            raise BackupError('副本目标必须与主备份目录分离')
    destination = private_directory(destination)
    name = 'backup-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(6)
    with backup_lock(destination):
        stage = private_directory(destination / ('.partial-' + name))
        published = destination / name
        try:
            with credential_file(settings) as defaults:
                identity = server_uuid(mysql, defaults)
                nontransactional = query(mysql, defaults, 'SELECT COUNT(*) FROM information_schema.TABLES '
                    f"WHERE TABLE_SCHEMA='{settings.name}' AND ENGINE IS NOT NULL AND ENGINE<>'InnoDB'")
                if nontransactional != '0':
                    raise BackupError('源库含非InnoDB表，不能保证单事务一致性备份')
                with private_file(stage / 'database.sql') as stream:
                    run_client(mysqldump, defaults, ['--single-transaction', '--quick', '--routines',
                        '--events', '--triggers', '--hex-blob', '--set-gtid-purged=OFF',
                        '--no-tablespaces', '--no-create-db', '--skip-comments', settings.name], output_file=stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                if server_uuid(mysql, defaults) != identity:
                    raise BackupError('导出期间MySQL实例发生变化，拒绝发布备份')
            local = stage / 'media' / 'local'
            private_directory(local)
            copy_tree(media_root, local)
            object_store = object_store_snapshot(stage / 'media' / 'object_store', local_media_only)
            manifest = write_manifest(stage, {'created_at': datetime.now(timezone.utc).isoformat(),
                'source_database': settings.name, 'source_server_uuid': identity,
                'media': {'local': 'included', 'object_store': object_store},
                'consistency': 'InnoDB snapshot; media mutations/DDL must be quiesced for cross-store consistency'})
            verify_backup(stage)
            sync_tree(stage)
            stage.rename(published)
            sync_directory(destination)
            if replica is not None:
                replicate(published, replica, keep=keep)
            prune_backups(destination, keep, identity, settings.name)
            return {'status': 'backup-complete', 'backup': str(published),
                    'files': len(manifest['files']), 'object_store': object_store['coverage'],
                    'replica_verified': replica is not None}
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def replicate(source, destination, keep=7):
    manifest = verify_backup(source)
    with backup_lock(destination):
        stage = private_directory(Path(destination) / ('.partial-' + Path(source).name))
        try:
            copy_tree(source, stage)
            verify_backup(stage)
            sync_tree(stage)
            stage.rename(Path(destination) / Path(source).name)
            sync_directory(destination)
            prune_backups(destination, keep, manifest['source_server_uuid'], manifest['source_database'])
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def restore_check(settings, target, source, media_destination, *, confirmed=False, mysql='mysql'):
    if not confirmed or not ISOLATED_NAME.fullmatch(target.name) or target.name == settings.name:
        raise BackupError('仅允许确认隔离后的新heima_restore_*数据库')
    manifest = verify_backup(source)
    if not UUID.fullmatch(str(manifest.get('source_server_uuid', ''))):
        raise BackupError('备份缺少可信实例标识，拒绝恢复')
    if target.name == manifest.get('source_database'):
        raise BackupError('不能使用源数据库名称执行恢复验证')
    media_destination = Path(media_destination).absolute()
    if '..' in media_destination.parts:
        raise BackupError('目标路径不能含上级目录跳转')
    if any(parent.is_symlink() for parent in (*media_destination.parents, media_destination)):
        raise BackupError('媒体验证目标不能含符号链接')
    if media_destination.exists() or media_destination.is_symlink():
        raise BackupError('媒体验证目标必须是全新目录，禁止覆盖现有媒体')
    protected = (ROOT, Path(source).absolute(), ROOT / 'data/uploads')
    if any(media_destination == path or path.is_relative_to(media_destination)
           or media_destination.is_relative_to(path) for path in protected):
        raise BackupError('媒体验证目标必须在项目与备份目录之外')
    with credential_file(target) as defaults:
        if server_uuid(mysql, defaults) == manifest['source_server_uuid'].lower():
            raise BackupError('目标是源MySQL实例，禁止在生产实例执行恢复验证')
        if query(mysql, defaults, 'SELECT @@event_scheduler').upper() not in {'OFF', 'DISABLED'}:
            raise BackupError('隔离实例必须关闭event_scheduler，防止恢复事件运行')
        databases = query(mysql, defaults, 'SELECT COUNT(*) FROM information_schema.SCHEMATA '
            "WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys')")
        if databases != '0':
            raise BackupError('恢复验证只允许没有业务数据库的独立空实例')
        query(mysql, defaults, f'CREATE DATABASE {target.name} CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci')
        with (Path(source) / 'database.sql').open('rb') as stream:
            run_client(mysql, defaults, ['--binary-mode', '--database=' + target.name], input_file=stream)
        names = ','.join("'" + table + "'" for table in REQUIRED_TABLES)
        count = query(mysql, defaults, 'SELECT COUNT(*) FROM information_schema.TABLES '
                      f"WHERE TABLE_SCHEMA='{target.name}' AND TABLE_NAME IN ({names})")
        if count != str(len(REQUIRED_TABLES)):
            raise BackupError('恢复后缺少核心表；隔离库保留供检查')
        violations = query(mysql, defaults,
            'SELECT (SELECT COUNT(*) FROM products WHERE stock<0) + '
            '(SELECT COUNT(*) FROM order_items i LEFT JOIN orders o ON o.id=i.order_id WHERE o.id IS NULL) + '
            '(SELECT COUNT(*) FROM orders o LEFT JOIN users u ON u.id=o.user_id WHERE u.id IS NULL)', target.name)
        if violations != '0':
            raise BackupError('恢复后数据一致性检查失败；隔离库保留供检查')
    private_directory(media_destination)
    for part in ('local', 'object_store'):
        path = Path(source) / 'media' / part
        if path.exists():
            copy_tree(path, media_destination / part)
    for name, entry in manifest['files'].items():
        if name.startswith('media/'):
            copied = media_destination / Path(name).relative_to('media')
            if copied.stat().st_size != entry['size'] or file_digest(copied) != entry['sha256']:
                raise BackupError('恢复后的媒体校验失败；隔离副本保留供检查')
    return {'status': 'restore-check-complete', 'database': target.name,
            'media_check_directory': str(media_destination),
            'object_store': manifest.get('media', {}).get('object_store', {}).get('coverage'),
            'note': '隔离库和媒体保留供检查；没有切换生产或上传生产对象存储'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    create = commands.add_parser('backup', help='创建私有MySQL与媒体备份')
    create.add_argument('--destination', type=Path, required=True)
    create.add_argument('--media-root', type=Path, default=ROOT / 'data/uploads')
    create.add_argument('--keep', type=int, default=7)
    create.add_argument('--replica-mount', type=Path)
    create.add_argument('--local-media-only', action='store_true')
    create.add_argument('--mysql-bin', default='mysql')
    create.add_argument('--mysqldump-bin', default='mysqldump')
    verify = commands.add_parser('verify', help='离线核对完整清单与SHA256')
    verify.add_argument('--backup', type=Path, required=True)
    restore = commands.add_parser('restore-check', help='仅向独立MySQL实例的新库恢复验证')
    restore.add_argument('--backup', type=Path, required=True)
    restore.add_argument('--target-host', required=True)
    restore.add_argument('--target-port', type=int, default=3306)
    restore.add_argument('--target-user', required=True)
    restore.add_argument('--target-database', required=True)
    restore.add_argument('--media-destination', type=Path, required=True)
    restore.add_argument('--confirm-isolated-target', action='store_true')
    restore.add_argument('--mysql-bin', default='mysql')
    args = parser.parse_args(argv)
    try:
        if args.command == 'verify':
            manifest = verify_backup(args.backup)
            result = {'status': 'verified', 'files': len(manifest['files'])}
        else:
            load_environment()
            if os.getenv('DATABASE_BACKEND', 'mysql') != 'mysql':
                raise BackupError('本工具仅用于显式MySQL部署，不会切换或恢复旧SQLite')
            settings = MySQLDatabase()
            if args.command == 'backup':
                result = backup(settings, args.destination, args.media_root, keep=args.keep,
                    replica=args.replica_mount, local_media_only=args.local_media_only,
                    mysql=args.mysql_bin, mysqldump=args.mysqldump_bin)
            else:
                from types import SimpleNamespace
                if 'RESTORE_MYSQL_PASSWORD' not in os.environ:
                    raise BackupError('须通过受限环境配置RESTORE_MYSQL_PASSWORD，不能放在命令行')
                target = SimpleNamespace(host=args.target_host, port=args.target_port,
                    name=args.target_database, user=args.target_user,
                    password=os.environ['RESTORE_MYSQL_PASSWORD'], socket=None)
                result = restore_check(settings, target, args.backup, args.media_destination,
                    confirmed=args.confirm_isolated_target, mysql=args.mysql_bin)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except BackupError as error:
        print(json.dumps({'status': 'failed', 'detail': str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print(json.dumps({'status': 'failed', 'detail': '备份或恢复检查未完成；请核对隔离条件、客户端、挂载与文件权限'},
                         ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
