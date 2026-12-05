"""Offline storage fault injection: durable local copies, replay and HTTP errors."""
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.errors import MallError
from app.media import media_bytes
from app.storage import LocalStorage, MinioStorage, ObjectStorage


CONTENT = b'synthetic image bytes'
KEY = hashlib.sha256(CONTENT).hexdigest() + '.png'


class Primary:
    def __init__(self):
        self.objects = {}
        self.available = True
        self.puts = []
        self.deletes = []

    def check(self):
        if not self.available:
            raise ConnectionError('synthetic private endpoint and credential')

    def put(self, key, content, content_type):
        self.puts.append((key, content, content_type))
        self.check()
        self.objects[key] = content

    def get(self, key):
        self.check()
        return self.objects.get(key)

    def delete(self, key):
        self.deletes.append(key)
        self.check()
        self.objects.pop(key, None)


class MediaFallbackTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-storage-faults-'))
        self.root = Path(self.directory) / 'uploads'
        self.primary = Primary()
        self.storage = ObjectStorage(self.root, self.primary)
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('External network forbidden')))

    def pending(self):
        directory = self.root / '.storage-pending'
        return list(directory.iterdir()) if directory.exists() else []

    def assert_unavailable(self, callback):
        with self.assertRaises(MallError) as failure:
            callback()
        self.assertEqual(failure.exception.status_code, 503)
        self.assertNotIn('credential', failure.exception.detail)

    def queue_upload(self, key=KEY, content=CONTENT):
        self.primary.available = False
        self.storage.put(key, content, 'image/png')

    def test_successful_primary_upload_always_has_a_durable_local_copy(self):
        self.storage.put(KEY, CONTENT, 'image/png')
        self.assertEqual(self.primary.objects[KEY], CONTENT)
        self.assertEqual(self.storage.local.get(KEY), CONTENT)
        self.assertEqual(self.pending(), [])
        self.primary.available = False
        self.assertEqual(media_bytes(self.storage, KEY), (CONTENT, 'image/png'))

    def test_failed_primary_upload_retains_content_and_durable_replay_metadata(self):
        self.queue_upload()
        self.assertEqual(self.storage.local.get(KEY), CONTENT)
        record = json.loads(self.pending()[0].read_text())
        self.assertEqual(record, {'operation': 'put', 'content_type': 'image/png',
                                  'size': len(CONTENT), 'sha256': hashlib.sha256(CONTENT).hexdigest()})
        self.assertEqual(self.storage.get(KEY), CONTENT)

    def test_restart_replays_only_the_requested_batch_and_keeps_mime_type(self):
        for number in range(3):
            self.queue_upload(f'fixture-{number}.png', bytes([number]))
        self.primary.available = True
        restarted = ObjectStorage(self.root, self.primary)
        first = restarted.reconcile_pending(limit=1)
        self.assertEqual((first['processed'], first['uploaded'], first['failed']), (1, 1, 0))
        self.assertTrue(first['more_pending'])
        self.assertEqual(len(self.pending()), 2)
        second = restarted.reconcile_pending(limit=2)
        self.assertEqual((second['processed'], second['uploaded'], second['failed']), (2, 2, 0))
        self.assertFalse(second['more_pending'])
        self.assertEqual(self.pending(), [])
        self.assertEqual(len(self.primary.objects), 3)
        self.assertTrue(all(kind == 'image/png' for _, _, kind in self.primary.puts))

    def test_replay_stops_at_first_remote_failure_and_preserves_every_record(self):
        for number in range(3):
            self.queue_upload(f'pending-{number}.png', bytes([number]))
        self.primary.puts.clear()
        restarted = ObjectStorage(self.root, self.primary)
        stats = restarted.reconcile_pending(limit=3)
        self.assertEqual((stats['processed'], stats['failed'], stats['uploaded']), (1, 1, 0))
        self.assertEqual(len(self.primary.puts), 1)
        self.assertEqual(len(self.pending()), 3)
        self.assertFalse(stats['available'])
        self.assertEqual(restarted.reconcile_pending(limit=3)['processed'], 0)

    def test_replay_rejects_a_missing_or_changed_local_copy(self):
        self.queue_upload()
        (self.root / KEY).write_bytes(b'corrupted local data')
        self.primary.available = True
        self.primary.puts.clear()
        stats = ObjectStorage(self.root, self.primary).reconcile_pending()
        self.assertEqual(stats['failed'], 1)
        self.assertEqual(self.primary.puts, [])
        self.assertEqual(len(self.pending()), 1)

    def test_local_failure_does_not_publish_remote_only_upload_even_when_primary_is_healthy(self):
        with patch.object(self.storage.local, 'put', side_effect=OSError(errno.ENOSPC, 'disk full')):
            self.assert_unavailable(lambda: self.storage.put(KEY, CONTENT))
        self.assertEqual(self.primary.puts, [])
        self.assertNotIn(KEY, self.primary.objects)

    def test_failure_to_persist_retry_intent_cannot_claim_upload_success(self):
        with patch.object(self.storage, '_record', side_effect=OSError('journal unavailable')):
            self.assert_unavailable(lambda: self.storage.put(KEY, CONTENT))
        self.assertEqual(self.primary.puts, [])

    def test_both_backends_failing_never_claims_success(self):
        self.primary.available = False
        with patch.object(self.storage.local, 'put', side_effect=PermissionError('local denied')):
            self.assert_unavailable(lambda: self.storage.put(KEY, CONTENT))
        self.assert_unavailable(lambda: self.storage.get(KEY))

    def test_legacy_remote_read_is_cached_and_survives_a_later_outage(self):
        self.primary.objects[KEY] = CONTENT
        self.assertEqual(self.storage.get(KEY), CONTENT)
        self.assertEqual(self.storage.local.get(KEY), CONTENT)
        self.primary.available = False
        self.assertEqual(self.storage.get(KEY), CONTENT)

    def test_legacy_remote_read_still_succeeds_if_optional_local_cache_fails(self):
        self.primary.objects[KEY] = CONTENT
        with patch.object(self.storage.local, 'put', side_effect=PermissionError('cache denied')):
            self.assertEqual(media_bytes(self.storage, KEY), (CONTENT, 'image/png'))

    def test_remote_outage_without_local_copy_is_503_not_404_including_cooldown(self):
        self.primary.available = False
        for _ in range(2):
            self.assert_unavailable(lambda: media_bytes(self.storage, KEY))
            self.assert_unavailable(lambda: self.storage.exists(KEY))

    def test_confirmed_absence_is_404_and_invalid_names_do_not_touch_storage(self):
        for instance in (self.storage, ObjectStorage(self.root)):
            with self.assertRaises(MallError) as failure:
                media_bytes(instance, KEY)
            self.assertEqual(failure.exception.status_code, 404)
        with patch.object(self.storage, 'get', side_effect=AssertionError('Invalid path reached storage')):
            for filename in ('../secret', '/tmp/secret', '..\\secret', 'invalid.png'):
                with self.subTest(filename=filename), self.assertRaises(MallError) as failure:
                    media_bytes(self.storage, filename)
                self.assertEqual(failure.exception.status_code, 404)

    def test_local_read_failure_is_not_misreported_as_confirmed_absence(self):
        with patch.object(self.storage.local, 'get', side_effect=PermissionError('unreadable')):
            self.assert_unavailable(lambda: media_bytes(self.storage, KEY))

    def test_storage_rejects_traversal_and_symlinks_without_reading_or_overwriting_target(self):
        local = LocalStorage(self.root)
        for key in ('../secret', '/tmp/secret', '..', '.storage-pending/secret', 'a\\b'):
            for operation in (local.get, local.delete, lambda value: local.put(value, CONTENT, 'image/png')):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    operation(key)
        self.root.mkdir(parents=True, exist_ok=True)
        outside = Path(self.directory) / 'outside'
        outside.write_bytes(b'private')
        (self.root / KEY).symlink_to(outside)
        with self.assertRaises(OSError):
            local.get(KEY)
        self.assert_unavailable(lambda: self.storage.put(KEY, CONTENT))
        self.assertEqual(outside.read_bytes(), b'private')

    def test_simultaneous_instances_keep_a_single_immutable_local_object(self):
        instances = (self.storage, ObjectStorage(self.root, self.primary))
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda number: instances[number % 2].put(KEY, CONTENT, 'image/png'), range(16)))
        self.assertTrue(all(value == KEY for value in results))
        self.assertEqual(self.storage.local.get(KEY), CONTENT)
        with self.assertRaises(MallError) as failure:
            self.storage.put(KEY, b'changed content')
        self.assertEqual(failure.exception.status_code, 409)
        self.assertEqual(self.primary.objects[KEY], CONTENT)

    def test_deleted_queued_upload_never_reappears_after_restart_or_remote_recovery(self):
        self.queue_upload()
        # Represent an earlier successful remote copy still present during outage.
        self.primary.objects[KEY] = CONTENT
        self.storage.delete(KEY)
        self.assertIsNone(self.storage.get(KEY))
        self.assertFalse(self.storage.exists(KEY))
        self.primary.available = True
        restarted = ObjectStorage(self.root, self.primary)
        self.assertIsNone(restarted.get(KEY))
        stats = restarted.reconcile_pending()
        self.assertEqual((stats['deleted'], stats['uploaded']), (1, 0))
        self.assertNotIn(KEY, self.primary.objects)
        self.assertEqual(self.pending(), [])
        self.assertIsNone(ObjectStorage(self.root, self.primary).get(KEY))
        with self.assertRaises(MallError) as failure:
            restarted.put(KEY, CONTENT)
        self.assertEqual(failure.exception.status_code, 409)

    def test_delete_waiting_for_inflight_replay_wins_without_resurrection(self):
        self.queue_upload()
        self.primary.available = True
        entered, release = threading.Event(), threading.Event()
        original = self.primary.put

        def held_put(*args):
            entered.set()
            if not release.wait(3):
                raise AssertionError('Synthetic replay not released')
            return original(*args)

        restarted = ObjectStorage(self.root, self.primary)
        with patch.object(self.primary, 'put', side_effect=held_put), ThreadPoolExecutor(max_workers=2) as executor:
            replay = executor.submit(restarted.reconcile_pending)
            try:
                self.assertTrue(entered.wait(2))
                deletion = executor.submit(self.storage.delete, KEY)
            finally:
                release.set()
            self.assertEqual(replay.result(timeout=3)['uploaded'], 1)
            deletion.result(timeout=3)
        self.assertIsNone(restarted.get(KEY))
        self.assertEqual(restarted.reconcile_pending()['deleted'], 1)
        self.assertNotIn(KEY, self.primary.objects)

    def test_reconcile_limit_validation_and_no_primary_are_bounded(self):
        for limit in (0, -1, 101, True, 1.5):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.storage.reconcile_pending(limit)
        stats = ObjectStorage(self.root).reconcile_pending(limit=1)
        self.assertEqual((stats['processed'], stats['failed'], stats['available']), (0, 0, False))

    def test_reconcile_skips_an_inflight_key_without_waiting_or_marking_remote_failed(self):
        self.queue_upload()
        self.primary.available = True
        restarted = ObjectStorage(self.root, self.primary)
        with self.storage._guard(KEY), ThreadPoolExecutor(max_workers=1) as executor:
            stats = executor.submit(restarted.reconcile_pending).result(timeout=1)
        self.assertEqual((stats['processed'], stats['skipped'], stats['failed']), (1, 1, 0))
        self.assertTrue(stats['available'])
        self.assertTrue(stats['more_pending'])
        self.assertEqual(restarted.reconcile_pending()['uploaded'], 1)

    def test_reconcile_never_reads_an_unpublished_journal_temporary(self):
        import app.storage as module
        entered, release = threading.Event(), threading.Event()
        replace = module.os.replace

        def held_replace(source, target):
            if Path(target).parent.name == '.storage-pending':
                entered.set()
                if not release.wait(3):
                    raise AssertionError('Synthetic journal publish not released')
            return replace(source, target)

        with patch('app.storage.os.replace', side_effect=held_replace), ThreadPoolExecutor(max_workers=1) as executor:
            upload = executor.submit(self.storage.put, KEY, CONTENT)
            try:
                self.assertTrue(entered.wait(2))
                stats = ObjectStorage(self.root, self.primary).reconcile_pending()
                self.assertEqual((stats['processed'], stats['failed']), (0, 0))
            finally:
                release.set()
            self.assertEqual(upload.result(timeout=3), KEY)


