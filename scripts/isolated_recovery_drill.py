#!/usr/bin/env python3
"""Run a real backup/verify/restore-check drill on two disposable MySQL 8.x containers.

Requires Docker and an already-pulled MySQL image (default mysql:8.4). No business schema,
configured MySQL server, RabbitMQ or Elasticsearch is modified; OSS access is read-only
unless --local-media-only is selected. --with-app uses disposable MinIO, ES and RabbitMQ
instead of configured services. Containers, network and temporary files are removed.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

import pymysql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.config import load_environment
from app.mysql import MySQLDatabase
from app.security import hash_password

LABEL = 'heima.mall.drill'


def command(arguments, *, timeout=60, env=None):
    return subprocess.run(list(map(str, arguments)), cwd=ROOT, env=env, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout).stdout.strip()


def container_label(name):
    return command(['docker', 'inspect', '--format', f'{{{{index .Config.Labels "{LABEL}"}}}}', name])


def network_label(name):
    return command(['docker', 'network', 'inspect', '--format', f'{{{{index .Labels "{LABEL}"}}}}', name])


def remove_container(name, run_id):
    if not name or not name.startswith('heima-drill-') or container_label(name) != run_id:
        raise RuntimeError('Refusing to remove a container not owned by this drill')
    command(['docker', 'rm', '-f', '-v', name], timeout=60)


def remove_network(name, run_id):
    if not name or not name.startswith('heima-drill-net-') or network_label(name) != run_id:
        raise RuntimeError('Refusing to remove a network not owned by this drill')
    command(['docker', 'network', 'rm', name], timeout=60)


def cleanup_resources(run_id):
    # A failed or timed-out docker run can still leave a created container.
    selector = f'label={LABEL}={run_id}'
    containers = command(['docker', 'ps', '-a', '--filter', selector, '--format', '{{.Names}}'])
    failures = []
    for name in containers.splitlines():
        try:
            remove_container(name, run_id)
        except Exception as error:
            failures.append(f'container {name}: {type(error).__name__}')
    networks = command(['docker', 'network', 'ls', '--filter', selector, '--format', '{{.Name}}'])
    for name in networks.splitlines():
        try:
            remove_network(name, run_id)
        except Exception as error:
            failures.append(f'network {name}: {type(error).__name__}')
    if failures:
        raise RuntimeError('Drill cleanup failed; manual review required: ' + ', '.join(failures))
    if (command(['docker', 'ps', '-aq', '--filter', selector]) or
            command(['docker', 'network', 'ls', '-q', '--filter', selector])):
        raise RuntimeError(f'Drill cleanup verification found remaining resources for {run_id}')


def client_wrapper_source(binary, source_container):
    if binary not in {'mysql', 'mysqldump'} or not source_container.startswith('heima-drill-'):
        raise ValueError('Invalid client wrapper target')
    return f'''#!{sys.executable}
import os
import pathlib
import subprocess
import sys
import uuid

container = {source_container!r}
binary = {binary!r}
diagnostic = pathlib.Path(__file__).resolve().parent.parent / 'client-diagnostics.log'
args = sys.argv[1:]
if len(args) < 2 or not args[0].startswith('--defaults-file=') or args[1] != '--no-login-paths':
    sys.exit(2)
host_cnf = args[0].split('=', 1)[1]
rest = args[2:]
remote = '/tmp/drill-' + binary + '-' + uuid.uuid4().hex + '.cnf'
status = 1
detail = ''
try:
    copied = subprocess.run(['docker', 'cp', host_cnf, container + ':' + remote],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if copied.returncode:
        raise RuntimeError('docker cp failed: ' + copied.stderr.decode(errors='replace')[-800:])
    chmodded = subprocess.run(['docker', 'exec', container, 'chmod', '600', remote],
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if chmodded.returncode:
        raise RuntimeError('chmod failed: ' + chmodded.stderr.decode(errors='replace')[-800:])
    restore_stdin = binary == 'mysql' and '--binary-mode' in rest
    docker_args = ['docker', 'exec'] + (['-i'] if restore_stdin else []) + [container, binary,
                  '--defaults-file=' + remote, '--no-login-paths', *rest]
    result = subprocess.run(docker_args, stdin=sys.stdin.fileno() if restore_stdin else subprocess.DEVNULL,
                            stdout=sys.stdout.fileno(), stderr=subprocess.PIPE)
    status = result.returncode
    if status:
        detail = binary + ' exit=' + str(status) + ': ' + result.stderr.decode(errors='replace')[-1500:]
except Exception as error:
    status = 1
    detail = type(error).__name__ + ': ' + str(error)[:500]
finally:
    subprocess.run(['docker', 'exec', container, 'rm', '-f', remote],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
if detail:
    fd = os.open(diagnostic, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as stream:
        stream.write(detail + '\\n')
sys.exit(status)
'''


def write_client_wrappers(directory, source_container):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths = {}
    for binary in ('mysql', 'mysqldump'):
        path = directory / binary
        path.write_text(client_wrapper_source(binary, source_container), encoding='utf-8')
        path.chmod(0o700)
        paths[binary] = path
    return paths


def wait_for_mysql(port, password, timeout=150):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with pymysql.connect(host='127.0.0.1', port=port, user='root', password=password,
                                 database='mysql', connect_timeout=3, read_timeout=5, write_timeout=5) as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT @@server_uuid')
                    return cursor.fetchone()[0]
        except pymysql.MySQLError:
            time.sleep(1)
    raise RuntimeError('Disposable MySQL container did not become ready within the timeout')


def connect_mysql(port, password, database='mysql'):
    return pymysql.connect(host='127.0.0.1', port=port, user='root', password=password,
                           database=database, connect_timeout=5, read_timeout=30, write_timeout=30)


def mapped_port(container, port=3306):
    value = command(['docker', 'port', container, f'{port}/tcp'])
    host, mapped = value.rsplit(':', 1)
    if host != '127.0.0.1':
        raise RuntimeError('Drill ports must only be published on loopback')
    return int(mapped)


def start_container(work, network, run_id, name, alias, image, port, settings, *arguments):
    env_file = work / (alias + '.env')
    env_file.write_text(''.join(f'{key}={value}\n' for key, value in settings.items()), encoding='utf-8')
    env_file.chmod(0o600)
    try:
        command(['docker', 'run', '-d', '--pull=never', '--name', name, '--label', f'{LABEL}={run_id}',
                 '--network', network, '--network-alias', alias, '--env-file', str(env_file),
                 '-p', f'127.0.0.1::{port}', image, *arguments], timeout=90)
    finally:
        env_file.unlink(missing_ok=True)
    return mapped_port(name, port)


def start_app_services(work, network, run_id):
    def start(alias, image, port, settings):
        name = f'heima-drill-{alias}-{run_id}'
        return start_container(work, network, run_id, name, alias, image, port, settings)

    es_port = start('es', 'elasticsearch:7.17.4', 9200, {
        'discovery.type': 'single-node', 'xpack.security.enabled': 'false',
        'ES_JAVA_OPTS': '-Xms512m -Xmx512m'})
    broker_password = secrets.token_hex(24)
    mq_port = start('mq', 'rabbitmq:4-management', 5672, {
        'RABBITMQ_DEFAULT_USER': 'drill', 'RABBITMQ_DEFAULT_PASS': broker_password})
    storage_password = secrets.token_hex(24)
    storage_port = start('minio', 'bitnamilegacy/minio:latest', 9000, {
        'MINIO_ROOT_USER': 'drill', 'MINIO_ROOT_PASSWORD': storage_password})
    return {
        'ELASTICSEARCH_URL': f'http://127.0.0.1:{es_port}',
        'RABBITMQ_URL': f'amqp://drill:{broker_password}@127.0.0.1:{mq_port}/',
        'OSS_ENDPOINT': f'127.0.0.1:{storage_port}', 'OSS_SECURE': '0',
        'OSS_ACCESS_KEY': 'drill', 'OSS_SECRET_KEY': storage_password,
        'OSS_BUCKET': 'source-' + run_id,
    }


def check_scheduler_disabled(cursor):
    cursor.execute('SELECT @@event_scheduler')
    if str(cursor.fetchone()[0]).upper() not in {'OFF', 'DISABLED'}:
        raise RuntimeError('Target MySQL event scheduler must be disabled')


def run_drill(*, image='mysql:8.4', local_media_only=False, with_app=False):
    if with_app and local_media_only:
        raise ValueError('Application checks require the disposable MinIO snapshot')
    if not shutil.which('docker'):
        raise RuntimeError('Docker CLI is required')
    run_id = secrets.token_hex(8)
    suffix = secrets.token_hex(6)
    source_db = 'heima_drill_src_' + suffix
    target_db = 'heima_restore_drill_' + suffix
    network = 'heima-drill-net-' + run_id
    source_name = 'heima-drill-src-' + run_id
    target_name = 'heima-drill-tgt-' + run_id
    source_password, target_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    started = time.monotonic()

    with tempfile.TemporaryDirectory(prefix='heima-drill-work-') as work_directory:
        work = Path(work_directory).resolve()
        work.chmod(0o700)
        try:
            command(['docker', 'network', 'create', '--label', f'{LABEL}={run_id}', network], timeout=30)
            mysql_args = ('--event-scheduler=OFF', '--skip-log-bin')
            source_port = start_container(work, network, run_id, source_name, 'source',
                image, 3306, {'MYSQL_ROOT_PASSWORD': source_password, 'MYSQL_DATABASE': source_db}, *mysql_args)
            target_port = start_container(work, network, run_id, target_name, 'target',
                image, 3306, {'MYSQL_ROOT_PASSWORD': target_password}, *mysql_args)
            if with_app:
                from scripts import recovery_app
                services = start_app_services(work, network, run_id)
            source_uuid = wait_for_mysql(source_port, source_password)
            target_uuid = wait_for_mysql(target_port, target_password)
            if source_uuid == target_uuid:
                raise RuntimeError('Disposable source and target unexpectedly share server_uuid')

            with connect_mysql(target_port, target_password) as connection, connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN "
                               "('information_schema','mysql','performance_schema','sys')")
                if cursor.fetchone()[0] != 0:
                    raise RuntimeError('Target container must start with zero business schemas')
                check_scheduler_disabled(cursor)

            cli_env = os.environ.copy()
            if with_app:
                cli_env.update(services)
            # Keep the socket explicitly empty even when the CLI reloads the host .env.
            cli_env.update({'DATABASE_BACKEND': 'mysql', 'MYSQL_HOST': '127.0.0.1', 'MYSQL_PORT': '3306',
                            'MYSQL_UNIX_SOCKET': '', 'MYSQL_DATABASE': source_db,
                            'MYSQL_USER': 'root', 'MYSQL_PASSWORD': source_password})
            host_db_env = cli_env | {'MYSQL_PORT': str(source_port)}
            with patch.dict(os.environ, host_db_env):
                # Enable outbox triggers in schema metadata only; no worker or broker is contacted.
                os.environ['ELASTICSEARCH_URL'] = os.environ.get('ELASTICSEARCH_URL') or 'http://127.0.0.1:9200'
                os.environ['RABBITMQ_URL'] = os.environ.get('RABBITMQ_URL') or 'amqp://guest:guest@127.0.0.1:5672/'
                database = MySQLDatabase()
                database.initialize(seed=True, create_schema=True)

            customer_password = secrets.token_urlsafe(20)
            if with_app:
                fixture = recovery_app.prepare_fixture(services)
            with connect_mysql(source_port, source_password, source_db) as connection, connection.cursor() as cursor:
                if with_app:
                    recovery_app.seed_product_and_admin(cursor, fixture)
                with connection.cursor(pymysql.cursors.DictCursor) as product:
                    product.execute('SELECT id,name,image,price,store_id FROM products ORDER BY id LIMIT 1')
                    item = product.fetchone()
                cursor.execute('INSERT INTO users(phone,name,password_hash) VALUES (%s,%s,%s)',
                               ('13900008642', '恢复演练用户', hash_password(customer_password)))
                user_id = cursor.lastrowid
                cursor.execute('INSERT INTO sessions(token_hash,user_id,expires_at,kind,client) VALUES (%s,%s,%s,%s,%s)',
                               (hashlib.sha256(b'recovery-drill-session').hexdigest(), user_id, int(time.time()) + 3600, 'legacy', 'web'))
                cursor.execute('INSERT INTO addresses(user_id,recipient,phone,address,label) VALUES (%s,%s,%s,%s,%s)',
                               (user_id, '恢复验收', '13900008642', '隔离恢复演练地址', '默认'))
                order_id = 'drill-' + suffix
                cursor.execute('INSERT INTO orders(id,user_id,status,subtotal,shipping_fee,total,recipient,phone,address,'
                               'idempotency_key,store_id,store_name) VALUES (%s,%s,%s,%s,0,%s,%s,%s,%s,%s,%s,%s)',
                               (order_id, user_id, 'paid', item['price'] * 2, item['price'] * 2, '恢复验收',
                                '13900008642', '隔离恢复演练地址', 'drill-idem-' + suffix, item['store_id'], '演练店铺'))
                cursor.execute('INSERT INTO order_items(order_id,product_id,name,image,price,quantity) VALUES (%s,%s,%s,%s,%s,2)',
                               (order_id, item['id'], item['name'], item['image'], item['price']))
                cursor.execute('UPDATE products SET stock=stock-2 WHERE id=%s', (item['id'],))
                cursor.execute('INSERT INTO audit_logs(created_at,actor_id,action,entity_type,entity_id,before_json,'
                               'after_json,trace_id) VALUES (UTC_TIMESTAMP(),%s,%s,%s,%s,%s,%s,%s)',
                               (user_id, 'product_update', 'product', str(item['id']), '{}', '{"drill":true}', 'drilltrace' + suffix))
                connection.commit()

            media_root = work / 'source-media'
            (media_root / 'nested').mkdir(parents=True)
            (media_root / 'avatar.png').write_bytes(b'\x89PNG\r\n\x1a\n' + secrets.token_bytes(256))
            (media_root / 'nested' / 'receipt.txt').write_text('isolated recovery drill media\n', encoding='utf-8')
            (media_root / 'nested' / 'receipt.txt').chmod(0o600)
            (media_root / 'avatar.png').chmod(0o600)
            (media_root / 'nested').chmod(0o700)

            with connect_mysql(source_port, source_password, source_db) as connection, connection.cursor() as cursor:
                cursor.execute('SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=%s', (source_db,))
                source_triggers = cursor.fetchone()[0]

            wrappers = write_client_wrappers(work / 'bin', source_name)
            backup_root = work / 'backups'
            backup_started = time.monotonic()
            backup_args = [sys.executable, str(ROOT / 'scripts/backup_recovery.py'), 'backup',
                           '--destination', str(backup_root), '--media-root', str(media_root), '--keep', '1',
                           '--mysql-bin', str(wrappers['mysql']), '--mysqldump-bin', str(wrappers['mysqldump'])]
            if local_media_only:
                backup_args.append('--local-media-only')
            diagnostic_file = work / 'client-diagnostics.log'
            try:
                backup_result = json.loads(command(backup_args, timeout=600, env=cli_env))
            except subprocess.CalledProcessError:
                details = diagnostic_file.read_text(encoding='utf-8') if diagnostic_file.exists() else ''
                for secret in (source_password, target_password):
                    details = details.replace(secret, '<redacted>')
                raise RuntimeError('Backup CLI failed: ' + (details[-1800:] or 'no client diagnostic')) from None
            backup_seconds = time.monotonic() - backup_started
            backup_path = Path(backup_result['backup'])

            verify_started = time.monotonic()
            verify_result = json.loads(command(
                [sys.executable, str(ROOT / 'scripts/backup_recovery.py'), 'verify', '--backup', str(backup_path)],
                timeout=120))
            verify_seconds = time.monotonic() - verify_started

            check_started = time.monotonic()
            check_args = [sys.executable, str(ROOT / 'scripts/backup_recovery.py'), 'check-latest',
                          '--destination', str(backup_root), '--source-uuid', source_uuid,
                          '--source-database', source_db, '--max-age-seconds', '900']
            if with_app:
                check_args.append('--require-object-store')
            check_result = json.loads(command(check_args, timeout=120))
            if (check_result['status'] != 'backup-healthy' or check_result['snapshot'] != backup_path.name
                    or check_result['files'] != verify_result['files']):
                raise RuntimeError('Latest backup check disagrees with the verified snapshot')
            check_seconds = time.monotonic() - check_started

            restored_media = work / 'restored-media'
            restore_env = cli_env | {'RESTORE_MYSQL_PASSWORD': target_password}
            restore_started = time.monotonic()
            try:
                restore_result = json.loads(command(
                    [sys.executable, str(ROOT / 'scripts/backup_recovery.py'), 'restore-check',
                     '--backup', str(backup_path), '--target-host', 'target', '--target-port', '3306',
                     '--target-user', 'root', '--target-database', target_db,
                     '--media-destination', str(restored_media), '--confirm-isolated-target',
                     '--mysql-bin', str(wrappers['mysql'])],
                    timeout=600, env=restore_env))
            except subprocess.CalledProcessError as error:
                details = diagnostic_file.read_text(encoding='utf-8') if diagnostic_file.exists() else ''
                for secret in (source_password, target_password):
                    details = details.replace(secret, '<redacted>')
                raise RuntimeError('Restore CLI failed: ' + ((error.stderr or '') + '\n' + details)[-1800:]) from None
            restore_seconds = time.monotonic() - restore_started

            tables = ('users', 'products', 'orders', 'order_items', 'sessions', 'audit_logs', 'addresses')
            counts = {}
            with connect_mysql(source_port, source_password, source_db) as src, connect_mysql(target_port, target_password, target_db) as dst:
                with src.cursor() as sc, dst.cursor() as dc:
                    for table in tables:
                        sc.execute(f'SELECT COUNT(*) FROM `{table}`')
                        dc.execute(f'SELECT COUNT(*) FROM `{table}`')
                        expected, actual = sc.fetchone()[0], dc.fetchone()[0]
                        if actual != expected:
                            raise RuntimeError(f'Restored row count mismatch for {table}')
                        counts[table] = actual
                    sc.execute('SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=%s', (source_db,))
                    dc.execute('SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=%s', (target_db,))
                    if not dc.fetchone()[0] == sc.fetchone()[0] == source_triggers:
                        raise RuntimeError('Restored trigger count mismatch')
                    dc.execute('SELECT total,status FROM orders WHERE id=%s', (order_id,))
                    if dc.fetchone() != (item['price'] * 2, 'paid'):
                        raise RuntimeError('Restored order amount or status mismatch')
                    dc.execute('SELECT SUM(quantity),SUM(price*quantity) FROM order_items WHERE order_id=%s', (order_id,))
                    if dc.fetchone() != (2, item['price'] * 2):
                        raise RuntimeError('Restored order item quantity or amount mismatch')
                    check_scheduler_disabled(dc)

            app_checks = {}
            if with_app:
                app_started = time.monotonic()
                app_checks = asyncio.run(recovery_app.verify_application(
                    work, restored_media, services, fixture, target_port, target_db, target_password,
                    customer_password, order_id, counts['products']))

            result = {
                'status': 'isolated-drill-complete',
                'image': image,
                'distinct_server_uuid': True,
                'target_event_scheduler': 'OFF',
                'target_started_with_zero_business_schemas': True,
                'source_database': source_db,
                'restored_database': target_db,
                'row_counts': counts,
                'triggers_restored': source_triggers,
                'local_media_files': 2,
                'object_store': backup_result['object_store'],
                'backup_files': backup_result['files'],
                'verify_status': verify_result['status'],
                'latest_backup_status': check_result['status'],
                'restore_status': restore_result['status'],
                'timings_seconds': {
                    'backup': round(backup_seconds, 3),
                    'offline_verify': round(verify_seconds, 3),
                    'check_latest': round(check_seconds, 3),
                    'restore_check': round(restore_seconds, 3),
                    'total_before_cleanup': round(time.monotonic() - started, 3),
                },
                'note': 'Synthetic fixture timings only; not a production-sized RTO estimate.',
            }
            if with_app:
                result['application'] = app_checks
                result['timings_seconds']['application'] = round(time.monotonic() - app_started, 3)
        finally:
            cleanup_resources(run_id)

    if work.exists():
        raise RuntimeError('Drill cleanup verification found the temporary work directory')
    result['cleanup_completed'] = True
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='mysql:8.4', help='Locally present MySQL 8.x image (--pull=never)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--local-media-only', action='store_true', help='Skip read-only OSS bucket snapshot')
    mode.add_argument('--with-app', action='store_true',
                      help='Test restored FastAPI with disposable MinIO, Elasticsearch and RabbitMQ')
    parser.add_argument('--json-output', type=Path, help='Optional file to receive the non-secret JSON result')
    args = parser.parse_args(argv)
    if not args.with_app:
        load_environment()
    try:
        result = run_drill(image=args.image, local_media_only=args.local_media_only, with_app=args.with_app)
    except subprocess.CalledProcessError as error:
        detail = None
        try:
            parsed = json.loads((error.stderr or '').strip())
            if isinstance(parsed, dict) and parsed.get('status') == 'failed' and isinstance(parsed.get('detail'), str):
                detail = parsed['detail']
        except (ValueError, TypeError):
            pass
        print('Drill failed: ' + (detail or f'subprocess exited with status {error.returncode}'), file=sys.stderr)
        return 1
    except RuntimeError as error:
        print(f'Drill failed: {error}', file=sys.stderr)
        return 1
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json_output:
        args.json_output.write_text(rendered + '\n', encoding='utf-8')
    print(rendered)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
