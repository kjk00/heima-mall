"""Application checks for the disposable containers in isolated_recovery_drill."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import io
import os
import secrets
import time
from unittest.mock import patch

from app.security import hash_password
from app.storage import MinioStorage

CUSTOMER_PHONE = '13900008642'
MANAGER_PHONE = '13900008643'


@dataclass(frozen=True)
class Fixture:
    image_key: str
    keyword: str
    manager_password: str = field(repr=False)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def bucket(settings):
    return MinioStorage(settings['OSS_ENDPOINT'], settings['OSS_ACCESS_KEY'],
                        settings['OSS_SECRET_KEY'], settings['OSS_BUCKET'])


def prepare_fixture(services):
    from PIL import Image
    from minio.error import MinioException
    from urllib3.exceptions import HTTPError

    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), (30, 120, 160)).save(buffer, format='PNG')
    content = buffer.getvalue()
    key = hashlib.sha256(content).hexdigest() + '.png'
    deadline = time.monotonic() + 90
    while True:
        try:
            bucket(services).put(key, content, 'image/png')
            return Fixture(key, 'drill' + secrets.token_hex(8), secrets.token_urlsafe(20))
        except (HTTPError, MinioException, OSError):
            if time.monotonic() >= deadline:
                raise RuntimeError('Disposable MinIO did not become ready') from None
            time.sleep(1)


def seed_product_and_admin(cursor, fixture):
    # Only ES searches the description. A SQL fallback must fail the search check.
    cursor.execute('UPDATE products SET image=%s,description=%s WHERE id=1',
                   ('/media/' + fixture.image_key, fixture.keyword))
    cursor.execute("INSERT INTO users(phone,name,password_hash,role,store_id) "
                   "SELECT %s,%s,%s,'admin',store_id FROM products WHERE id=1",
                   (MANAGER_PHONE, '恢复演练店长', hash_password(fixture.manager_password)))


@contextmanager
def application_environment(work, services, port, database, password):
    from app import config, mysql, search_sync

    require(database.startswith('heima_restore_drill_'), 'Expected a disposable restore database')
    settings = services | {
        'DATABASE_BACKEND': 'mysql', 'MYSQL_INITIALIZE_SCHEMA': '0',
        'MYSQL_HOST': '127.0.0.1', 'MYSQL_PORT': str(port), 'MYSQL_UNIX_SOCKET': '',
        'MYSQL_DATABASE': database, 'MYSQL_USER': 'root', 'MYSQL_PASSWORD': password,
        'OSS_BUCKET': 'target-' + services['OSS_BUCKET'].removeprefix('source-'),
        'VISUAL_SEARCH_INDEX_PATH': str(work / 'visual-search'), 'SEARCH_SYNC_SECONDS': '0.3',
    }
    # The app loads .env on construction and derives its upload cache from the
    # MySQL path. Keep both roots and the worker's persistent lock files private.
    with patch.dict(os.environ, settings, clear=True), patch.object(config, 'ROOT', work), \
            patch.object(mysql, 'ROOT', work), patch.object(search_sync, 'REINDEX_LOCK_DIR', work / 'locks'):
        yield settings


async def request(client, method, path, *, expected=200, **kwargs):
    response = await client.request(method, path, **kwargs)
    require(response.status_code == expected, f'{method} {path} returned HTTP {response.status_code}')
    return response.json()


async def login(client, database, phone, password, path):
    captcha = await request(client, 'GET', '/api/auth/captcha')
    async with database.connection() as connection:
        row = (await connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                        (captcha['captcha_id'],))).fetchone()
    require(row, 'Captcha missing from restored database')
    return await request(client, 'POST', path, json={
        'phone': phone, 'password': password, 'captcha_id': captcha['captcha_id'], 'captcha_code': row['code']})


async def verify_catalog(client, fixture, order_id):
    previous = await request(client, 'GET', f'/api/orders/{order_id}')
    product = await request(client, 'GET', '/api/products/1')
    require(previous['status'] == 'paid' and previous['total'] == product['price'] * 2
            and previous['items'][0]['quantity'] == 2 and previous['items'][0]['image'] == product['image'],
            'Historical order snapshot mismatch')
    require(product['image'] == '/media/' + fixture.image_key, 'Product image URL mismatch')
    image = await client.get(product['image'])
    require(image.status_code == 200 and image.headers.get('content-type') == 'image/png'
            and hashlib.sha256(image.content).hexdigest() + '.png' == fixture.image_key,
            'Restored object failed the HTTP image check')
    found = await request(client, 'GET', '/api/products', params={'q': fixture.keyword})
    require([item['id'] for item in found['items']] == [1], 'Rebuilt index missed the description keyword')
    return product


async def verify_payment(customer, product):
    await request(customer, 'POST', '/api/cart', json={'product_id': 1, 'quantity': 1})
    order = await request(customer, 'POST', '/api/orders', expected=201, json={
        'recipient': '恢复验收', 'phone': CUSTOMER_PHONE, 'address': '隔离恢复演练地址',
        'idempotency_key': secrets.token_hex(16)})
    path = '/api/orders/' + order['id']
    paid = await request(customer, 'POST', path + '/pay')
    sold = await request(customer, 'GET', '/api/products/1')
    require(paid['status'] == 'paid' and paid['subtotal'] == product['price'] and sold['version'] > product['version']
            and sold['stock'] == product['stock'] - 1 and sold['sales'] == product['sales'] + 1,
            'Paid order or stock mismatch')
    return paid, sold


async def verify_refund(customer, manager, paid, product, sold):
    path = '/api/orders/' + paid['id']
    refund = await request(customer, 'POST', path + '/refund', json={
        'reason': '隔离恢复演练退款', 'idempotency_key': secrets.token_hex(16)})
    decision = f"/api/admin/refunds/{refund['id']}/decision"
    denied = await request(customer, 'POST', decision, expected=403, json={'approve': True})
    require(denied['detail'] == '需要管理员权限', 'Refund approval was blocked for an unexpected reason')
    approved = await request(manager, 'POST', decision, json={'approve': True})
    final = await request(customer, 'GET', path)
    restored = await request(customer, 'GET', '/api/products/1')
    require(approved['restocked'] and approved['amount'] == paid['total']
            and final['refund']['status'] == 'approved' and restored['stock'] == product['stock']
            and restored['sales'] == product['sales'] and restored['version'] > sold['version'],
            'Refund, stock or sales mismatch')
    return restored


async def wait_for_index(state, es, count, product=None):
    alias = state.search_engine.alias
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        workers = state.runtime_health.snapshot()['workers']
        if all(workers[name]['status'] == 'ok' for name in ('search_sync', 'search_consumer')):
            if product is None:
                targets = await es.indices.get_alias(name=alias)
                require(len(targets) == 1 and (await es.count(index=alias))['count'] == count,
                        'Index alias or document count mismatch')
                return
            # Verify the view available to searches, including the sales sort field.
            result = await es.search(index=alias, query={'term': {'id': product['id']}}, size=1)
            hits = result['hits']['hits']
            if hits and hits[0]['_source']['version'] == product['version']:
                require(hits[0]['_source']['sales'] == product['sales'], 'Indexed sales mismatch')
                async with state.database.connection() as connection:
                    row = (await connection.execute('SELECT COUNT(*) AS total FROM product_sync_outbox')).fetchone()
                if row['total'] == 0:
                    return
        await asyncio.sleep(0.3)
    expected = 'initial rebuild' if product is None else f"product version {product['version']}"
    raise RuntimeError(f'Restored search pipeline timed out waiting for {expected}')


async def verify_application(work, media, services, fixture, port, database, password,
                             customer_password, order_id, product_count):
    import httpx
    from elasticsearch import AsyncElasticsearch
    from app.main import create_app

    with application_environment(work, services, port, database, password) as settings:
        target = bucket(settings)
        require(not target.exists(fixture.image_key), 'Target bucket must start empty')
        target.put(fixture.image_key, (media / 'object_store' / fixture.image_key).read_bytes(), 'image/png')
        uploads = work / 'data' / 'uploads'
        uploads.parent.mkdir(exist_ok=True)
        (media / 'local').rename(uploads)
        app = create_app()
        state = app.state
        require(state.media_root == uploads and not state.storage.local.exists(fixture.image_key),
                'Image must be read from the restored bucket')
        headers = {'X-Requested-With': 'HeimaMall'}
        options = {'transport': httpx.ASGITransport(app=app), 'base_url': 'http://drill'}
        async with app.router.lifespan_context(app), AsyncElasticsearch(settings['ELASTICSEARCH_URL']) as es, \
                httpx.AsyncClient(**options, headers=headers) as customer, \
                httpx.AsyncClient(**options, headers=headers | {'X-Admin-Scope': 'store'}) as manager:
            await wait_for_index(state, es, product_count)
            await login(customer, state.database, CUSTOMER_PHONE, customer_password, '/api/auth/login')
            await login(manager, state.database, MANAGER_PHONE, fixture.manager_password, '/api/admin/auth/store-login')
            product = await verify_catalog(customer, fixture, order_id)
            paid, sold = await verify_payment(customer, product)
            await wait_for_index(state, es, product_count, sold)
            restored = await verify_refund(customer, manager, paid, product, sold)
            await wait_for_index(state, es, product_count, restored)
    return {'historical_order': 'paid', 'customer_login': True, 'store_login': True,
            'restored_image_sha256': True, 'indexed_products': product_count, 'description_search': True,
            'checkout_and_payment': True, 'customer_approval_denied': True, 'refund': 'approved',
            'stock_and_sales_restored': True, 'paid_product_version': sold['version'],
            'synced_product_version': restored['version'], 'outbox_empty': True}
