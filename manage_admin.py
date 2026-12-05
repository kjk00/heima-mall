"""Provision administrator permissions locally; never expose this through HTTP."""
import argparse
import getpass
import os
from pathlib import Path
import random
import re
import secrets
import sys
import warnings

from app.database import Database, transaction
from app.security import hash_password

ROOT = Path(__file__).resolve().parent


def credential_output_path(output, *, create=True):
    output = Path(output).expanduser().absolute()
    resolved = output.resolve()
    repository = ROOT.resolve()
    private = repository / 'data' / 'private'
    if resolved.is_relative_to(repository) and not resolved.is_relative_to(private):
        raise ValueError('仓库内的账号清单只能保存在data/private/，或用--output指定仓库外的文件')
    if create:
        output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if resolved.is_relative_to(private):
            private.chmod(0o700)
    return output


def assign_admin(connection, phone, store_id=None, super_admin=False):
    if not re.fullmatch(r'1[3-9]\d{9}', phone):
        raise ValueError('请输入有效的账号手机号')
    if not super_admin and not connection.execute('SELECT 1 FROM stores WHERE id=?', (store_id,)).fetchone():
        raise ValueError('绑定的店铺不存在')
    with transaction(connection):
        user = connection.execute('SELECT id FROM users WHERE phone=?', (phone,)).fetchone()
        if not user:
            raise ValueError('账号不存在，请先在商城注册')
        connection.execute("UPDATE users SET role='admin',is_super_admin=?,store_id=?,is_active=1 WHERE id=?",
                           (int(super_admin), None if super_admin else store_id, user['id']))
        connection.execute('DELETE FROM sessions WHERE user_id=?', (user['id'],))
    return user['id']


def require_password_terminal():
    if not all(stream is not None and stream.isatty() for stream in (sys.stdin, sys.stderr)):
        raise ValueError('生成账号需要交互终端，以隐藏输入并确认密码；不能从参数、管道或环境变量提供密码')


def validate_admin_password(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise ValueError('新管理员密码须为 8 至 128 位字符，未生成账号')


def prompt_store_password(store):
    require_password_terminal()
    try:
        # getpass normally warns and falls back to echoing input. Treat that
        # warning as an error before it can read a visible password instead.
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            password = getpass.getpass(f"店铺 {store['id']} 的新管理员密码（8–128 位，输入不显示）：", stream=sys.stderr)
            validate_admin_password(password)
            confirmation = getpass.getpass('再次输入以确认：', stream=sys.stderr)
    except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
        raise ValueError('无法安全读取密码或输入已取消，未生成账号') from None
    if password != confirmation:
        raise ValueError('两次输入的密码不一致，未生成账号')
    return password


def generate_store_admins(connection, output, *, password_provider=None):
    """Create accounts with chosen passwords; persist only hashes and a roster.

    A trusted caller may inject password_provider(store) for controlled input.
    The CLI always uses the hidden, confirmed terminal prompt.
    """
    stores = [dict(row) for row in connection.execute("""SELECT s.id,s.name FROM stores s
        WHERE NOT EXISTS (SELECT 1 FROM users u WHERE u.role='admin' AND u.is_super_admin=0
        AND u.is_active=1 AND u.store_id=s.id) ORDER BY s.id""")]
    if not stores:
        return 0
    if password_provider is None:
        require_password_terminal()
        password_provider = prompt_store_password
    output = credential_output_path(output, create=False)
    if output.exists() or output.is_symlink():
        raise FileExistsError('账号清单已存在，不会覆盖')
    random.SystemRandom().shuffle(stores)
    prepared = []
    for store in stores:
        password = password_provider(dict(store))
        try:
            validate_admin_password(password)
            prepared.append((store, hash_password(password)))
        finally:
            password = None
    # Finish all secret input and hashing before creating a file or DB row.
    output = credential_output_path(output)
    # Never overwrite an existing roster; it contains no passwords or hashes.
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as report, transaction(connection):
            report.write('# 店铺管理员账号清单\n\n从 `/admin/login` 登录，每个账号只管理绑定店铺。\n\n')
            report.write('| 店铺编号 | 店铺 | 账号昵称 | 手机号 |\n| --- | --- | --- | --- |\n')
            for store, password_hash in prepared:
                while True:
                    phone = '199' + ''.join(secrets.choice('0123456789') for _ in range(8))
                    if not connection.execute('SELECT 1 FROM users WHERE phone=?', (phone,)).fetchone():
                        break
                name = '店铺管理员' + secrets.token_hex(2)
                connection.execute("""INSERT INTO users(phone,name,password_hash,role,store_id,is_super_admin)
                    VALUES (?,?,?,'admin',?,0)""", (phone, name, password_hash, store['id']))
                store_name = store['name'].replace('|', '\\|').replace('\n', ' ')
                report.write(f"| {store['id']} | {store_name} | {name} | {phone} |\n")
            report.write('\n密码由操作者在终端隐藏设置，未写入本清单；请通过安全渠道单独交付。\n')
            report.write('\n终端管理员可查看全部店铺，使用原有管理员账号和密码登录。\n')
            report.flush()
            os.fsync(report.fileno())
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return len(stores)


def main():
    from app.config import load_environment
    parser = argparse.ArgumentParser(description='从终端设置管理员权限和店铺归属')
    parser.add_argument('--database', type=Path, default=None, help='指定SQLite文件；省略时使用DATABASE_BACKEND和MYSQL_*配置')
    parser.add_argument('--phone', help='已注册账号的手机号')
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument('--super-admin', action='store_true', help='设置为终端管理员，可管理全部店铺')
    actions.add_argument('--store-id', type=int, help='设置为只管理指定店铺的管理员')
    actions.add_argument('--generate-store-admins', action='store_true', help='为尚无管理员的店铺随机生成账号，并隐藏输入确认密码')
    parser.add_argument('--output', type=Path, default=ROOT / 'data/private/store-admin-accounts.md',
                        help='不含密码的账号清单；仓库内仅允许data/private/，也可指定仓库外的新文件')
    arguments = parser.parse_args()
    if not arguments.generate_store_admins and not arguments.phone:
        parser.error('设置权限时必须指定 --phone')
    if arguments.generate_store_admins:
        try:
            require_password_terminal()
        except ValueError as error:
            parser.error(str(error))
    load_environment()
    database = Database(arguments.database)
    database.initialize()
    try:
        with database.connection() as connection:
            if arguments.generate_store_admins:
                count = generate_store_admins(connection, arguments.output)
                print(f'已生成并绑定 {count} 个店铺管理员账号。' + (f' 无密码账号清单：{arguments.output}' if count else ''))
            else:
                assign_admin(connection, arguments.phone, arguments.store_id, arguments.super_admin)
                print('已设置终端管理员权限，请重新登录。' if arguments.super_admin else f'已绑定店铺 {arguments.store_id}，请重新登录。')
    except (ValueError, OSError) as error:
        parser.exit(1, f'设置失败：{error}\n')


if __name__ == '__main__':
    main()
