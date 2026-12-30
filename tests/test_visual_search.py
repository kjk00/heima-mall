"""Deterministic tests for model-free handcrafted image search."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from app import visual_search


class FakeStorage:
    def __init__(self, images):
        self.images = images

    def get(self, key):
        return self.images.get(key)


class CatalogConnection:
    def __init__(self, rows, revision):
        self.rows = rows
        self.revision = revision

    async def execute(self, sql, _parameters=()):
        if 'SELECT revision' in sql:
            return SimpleNamespace(fetchone=lambda: {'revision': self.revision})
        return SimpleNamespace(fetchall=lambda: self.rows)


def image_bytes(color, mark=False):
    image = Image.new('RGB', (40, 40), color)
    if mark:
        for y in range(8, 20):
            for x in range(10, 24):
                image.putpixel((x, y), (255, 255, 255))
    output = io.BytesIO()
    image.save(output, format='JPEG')
    return output.getvalue()


def media_key(number):
    return f'/media/{number:064x}.jpg'


class HandcraftedFeatureTests(unittest.TestCase):
    def test_features_are_fixed_size_and_identical_images_have_zero_distance(self):
        red = visual_search._catalog_pil_image(image_bytes((230, 20, 10)))
        features = visual_search.image_features(red)

        self.assertEqual(len(features['hash']), 16)
        self.assertEqual(len(features['layout']), 48)
        self.assertEqual(len(features['histogram']), 24)
        self.assertEqual(len(features['edges']), 8)
        self.assertEqual(visual_search.feature_distance(features, features), 0.0)

    def test_color_and_shape_changes_produce_nonzero_distance(self):
        red = visual_search.image_features(visual_search._catalog_pil_image(image_bytes((255, 0, 0))))
        green = visual_search.image_features(visual_search._catalog_pil_image(image_bytes((0, 255, 0))))
        marked = visual_search.image_features(
            visual_search._catalog_pil_image(image_bytes((255, 0, 0), mark=True)))

        self.assertGreater(visual_search.feature_distance(red, green), 0.2)
        self.assertGreater(visual_search.feature_distance(red, marked), 0.01)
        self.assertTrue(visual_search._valid_features(red))
        self.assertFalse(visual_search._valid_features({**red, 'edges': [0.5]}))


class VisualSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.storage = FakeStorage({
            media_key(1).removeprefix('/media/'): image_bytes((255, 0, 0)),
            media_key(2).removeprefix('/media/'): image_bytes((0, 255, 0)),
            media_key(3).removeprefix('/media/'): image_bytes((0, 0, 255)),
            media_key(4).removeprefix('/media/'): image_bytes((230, 20, 10)),
        })
        self.service = visual_search.VisualSearch(self.root / 'index', candidates=20)

    async def test_color_layout_ranking_persistence_and_incremental_catalog_sync(self):
        products = [
            {'id': 1, 'image': media_key(1)},
            {'id': 2, 'image': media_key(2)},
            {'id': 3, 'image': media_key(3)},
        ]
        self.assertEqual(self.service.rebuild_index(products, 7, self.storage), 3)
        self.assertTrue(self.service.enabled)
        query = image_bytes((240, 12, 4))
        connection = CatalogConnection(products, 7)
        ids = await self.service.search_image(query, connection, self.storage)
        self.assertEqual(ids[0], 1)

        other_worker = visual_search.VisualSearch(self.root / 'index', candidates=20)
        self.addCleanup(other_worker.close)
        self.assertEqual(await other_worker.search_image(query, connection, self.storage), ids)

        connection.rows = [
            {'id': 1, 'image': media_key(1)},
            {'id': 3, 'image': media_key(3)},
            {'id': 4, 'image': media_key(4)},
        ]
        connection.revision = 8
        ids = await self.service.search_image(query, connection, self.storage)
        self.assertEqual(ids[0], 4)
        self.assertEqual(ids[1], 1)
        self.assertNotIn('2', self.service._manifest['items'])
        self.assertEqual(self.service._manifest['revision'], 8)
        self.assertTrue((self.root / 'index' / 'manifest.json').is_file())
        self.assertEqual(await other_worker.search_image(query, connection, self.storage), ids)

    def test_catalog_image_lookup_rejects_untrusted_paths(self):
        self.assertIsNone(visual_search.product_image_bytes('../secret', self.storage))
        self.assertIsNone(visual_search.product_image_bytes('/media/../../secret.jpg', self.storage))
        self.assertIsNone(visual_search.product_image_bytes('favicon', self.storage))

    def test_catalog_raster_asset_lookup_matches_upload_and_display_contract(self):
        content = image_bytes((70, 90, 110))
        for filename in ('catalog.png', 'catalog.jpg', 'catalog.webp'):
            with self.subTest(filename=filename):
                (self.root / filename).write_bytes(content)
                self.assertEqual(visual_search.product_image_bytes(filename, self.storage, self.root), content)
        for key in ('../catalog.png', 'catalog.svg', 'catalog.png/secret', 'x'*101):
            self.assertIsNone(visual_search.product_image_bytes(key, self.storage, self.root))

    async def test_duplicate_images_extract_once_and_reuse_features_for_new_products(self):
        rows = [{'id': number, 'image': media_key(1 if number % 2 else 2)} for number in range(1, 81)]
        with patch.object(self.storage, 'get', wraps=self.storage.get) as read:
            self.assertEqual(self.service.rebuild_index(rows, 1, self.storage), 80)
            self.assertEqual(read.call_count, 2)
        connection = CatalogConnection(rows + [{'id': 81, 'image': media_key(1)}], 2)
        with patch.object(self.storage, 'get', wraps=self.storage.get) as read:
            await self.service.search_image(image_bytes((250, 0, 0)), connection, self.storage)
            read.assert_not_called()
        self.assertEqual(len(self.service._manifest['items']), 81)

    async def test_grouped_ranking_matches_exhaustive_order_and_honors_filtered_budget(self):
        rows = [{'id': number, 'image': media_key(1 if number % 2 else 2)} for number in range(1, 81)]
        self.service.rebuild_index(rows, 1, self.storage)
        # Read the serialized index: grouping must work without shared Python objects.
        other = visual_search.VisualSearch(self.service.index_path, candidates=20)
        self.addCleanup(other.close)
        self.assertTrue(other.enabled)
        query = image_bytes((250, 0, 0))
        features = visual_search.image_features(visual_search._catalog_pil_image(query))
        for eligible in (set(range(1, 81)), set(range(42, 81)), {70, 72, 80}, set()):
            with self.subTest(eligible=len(eligible)):
                expected = sorted((visual_search.feature_distance(features, item['features']), int(key))
                    for key, item in other._manifest['items'].items() if int(key) in eligible)[:20]
                with patch('app.visual_search.feature_distance', wraps=visual_search.feature_distance) as score:
                    result = other._search(query, 1, None, self.storage, eligible)
                self.assertEqual(result, [key for _, key in expected])
                self.assertLessEqual(score.call_count, 2)

    async def test_same_image_key_with_different_features_preserves_ranking(self):
        rows = [{'id': number, 'image': media_key(1)} for number in (1, 2)]
        self.service.rebuild_index(rows, 1, self.storage)
        manifest = json.loads((self.service.index_path / 'manifest.json').read_text())
        manifest['items']['1']['features'] = visual_search.image_features(
            visual_search._catalog_pil_image(image_bytes((0, 255, 0))))
        self.service._persist(manifest)
        self.assertEqual(self.service._search(image_bytes((255, 0, 0)), 1, None, self.storage), [2, 1])

    async def test_missing_shared_image_is_attempted_once_and_recovers_on_retry(self):
        rows = [{'id': 1, 'image': media_key(1)}]
        self.service.rebuild_index(rows, 1, self.storage)
        added = rows + [{'id': number, 'image': media_key(99)} for number in range(2, 22)]
        with patch.object(self.storage, 'get', wraps=self.storage.get) as read:
            await self.service.search_image(image_bytes((255, 0, 0)), CatalogConnection(added, 2), self.storage)
            self.assertEqual(read.call_count, 1)
        self.storage.images[media_key(99)[7:]] = image_bytes((0, 255, 0))
        with patch('app.visual_search.time.time', return_value=time.time() + 60):
            ids = await self.service.search_image(image_bytes((0, 255, 0)), CatalogConnection(added, 2), self.storage)
        self.assertEqual(ids, list(range(2, 22)))

    def test_corrupt_manifest_is_rejected(self):
        self.service.index_path.mkdir()
        (self.service.index_path / 'manifest.json').write_text(
            '{"version":2,"algorithm":"wrong","revision":1,"items":{}}', encoding='utf-8')
        self.assertIsNone(self.service._read_manifest())
        self.assertFalse(self.service.enabled)


if __name__ == '__main__':
    unittest.main()
