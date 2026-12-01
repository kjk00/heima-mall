"""Regressions for the November image-search quality review, with private fixtures."""
import asyncio
import base64
import io
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo

from app import photo_search, visual_search
from app.errors import MallError
from app.image_validation import image_extension
from tests import test_photo_search_visual_integration as fixtures


def png(color='red', metadata=None):
    output = io.BytesIO()
    Image.new('RGB', (48, 48), color).save(output, format='PNG', pnginfo=metadata)
    return output.getvalue()


def image_key(number):
    return f'/media/{number:064x}.png'


class MemoryStorage:
    def __init__(self, images):
        self.images = images
        self.reads = []

    def get(self, key):
        self.reads.append(key)
        return self.images.get(key)


class CatalogConnection:
    def __init__(self, rows, revision=1):
        self.rows, self.revision = rows, revision

    async def execute(self, sql, parameters=()):
        if 'SELECT revision' in sql:
            return SimpleNamespace(fetchone=lambda: {'revision': self.revision})
        return SimpleNamespace(fetchall=lambda: self.rows)


class VisualThreadSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.storage = MemoryStorage({image_key(1)[7:]: png()})
        self.rows = [{'id': 1, 'image': image_key(1)}]
        self.visual = visual_search.VisualSearch(self.root / 'index')
        self.visual.rebuild_index(self.rows, 1, self.storage)

    async def test_competing_search_does_not_block_event_loop_on_worker_lock(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = self.visual._search

        def slow_search(*arguments):
            with self.visual._lock:
                entered.set()
                release.wait(2)
                return original(*arguments)

        with patch.object(self.visual, '_search', side_effect=slow_search):
            first = asyncio.create_task(self.visual.search_image(
                png(), CatalogConnection(self.rows), self.storage))
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            # A separate thread releases the lock even on the defective version,
            # so a failed regression cannot deadlock the test runner.
            timer = threading.Timer(0.4, release.set)
            timer.start()
            self.addCleanup(timer.cancel)
            started = time.monotonic()
            second = asyncio.create_task(self.visual.search_image(
                png(), CatalogConnection(self.rows), self.storage))
            try:
                await asyncio.sleep(0.01)
                heartbeat_delay = time.monotonic() - started
            finally:
                release.set()
                await asyncio.gather(first, second)
        self.assertLess(heartbeat_delay, 0.25)

    async def test_status_manifest_io_does_not_execute_on_event_loop(self):
        thread_ids = []
        original = self.visual._read_manifest

        def read_manifest():
            thread_ids.append(threading.get_ident())
            return original()

        service = photo_search.PhotoSearch(visual_search=self.visual)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(photo_search=service)))
        with patch.object(self.visual, '_read_manifest', side_effect=read_manifest):
            self.assertEqual(await photo_search.photo_search_status(request),
                             {'enabled': True, 'mode': 'visual'})
        self.assertTrue(thread_ids)
        self.assertNotIn(threading.get_ident(), thread_ids)

    async def test_cancelled_backend_call_waits_for_its_actual_thread(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def work():
            entered.set()
            release.wait(2)
            finished.set()

        task = asyncio.create_task(self.visual._backend_call(work))
        self.assertTrue(await asyncio.to_thread(entered.wait, 1))
        try:
            task.cancel()
            await asyncio.sleep(0.01)
            self.assertFalse(task.done())
            self.assertFalse(finished.is_set())
        finally:
            release.set()
            result = await asyncio.gather(task, return_exceptions=True)
        self.assertIsInstance(result[0], asyncio.CancelledError)
        self.assertTrue(finished.is_set())

    async def test_missing_features_retry_is_shared_and_recovers_after_cooldown(self):
        rows = self.rows + [{'id': 2, 'image': image_key(2)}]
        now = time.time()
        with patch('app.visual_search.time.time', return_value=now):
            self.visual.rebuild_index(rows, 1, self.storage)
        self.storage.images[image_key(2)[7:]] = png('blue')
        self.storage.reads.clear()
        other_worker = visual_search.VisualSearch(self.visual.index_path)
        connection = CatalogConnection(rows)
        with patch('app.visual_search.time.time', return_value=now + 1):
            self.assertNotIn(2, await other_worker.search_image(png('blue'), connection, self.storage))
            self.assertNotIn(image_key(2)[7:], self.storage.reads)
        with patch('app.visual_search.time.time', return_value=now + 31):
            self.assertEqual((await other_worker.search_image(
                png('blue'), connection, self.storage))[0], 2)
        self.assertIsNotNone(other_worker._manifest['items']['2']['features'])
        self.assertNotIn('retry_after', other_worker._manifest['items']['2'])

    async def test_unreadable_object_is_retried_without_repeated_hot_loop(self):
        rows = self.rows + [{'id': 2, 'image': image_key(2)}]
        original_get = self.storage.get

        def get(key):
            if key == image_key(2)[7:]:
                raise OSError('controlled transient object failure')
            return original_get(key)

        with patch.object(self.storage, 'get', side_effect=get) as get_mock:
            with self.assertLogs('app.visual_search', level='WARNING'):
                self.visual.rebuild_index(rows, 1, self.storage)
            initial_calls = get_mock.call_count
            self.assertEqual(await self.visual.search_image(png(), CatalogConnection(rows), self.storage), [1])
            self.assertEqual(get_mock.call_count, initial_calls)
        self.storage.images[image_key(2)[7:]] = png('blue')
        self.assertEqual((await self.visual.search_image(
            png('blue'), CatalogConnection(rows, revision=2), self.storage))[0], 2)

    async def test_stale_retry_snapshot_cannot_roll_back_newer_catalog_index(self):
        current_rows = self.rows + [{'id': 2, 'image': image_key(2)}]
        with patch('app.visual_search.time.time', return_value=1000):
            self.visual.rebuild_index(current_rows, 54, self.storage)
        old_snapshot_worker = visual_search.VisualSearch(self.visual.index_path)
        manifest_path = self.visual.index_path / 'manifest.json'
        before = manifest_path.read_bytes()
        with patch('app.visual_search.time.time', return_value=1031):
            result = await old_snapshot_worker._backend_call(
                old_snapshot_worker._search, png(), 53, self.rows, self.storage, {1, 2})
        self.assertEqual(result, [1])
        self.assertEqual(old_snapshot_worker._manifest['revision'], 54)
        self.assertIn('2', old_snapshot_worker._manifest['items'])
        self.assertEqual(manifest_path.read_bytes(), before)


class BlockingVisual:
    enabled = True

    def __init__(self):
        self.entered = asyncio.Queue()
        self.release = asyncio.Event()
        self.active = 0

    async def search_image(self, *arguments, **keywords):
        self.active += 1
        self.entered.put_nowait(self.active)
        try:
            await self.release.wait()
            return []
        finally:
            self.active -= 1


class PhotoConcurrencyOwnershipTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.visual = BlockingVisual()
        self.service = photo_search.PhotoSearch(visual_search=self.visual)
        self.service._shared_reserve = Mock(return_value=True)
        self.request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(photo_search=self.service, storage=None)),
            client=SimpleNamespace(host='fixture-host'), headers={})
        self.payload = SimpleNamespace(
            data_base64=base64.b64encode(png()).decode(), category='', store_id=None)
        self.addCleanup(self.visual.release.set)

    async def start_search(self):
        task = asyncio.create_task(photo_search.search_photo(self.payload, self.request, None))
        await asyncio.wait_for(self.visual.entered.get(), 1)
        return task

    async def test_third_search_is_rejected_while_first_two_are_in_backend(self):
        first = await self.start_search()
        second = await self.start_search()
        try:
            self.assertEqual(self.service.in_flight, 2)
            with self.assertRaises(MallError) as error:
                await photo_search.search_photo(self.payload, self.request, None)
            self.assertEqual(error.exception.status_code, 429)
            self.assertEqual(self.visual.active, 2)
            self.assertEqual(self.service._shared_reserve.call_count, 2)
            self.assertEqual(len(self.service.attempts), 2)
        finally:
            self.visual.release.set()
            await asyncio.gather(first, second)
        self.assertEqual(self.service.in_flight, 0)

    async def test_cancellation_keeps_slot_until_real_backend_finishes(self):
        first = await self.start_search()
        second = await self.start_search()
        try:
            first.cancel()
            await asyncio.sleep(0.01)
            first.cancel()
            await asyncio.sleep(0.01)
            self.assertFalse(first.done())
            self.assertEqual(self.service.in_flight, 2)
            self.assertEqual(self.visual.active, 2)
            with self.assertRaises(MallError) as error:
                await photo_search.search_photo(self.payload, self.request, None)
            self.assertEqual(error.exception.status_code, 429)
        finally:
            self.visual.release.set()
            results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertIsInstance(results[0], asyncio.CancelledError)
        self.assertEqual(self.service.in_flight, 0)
        self.assertEqual(self.visual.active, 0)

    async def test_preprocessing_thread_retains_slot_after_cancellation(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = photo_search.prepare_image

        def prepare(encoded):
            entered.set()
            release.wait(2)
            return original(encoded)

        self.visual.release.set()
        with patch('app.photo_search.prepare_image', side_effect=prepare):
            task = asyncio.create_task(photo_search.search_photo(self.payload, self.request, None))
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            try:
                task.cancel()
                await asyncio.sleep(0.01)
                self.assertFalse(task.done())
                self.assertEqual(self.service.in_flight, 1)
            finally:
                release.set()
                result = await asyncio.gather(task, return_exceptions=True)
        self.assertIsInstance(result[0], asyncio.CancelledError)
        self.assertEqual(self.service.in_flight, 0)

    async def test_backend_exception_and_denied_shared_quota_release_slot(self):
        async def failing(*arguments, **keywords):
            raise MallError(503, 'controlled backend failure')

        with patch.object(self.visual, 'search_image', side_effect=failing):
            with self.assertRaises(MallError):
                await photo_search.search_photo(self.payload, self.request, None)
        self.assertEqual(self.service.in_flight, 0)
        self.service._shared_reserve.return_value = False
        with self.assertRaises(MallError) as error:
            await photo_search.search_photo(self.payload, self.request, None)
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(self.service.in_flight, 0)


class ImageFormatNormalizationTests(unittest.TestCase):
    def test_raster_metadata_containing_svg_does_not_invoke_svg_decoder(self):
        metadata = PngInfo()
        metadata.add_text('Comment', '<svg data from editor>')
        content = png(metadata=metadata)
        self.assertEqual(image_extension(content), 'png')
        decoder = SimpleNamespace(svg2png=Mock(side_effect=AssertionError('not SVG')))
        with patch.dict('sys.modules', {'cairosvg': decoder}):
            image = visual_search._catalog_pil_image(content)
        self.assertEqual(image.size, (48, 48))
        decoder.svg2png.assert_not_called()

    def test_only_real_svg_root_is_sent_to_optional_decoder(self):
        decoder = SimpleNamespace(svg2png=Mock(return_value=png('blue')))
        with patch.dict('sys.modules', {'cairosvg': decoder}):
            svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>'
            self.assertEqual(visual_search._catalog_pil_image(svg).getpixel((0, 0)), (0, 0, 255))
            for content in (b'<html><!-- <svg/> --></html>',
                            b'<svg xmlns="https://wrong.invalid/svg"/>'):
                with self.subTest(content=content), self.assertRaises(ValueError):
                    visual_search._catalog_pil_image(content)
        self.assertEqual(decoder.svg2png.call_count, 1)

    def test_rgba_and_palette_transparency_match_white_browser_background(self):
        rgba = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(rgba).rectangle((20, 20, 44, 44), fill=(200, 10, 10, 255))
        palette = Image.new('P', (64, 64), 0)
        palette.putpalette([0, 0, 0, 200, 10, 10] + [0] * (768 - 6))
        ImageDraw.Draw(palette).rectangle((20, 20, 44, 44), fill=1)
        palette.info['transparency'] = 0
        for image in (rgba, palette):
            with self.subTest(mode=image.mode):
                output = io.BytesIO()
                image.save(output, format='PNG')
                content = output.getvalue()
                indexed = visual_search._catalog_pil_image(content)
                self.assertEqual(indexed.getpixel((0, 0)), (255, 255, 255))
                prepared = photo_search.prepare_image(base64.b64encode(content).decode())
                query = Image.open(io.BytesIO(base64.b64decode(prepared.split(',')[1])))
                self.assertEqual(query.getpixel((0, 0)), (255, 255, 255))
                white = visual_search.white_background_rgb(image)
                self.assertEqual(visual_search.feature_distance(
                    visual_search.image_features(indexed), visual_search.image_features(white)), 0)

    def test_old_background_algorithm_requires_successful_atomic_rebuild(self):
        with tempfile.TemporaryDirectory() as directory:
            visual = visual_search.VisualSearch(directory)
            storage = MemoryStorage({image_key(1)[7:]: png()})
            rows = [{'id': 1, 'image': image_key(1)}]
            visual.rebuild_index(rows, 1, storage)
            path = Path(directory) / 'manifest.json'
            manifest = json.loads(path.read_text())
            manifest.update(version=2, algorithm='pHash-color-layout-edge-v1')
            old = json.dumps(manifest).encode()
            path.write_bytes(old)
            self.assertFalse(visual.enabled)
            with self.assertRaises(RuntimeError):
                visual.rebuild_index([{'id': 2, 'image': image_key(2)}], 2, storage)
            self.assertEqual(path.read_bytes(), old)
            visual.rebuild_index(rows, 1, storage)
            self.assertTrue(visual.enabled)
            self.assertEqual(visual._manifest['version'], 3)
            self.assertEqual(visual._manifest['algorithm'], 'pHash-color-layout-edge-white-v2')

    def test_publication_failure_preserves_disk_and_memory_index(self):
        with tempfile.TemporaryDirectory() as directory:
            visual = visual_search.VisualSearch(directory)
            storage = MemoryStorage({image_key(1)[7:]: png(), image_key(2)[7:]: png('blue')})
            visual.rebuild_index([{'id': 1, 'image': image_key(1)}], 1, storage)
            path = Path(directory) / 'manifest.json'
            old_disk, old_memory = path.read_bytes(), visual._manifest
            with patch('app.visual_search.os.replace', side_effect=OSError('controlled write error')):
                with self.assertRaises(OSError):
                    visual.rebuild_index([{'id': 2, 'image': image_key(2)}], 2, storage)
            self.assertEqual(path.read_bytes(), old_disk)
            self.assertIs(visual._manifest, old_memory)
            self.assertTrue(visual.enabled)
            self.assertEqual(list(Path(directory).glob('manifest-*.tmp')), [])


class PhotoReviewHTTPContract:
    def setUp(self):
        self.case = self.case_class('test_v02_identical_photo_ranks_matching_product_first')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_filters_are_applied_before_global_candidate_budget(self):
        case = self.case
        case.visual.candidates = 20
        for _ in range(21):
            case.add_product(case.images[1])
        for filters in ({'category': fixtures.BAG_CATEGORY}, {'store_id': 3},
                        {'category': fixtures.BAG_CATEGORY, 'store_id': 3}):
            with self.subTest(filters=filters):
                self.assertEqual(case.ids(case.search(**filters)), [3])

    def test_missing_image_recovers_when_catalog_changes(self):
        import hashlib
        case = self.case
        restored = fixtures.cup_photo(fixtures.BLUE, offset=1)
        key = hashlib.sha256(restored).hexdigest() + '.png'
        case.change_catalog('UPDATE products SET image=?,version=version+1 WHERE id=2',
                            ('/media/' + key,))
        self.assertNotIn(2, case.ids(case.search(restored)))
        case.application.state.storage.put(key, restored, 'image/png')
        case.change_catalog('UPDATE products SET stock=stock+1,version=version+1 WHERE id=2')
        self.assertEqual(case.ids(case.search(restored))[0], 2)

    def test_ineligible_products_do_not_consume_candidate_slots(self):
        case = self.case
        case.visual.candidates = 20
        for _ in range(21):
            case.add_product(case.images[1])
        case.change_catalog('UPDATE products SET stock=0,version=version+1 WHERE store_id=2')
        self.assertEqual(case.ids(case.search()), [3])
        case.change_catalog('UPDATE products SET stock=10,version=version+1 WHERE is_active=1')
        case.change_catalog('UPDATE stores SET is_active=0,version=version+1 WHERE id=2')
        self.assertEqual(case.ids(case.search()), [3])


class PhotoReviewWSGIHTTPTests(PhotoReviewHTTPContract, unittest.TestCase):
    case_class = fixtures.VisualPhotoWSGITests


@unittest.skipUnless(fixtures.FASTAPI_AVAILABLE, 'FastAPI/异步 SQLite 测试依赖未安装')
class PhotoReviewFastAPIHTTPTests(PhotoReviewHTTPContract, unittest.TestCase):
    case_class = fixtures.VisualPhotoFastAPITests