class MinioTransportTests(unittest.TestCase):
    def test_transport_sets_connect_read_deadlines_and_disables_http_retries(self):
        with patch('minio.Minio') as constructor:
            constructor.return_value.bucket_exists.return_value = True
            MinioStorage('storage.invalid:9000', 'synthetic', 'synthetic-secret', 'fixture',
                         connect_timeout=0.2, read_timeout=0.4)
        transport = constructor.call_args.kwargs['http_client']
        timeout = transport.connection_pool_kw['timeout']
        retries = transport.connection_pool_kw['retries']
        self.assertEqual((timeout.connect_timeout, timeout.read_timeout), (0.2, 0.4))
        self.assertEqual((retries.total, retries.connect, retries.read, retries.redirect, retries.status), (0, 0, 0, 0, 0))
        transport.clear()

    def test_missing_bucket_is_an_outage_while_missing_object_is_confirmed_absence(self):
        from minio.error import S3Error
        with patch('minio.Minio') as constructor, tempfile.TemporaryDirectory() as directory:
            constructor.return_value.bucket_exists.return_value = True
            primary = MinioStorage('storage.invalid:9000', 'synthetic', 'synthetic-secret', 'fixture')
            for code, expected in (('NoSuchBucket', 503), ('NoSuchKey', 404)):
                constructor.return_value.get_object.side_effect = S3Error(
                    response=None, code=code, message='synthetic', resource='/fixture',
                    request_id='fixture-request', host_id='fixture-host')
                instance = ObjectStorage(Path(directory) / code, primary)
                with self.subTest(code=code), self.assertRaises(MallError) as failure:
                    media_bytes(instance, KEY)
                self.assertEqual(failure.exception.status_code, expected)


if __name__ == '__main__':
    unittest.main()
