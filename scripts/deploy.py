"""Prepare a host Python app and its Docker MySQL/Redis dependencies."""
import argparse
import os
from pathlib import Path
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def create_environment(root):
    path = root / '.env'
    if path.exists():
        return False
    text = (root / '.env.example').read_text(encoding='utf-8')
    replacements = {
        'MYSQL_PASSWORD': secrets.token_hex(24),
        'AUTH_JWT_SECRET': secrets.token_hex(48),
    }
    lines = []
    for line in text.splitlines():
        key = line.partition('=')[0]
        lines.append(f'{key}={replacements[key]}' if key in replacements else line)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
        output.write('\n'.join(lines) + '\n')
    return True


def validate_configuration(environment, existing_services):
    if environment.get('DATABASE_BACKEND', 'mysql') != 'mysql':
        raise ValueError('一键部署使用 MySQL；SQLite 运行方式见 DEPLOYMENT.md。')
    if not existing_services:
        local = (environment.get('MYSQL_HOST', '127.0.0.1') in {'127.0.0.1', 'localhost'}
                 and environment.get('MYSQL_PORT', '3306') == '3306'
                 and environment.get('MYSQL_USER', 'root') == 'root'
                 and not environment.get('MYSQL_UNIX_SOCKET', '').strip())
        if not local:
            raise ValueError('当前 MySQL 配置不匹配本机 Docker 服务；请使用 --existing-services。')
        if not environment.get('MYSQL_PASSWORD', '').strip():
            raise ValueError('请在 .env 设置 MYSQL_PASSWORD；已有数据库须填写原密码。')
    from app.config import validate_security_environment
    validate_security_environment(environment)


def run(command, environment):
    subprocess.run(command, cwd=ROOT, env=environment, check=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description='一键准备并启动黑马商城（Python 3.12+、Docker Compose v2）')
    parser.add_argument('--existing-services', action='store_true', help='使用 .env 中已有的数据库等服务，不操作 Docker')
    parser.add_argument('--prepare-only', action='store_true', help='安装依赖并检查/初始化数据库后退出，不启动 HTTP 服务')
    parser.add_argument('--host', default='127.0.0.1', help='应用监听地址，默认仅本机')
    parser.add_argument('--port', type=int, default=8000, help='应用端口，默认 8000')
    args = parser.parse_args(argv)
    if sys.version_info < (3, 12):
        parser.error('需要 Python 3.12 或更高版本。')
    if os.name == 'nt':
        parser.error('请在 Linux、macOS 或 WSL2 中运行。')
    if not 1 <= args.port <= 65535:
        parser.error('--port 必须在 1 到 65535 之间。')
    sys.path.insert(0, str(ROOT))
    try:
        if args.existing_services and not (ROOT / '.env').is_file():
            raise ValueError('请先复制 .env.example 为 .env，并填写已有服务的连接配置。')
        created = create_environment(ROOT)
        print('已生成 .env（权限 600），随机密码和密钥仅保存在该文件。' if created
              else '沿用已有 .env，不覆盖配置或密码。', flush=True)
        from app.config import load_environment
        load_environment(ROOT / '.env')
        environment = os.environ.copy()
        validate_configuration(environment, args.existing_services)
        compose = ['docker', 'compose', '--env-file', str(ROOT / '.env'),
                   '-f', str(ROOT / 'docker-compose.yml')]
        if not args.existing_services:
            run(['docker', 'compose', 'version'], environment)
            run(['docker', 'info', '--format', '{{.ServerVersion}}'], environment)
        python = ROOT / '.venv/bin/python'
        if not python.exists():
            print('创建项目虚拟环境 .venv …', flush=True)
            run([sys.executable, '-m', 'venv', str(ROOT / '.venv')], environment)
        run([str(python), '-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'], environment)
        print('安装项目依赖 …', flush=True)
        run([str(python), '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt')], environment)
        if not args.existing_services:
            print('启动 MySQL、Redis，最多等待健康检查 180 秒 …', flush=True)
            run(compose + ['up', '-d', '--wait', '--wait-timeout', '180', 'mysql', 'redis'], environment)
        initialize = environment.get('MYSQL_INITIALIZE_SCHEMA', '1') == '1'
        command = [str(python), str(ROOT / 'scripts/check_mysql_async.py')]
        if initialize:
            command.append('--initialize')
        print('检查数据库' + ('并初始化表结构 …' if initialize else '（沿用已有表结构）…'), flush=True)
        run(command, environment)
        if args.prepare_only:
            print('部署准备完成。启动命令：.venv/bin/python run.py --workers 1', flush=True)
            return 0
        print(f'即将启动商城，监听 {args.host}:{args.port}；按 Ctrl+C 停止应用。', flush=True)
        print(f'本机入口：http://127.0.0.1:{args.port}；后台：/admin；健康检查：/readyz。', flush=True)
        os.execve(str(python), [str(python), str(ROOT / 'run.py'), '--backend', 'fastapi',
                              '--host', args.host, '--port', str(args.port), '--workers', '1'], environment)
    except subprocess.CalledProcessError as error:
        print(f'部署停止：子命令执行失败（退出码 {error.returncode}），请查看上方输出及 DEPLOYMENT.md。', file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        # Configuration errors contain guidance only; do not print subprocess
        # arguments, environment variables, or exception details with secrets.
        message = str(error) if isinstance(error, ValueError) else type(error).__name__
        print(f'部署停止：{message}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('部署已中断；已启动的 Docker 依赖可用 docker compose stop mysql redis 停止。', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
