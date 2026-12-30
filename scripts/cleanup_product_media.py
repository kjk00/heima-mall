#!/usr/bin/env python3
"""Preview unreferenced registered uploads; --apply marks and deletes with retry."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def run(args):
    from app.config import load_environment
    from app.async_database import AsyncDatabase
    from app.product_images import collect_media
    from app.storage import ObjectStorage
    load_environment()
    database = AsyncDatabase(args.database)
    try:
        # Read existing tables only; a maintenance command must never initialize/seed a DB.
        storage = ObjectStorage.from_environment(database.path.parent / 'uploads') if args.apply else None
        result = await collect_media(database, storage, apply=args.apply,
                                     grace_seconds=args.days * 86400, limit=args.limit)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(bool(result['failed']))
    finally:
        await database.engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, help='Explicit SQLite path; otherwise configured MySQL/SQLite')
    parser.add_argument('--days', type=int, default=7, help='Retention days, minimum 1; default 7')
    parser.add_argument('--limit', type=int, default=100)
    parser.add_argument('--apply', action='store_true', help='Delete verified unreferenced uploads and their variants')
    args = parser.parse_args(argv)
    if args.days < 1 or not 1 <= args.limit <= 1000:
        parser.error('--days must be at least 1; --limit must be between 1 and 1000')
    return asyncio.run(run(args))


if __name__ == '__main__':
    sys.exit(main())
