"""Ordered product pictures, upload ownership and conservative media collection."""
import asyncio
import re
import time
from html.parser import HTMLParser

from app.async_contract import transaction
from app.errors import MallError

IMAGE_PATTERN = r'(?:[a-z0-9_-]+(?:\.(?:png|jpg|webp))?|/media/[a-f0-9]{64}\.(?:png|jpg|webp))'
IMAGE_REF = re.compile(IMAGE_PATTERN)
MEDIA_REF = re.compile(r'/media/[a-f0-9]{64}\.(?:png|jpg|webp)')


def normalize_images(value, main):
    if not isinstance(value, list) or len(value) > 29:
        raise ValueError('商品图片最多29张，相册含主图最多9张，详情图最多20张')
    result, seen = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {'image', 'alt', 'kind'}:
            raise ValueError('商品图片格式不正确')
        image, alt, kind = item.get('image'), item.get('alt', ''), item.get('kind', 'gallery')
        if not isinstance(image, str) or len(image) > 100 or not IMAGE_REF.fullmatch(image):
            raise ValueError('商品图片地址不正确')
        if not isinstance(alt, str) or len(alt) > 100 or any(ord(c) < 32 for c in alt):
            raise ValueError('图片说明最多100字，不接受控制字符')
        if not isinstance(kind, str) or kind not in {'gallery', 'detail'} or (kind, image) in seen:
            raise ValueError('图片用途不正确或存在重复图片')
        seen.add((kind, image))
        result.append({'image': image, 'alt': alt.strip(), 'kind': kind})
    cover = next((i for i in result if i['kind'] == 'gallery' and i['image'] == main),
                 {'image': main, 'alt': '', 'kind': 'gallery'})
    result = [cover] + [i for i in result if i is not cover and not (i['kind'] == 'gallery' and i['image'] == main)]
    if sum(i['kind'] == 'gallery' for i in result) > 9 or sum(i['kind'] == 'detail' for i in result) > 20:
        raise ValueError('相册含主图最多9张，详情图最多20张')
    return result


async def read_images(connection, product_id, main):
    rows = (await connection.execute('SELECT image,alt,kind FROM product_images '
                                    'WHERE product_id=? ORDER BY position,id', (product_id,))).fetchall()
    return normalize_images([dict(row) for row in rows], main)


async def replace_images(connection, product_id, images):
    await connection.execute('DELETE FROM product_images WHERE product_id=?', (product_id,))
    for position, item in enumerate(images):
        await connection.execute('INSERT INTO product_images(product_id,image,alt,kind,position) VALUES (?,?,?,?,?)',
                                 (product_id, item['image'], item['alt'], item['kind'], position))


class _References(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.images = set()

    def handle_starttag(self, tag, attrs):
        if tag == 'img':
            self.images.update(value for name, value in attrs if name == 'src' and value and MEDIA_REF.fullmatch(value))


def html_images(html):
    parser = _References()
    parser.feed(html or '')
    return parser.images


async def validate_references(connection, images, user, store_id):
    """Called inside the same serialized transaction as save and media collection."""
    for image in set(images):
        if not image.startswith('/media/'):
            continue
        row = (await connection.execute('SELECT store_id,state FROM media_assets WHERE image=?', (image,))).fetchone()
        # Old unregistered uploads remain shared legacy media and are never collected.
        if row and (row['state'] != 'ready' or
                    not user.get('is_super_admin') and row['store_id'] not in (None, store_id)):
            raise MallError(422, '图片不可用或不属于当前店铺，请重新上传')
        if row and row['store_id'] not in (None, store_id):
            raise MallError(422, '图片不属于商品所属店铺，请为该店铺重新上传')


async def referenced(connection, image):
    for table in ('products', 'product_images', 'order_items'):
        if (await connection.execute(f'SELECT 1 FROM {table} WHERE image=? LIMIT 1', (image,))).fetchone():
            return True
    # Match whole image attributes, including entity-encoded HTML, rather than a URL substring.
    rows = (await connection.execute("SELECT detail_html FROM products WHERE detail_html<>''")).fetchall()
    return any(image in html_images(row['detail_html']) for row in rows)


async def collect_media(database, storage, *, apply=False, grace_seconds=7 * 86400, limit=100, now=None):
    """Only registered uploads; mark first, then durable storage deletion with retry."""
    if isinstance(grace_seconds, bool) or not isinstance(grace_seconds, int) or grace_seconds < 86400:
        raise ValueError('图片清理保留期至少24小时')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError('清理数量必须在1到1000之间')
    cutoff = (int(time.time()) if now is None else now) - grace_seconds
    result = {'mode': 'apply' if apply else 'dry-run', 'candidates': [], 'deleted': [], 'failed': []}
    async with database.connection() as connection:
        # Exclude structured references before applying the batch limit, so live products
        # at the front of the registry cannot permanently starve abandoned uploads.
        rows = (await connection.execute("SELECT a.image FROM media_assets a WHERE (state='deleting' "
            "OR (state='ready' AND created_at<=?)) "
            'AND NOT EXISTS (SELECT 1 FROM products p WHERE p.image=a.image) '
            'AND NOT EXISTS (SELECT 1 FROM product_images i WHERE i.image=a.image) '
            'AND NOT EXISTS (SELECT 1 FROM order_items o WHERE o.image=a.image) '
            'ORDER BY created_at,a.image', (cutoff,))).fetchall()
        for row in rows:
            if len(result['candidates']) >= limit:
                break
            image = row['image']
            async with transaction(connection):
                asset = (await connection.execute('SELECT state,created_at FROM media_assets WHERE image=?', (image,))).fetchone()
                if not asset or asset['state'] == 'deleted' or asset['state'] == 'ready' and asset['created_at'] > cutoff:
                    continue
                if await referenced(connection, image):
                    continue
                result['candidates'].append(image)
                if apply:
                    await connection.execute("UPDATE media_assets SET state='deleting' WHERE image=?", (image,))
            if not apply:
                continue
            try:
                from app.media import variant_key
                key = image.removeprefix('/media/')
                for size in ('thumb', 'detail'):
                    await asyncio.to_thread(storage.delete, variant_key(key, size))
                await asyncio.to_thread(storage.delete, key)
                await connection.execute("UPDATE media_assets SET state='deleted' WHERE image=?", (image,))
                result['deleted'].append(image)
            except Exception:
                # Keep the deleting marker: future saves reject it and the next run retries.
                result['failed'].append(image)
    return result
