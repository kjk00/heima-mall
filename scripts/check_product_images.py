#!/usr/bin/env python3
"""Check every bundled demo product's primary image without starting services."""
import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def check_images(products=None, root=None):
    from app.seed import PRODUCTS
    from app.product_images import IMAGE_REF
    root = Path(root or ROOT / 'app/static/images').resolve()
    failures = []
    for row in PRODUCTS if products is None else products:
        product_id, name, key = row[0], row[1], row[7]
        reason = ''
        if not isinstance(key, str) or not IMAGE_REF.fullmatch(key) or key.startswith('/media/'):
            reason = '种子商品必须引用仓库内图片'
        else:
            path = root / (key if '.' in key else key + '.svg')
            if path.is_symlink() or not path.is_file():
                reason = '图片文件缺失或为符号链接'
            else:
                try:
                    if path.suffix == '.svg':
                        if ET.fromstring(path.read_bytes()).tag != '{http://www.w3.org/2000/svg}svg':
                            raise ValueError('SVG根节点不正确')
                    else:
                        from app.image_validation import image_extension
                        image_extension(path.read_bytes())
                except Exception:
                    reason = '图片内容无法解码'
        if reason:
            failures.append({'id': product_id, 'name': name, 'image': key, 'reason': reason})
    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    from app.seed import PRODUCTS
    failures = check_images()
    if args.json:
        print(json.dumps({'products': len(PRODUCTS), 'missing_or_invalid': failures}, ensure_ascii=False, indent=2))
    else:
        for failure in failures:
            print('{id} | {name} | {image} | {reason}'.format(**failure))
        print(f'商品主图检查：{len(PRODUCTS) - len(failures)}/{len(PRODUCTS)} 通过')
    return int(bool(failures))


if __name__ == '__main__':
    sys.exit(main())
