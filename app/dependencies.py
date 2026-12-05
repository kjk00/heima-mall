"""Startup import checks grouped by the selected backend and enabled features."""
import importlib.util
import os


# (import name, declared distribution/extras). No optional service is required
# unless its configuration is selected; requirements.txt remains a full install.
DEPENDENCY_GROUPS = {
    'common': (('jwt', 'PyJWT'), ('PIL', 'Pillow'), ('aiohttp', 'aiohttp')),
    'fastapi': (('fastapi', 'fastapi'), ('uvicorn', 'uvicorn'), ('jinja2', 'jinja2'),
                ('sqlalchemy', 'SQLAlchemy[asyncio]'), ('greenlet', 'SQLAlchemy[asyncio]')),
    'mysql': (('pymysql', 'PyMySQL[rsa]'),),
    'async_mysql': (('aiomysql', 'aiomysql'),),
    'async_sqlite': (('aiosqlite', 'aiosqlite'),),
    'cache': (('redis', 'redis'),),
    'search': (('elasticsearch', 'elasticsearch'),),
    'search_sync': (('aio_pika', 'aio-pika'),),
    'mongodb': (('motor', 'motor'),),
    'storage': (('minio', 'minio'),),
}


def selected_groups(backend, environment=None):
    environment = os.environ if environment is None else environment
    groups = ['common']
    asynchronous = backend in {'auto', 'fastapi'}
    if asynchronous:
        groups.append('fastapi')
    database = environment.get('DATABASE_BACKEND', 'mysql')
    if database == 'mysql':
        groups.append('mysql')
        if asynchronous:
            groups.append('async_mysql')
    elif database == 'sqlite' and asynchronous:
        groups.append('async_sqlite')
    if environment.get('REDIS_URL', '').strip() or environment.get('SESSION_REDIS_URL', '').strip():
        groups.append('cache')
    if environment.get('ELASTICSEARCH_URL', '').strip():
        groups.append('search')
        if environment.get('RABBITMQ_URL', '').strip():
            groups.append('search_sync')
    if environment.get('MONGODB_URL', '').strip():
        groups.append('mongodb')
    if all(environment.get(key, '').strip() for key in ('OSS_ENDPOINT', 'OSS_ACCESS_KEY', 'OSS_SECRET_KEY')):
        groups.append('storage')
    return tuple(groups)


def missing_dependencies(backend, environment=None):
    missing = []
    for group in selected_groups(backend, environment):
        for module, requirement in DEPENDENCY_GROUPS[group]:
            try:
                available = importlib.util.find_spec(module) is not None
            except (ImportError, ValueError):
                available = False
            if not available:
                missing.append(f'{requirement} ({module})')
    return missing
