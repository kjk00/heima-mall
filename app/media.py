import re
import hashlib
import io
from pathlib import Path
from app.errors import MallError

MEDIA_NAME = re.compile(r'[a-f0-9]{64}\.(png|jpg|webp)')
CONTENT_TYPES = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}


def media_file(root: Path, filename: str):
    if not MEDIA_NAME.fullmatch(filename):
        raise MallError(404, '图片不存在')
    path = (root / filename).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise MallError(404, '图片不存在')
    return path


def variant_key(filename, size):
    if not MEDIA_NAME.fullmatch(filename) or size not in {'thumb', 'detail'}:
        raise MallError(422, '图片规格不正确')
    return hashlib.sha256(('product-webp-v1:' + size + ':' + filename).encode()).hexdigest() + '.webp'


def media_bytes(storage, filename: str, size='original'):
    """Read an immutable image from object storage (MinIO or local fallback)."""
    match = MEDIA_NAME.fullmatch(filename)
    if not match:
        raise MallError(404, '图片不存在')
    if size not in {'original', 'thumb', 'detail'}:
        raise MallError(422, '图片规格不正确')
    try:
        content = storage.get(filename)
    except OSError:
        raise MallError(503, '图片存储暂时不可用，请稍后重试') from None
    if content is None:
        raise MallError(404, '图片不存在')
    if size != 'original':
        key = variant_key(filename, size)
        try:
            cached = storage.get(key)
            if cached is None:
                from PIL import Image, ImageOps
                from app.image_validation import image_extension
                image_extension(content)
                with Image.open(io.BytesIO(content)) as source:
                    picture = ImageOps.exif_transpose(source)
                    picture.thumbnail((320, 320) if size == 'thumb' else (1280, 1280), Image.Resampling.LANCZOS)
                    if picture.mode not in {'RGB', 'RGBA'}:
                        picture = picture.convert('RGBA' if 'transparency' in picture.info else 'RGB')
                    output = io.BytesIO()
                    picture.save(output, 'WEBP', quality=82, method=4, exif=b'', icc_profile=b'')
                    cached = output.getvalue()
                storage.put(key, cached, 'image/webp')
            return cached, 'image/webp'
        except (ImportError, OSError, ValueError, MallError):
            # A derivative is optional: preserve the readable original during storage outages.
            pass
    return content, CONTENT_TYPES[match.group(1)]
