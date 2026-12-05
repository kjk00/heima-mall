"""Rendering/protocol checks with synthetic codes and isolated SQLite state."""
import asyncio
import base64
from io import BytesIO
import math
import sqlite3
import struct
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from PIL import Image

from app import captcha, logic
from app.async_contract import SyncConnectionAdapter
from app.errors import MallError
from app.schemas import LoginInput

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
SYNTHETIC_CODE = 'ABCD'
FIXED_TIME = 1_800_000_000


def png_chunks(payload):
    """Parse framing and CRC independently of the application PNG encoder."""
    if payload[:8] != PNG_SIGNATURE:
        raise AssertionError('Invalid PNG signature')
    chunks, offset = [], 8
    while offset < len(payload):
        if offset + 12 > len(payload):
            raise AssertionError('Truncated PNG chunk')
        size = struct.unpack('>I', payload[offset:offset + 4])[0]
        end = offset + 12 + size
        if end > len(payload):
            raise AssertionError('Truncated PNG payload')
        kind, data = payload[offset + 4:offset + 8], payload[offset + 8:end - 4]
        checksum = struct.unpack('>I', payload[end - 4:end])[0]
        if checksum != zlib.crc32(kind + data) & 0xffffffff:
            raise AssertionError('PNG CRC mismatch')
        chunks.append((kind, data))
        offset = end
    if not chunks or chunks[0][0] != b'IHDR' or chunks[-1] != (b'IEND', b''):
        raise AssertionError('Invalid PNG chunk order')
    return chunks


def decoded_image(payload):
    image = Image.open(BytesIO(payload))
    image.load()
    return image


class CaptchaPNGTests(unittest.TestCase):
    def test_sample_images_decode_with_stable_dimensions_and_visible_color_range(self):
        self.assertEqual((captcha.WIDTH, captcha.HEIGHT, captcha.LENGTH), (164, 68, 4))
        for code in ('ABCD', 'WXYZ', '2345', '6789'):
            with self.subTest(sample_length=len(code)):
                payload = captcha.render(code)
                chunks = png_chunks(payload)
                self.assertEqual(struct.unpack('>IIBBBBB', chunks[0][1]), (164, 68, 8, 2, 0, 0, 0))
                image = decoded_image(payload)
                self.assertEqual(image.format, 'PNG')
                self.assertEqual((image.size, image.mode), ((164, 68), 'RGB'))
                extrema = image.getextrema()
                self.assertTrue(all(0 <= low <= high <= 255 for low, high in extrema))
                pixels = [color for _, color in image.getcolors(image.width * image.height)]
                self.assertTrue(any(max(pixel) < 180 for pixel in pixels), 'No visible dark text')
                self.assertTrue(any(min(pixel) > 225 for pixel in pixels), 'No light background')
                self.assertGreater(len(set(pixels)), 32, 'Image lacks color variation')

    def test_render_contains_no_textual_metadata_or_answer_fields(self):
        payload = captcha.render(SYNTHETIC_CODE)
        chunks = png_chunks(payload)
        self.assertTrue({kind for kind, _ in chunks} <= {b'IHDR', b'IDAT', b'IEND'},
                        'Captcha PNG must not carry textual or EXIF metadata')
        self.assertEqual(decoded_image(payload).info, {})

    def test_identical_code_gets_fresh_randomized_images(self):
        images = [captcha.render(SYNTHETIC_CODE) for _ in range(6)]
        self.assertEqual(len(set(images)), len(images), 'Rendering reused an image for one answer')

    def test_generation_preserves_alphabet_length_and_data_uri_protocol(self):
        for _ in range(8):
            code, uri = captcha.generate()
            self.assertTrue(len(code) == 4 and set(code) <= set(captcha.ALPHABET))
            self.assertTrue(uri.startswith('data:image/png;base64,'))
            payload = base64.b64decode(uri.partition(',')[2], validate=True)
            png_chunks(payload)
            self.assertEqual(decoded_image(payload).size, (164, 68))

    def test_render_batch_has_bounded_entropy_calls_and_payload_size(self):
        # Count bounded work rather than assert machine-dependent millisecond limits.
        original = captcha.secrets.randbelow
        for code in ('ABCD', 'WXYZ', '2345', '6789'):
            with patch.object(captcha.secrets, 'randbelow', wraps=original) as entropy:
                payload = captcha.render(code)
            self.assertLess(entropy.call_count, 10_000, 'Unexpected entropy/work amplification')
            self.assertLess(len(payload), 100_000, 'Unexpected PNG memory/payload amplification')

    def test_every_character_survives_extreme_transforms_layout_and_small_preview(self):
        # Fixed extremes exercise scale, warp, placement and gap boundaries without
        # relying on a fragile sequence/count of random-number requests. Repeating
        # each alphabet character checks its placement in all four positions.
        profiles = (('minimum', lambda limit: 0),
                    ('midpoint', lambda limit: limit // 2),
                    ('maximum', lambda limit: limit - 1))
        original_mask, original_blend = captcha._glyph_mask, captcha._blend
        for profile, choose in profiles:
            for character_index, character in enumerate(captcha.ALPHABET):
                with self.subTest(profile=profile, character_index=character_index):
                    masks, strokes = [], []

                    def bounded_entropy(limit):
                        self.assertGreater(limit, 0, 'Invalid random-number bound')
                        return choose(limit)

                    def capture_mask(value):
                        result = original_mask(value)
                        masks.append(result)
                        return result

                    def capture_blend(pixels, x, y, color, coverage=255):
                        # Background fragments are drawn before masks are built;
                        # curves are suppressed so this captures only glyph ink.
                        if len(masks) == captcha.LENGTH:
                            strokes.append((x, y, color, coverage))
                        return original_blend(pixels, x, y, color, coverage)

                    with patch.object(captcha.secrets, 'randbelow', side_effect=bounded_entropy), \
                            patch.object(captcha, '_glyph_mask', side_effect=capture_mask), \
                            patch.object(captcha, '_blend', side_effect=capture_blend), \
                            patch.object(captcha, '_draw_curve'):
                        image = decoded_image(captcha.render(character * captcha.LENGTH))

                    preview = image.resize((92, 38), Image.Resampling.LANCZOS)
                    self.assertEqual(len(masks), 4)
                    self.assertEqual(len({color for _, _, color, _ in strokes}), 1,
                                     'Letters must share ink rather than expose individual flat colors')
                    cursor, previous_right = 0, -1
                    for width, height, mask in masks:
                        self.assertTrue(1 <= width <= 33 and 1 <= height <= 48)
                        self.assertEqual(len(mask), width * height)
                        self.assertTrue(set(mask) <= {0, 63, 127, 191, 255})
                        occupied = [(index % width, index // width, value)
                                    for index, value in enumerate(mask) if value]
                        self.assertTrue(occupied, 'An alphabet glyph rendered empty')
                        self.assertEqual(min(x for x, _, _ in occupied), 0)
                        self.assertEqual(max(x for x, _, _ in occupied), width - 1)
                        self.assertEqual(min(y for _, y, _ in occupied), 0)
                        self.assertEqual(max(y for _, y, _ in occupied), height - 1)
                        drawn = strokes[cursor:cursor + len(occupied)]
                        self.assertEqual(len(drawn), len(occupied))
                        left = drawn[0][0] - occupied[0][0]
                        top = drawn[0][1] - occupied[0][1]
                        self.assertTrue(left >= 4 and top >= 6)
                        self.assertTrue(left + width <= captcha.WIDTH - 4)
                        self.assertTrue(top + height <= captcha.HEIGHT - 6)
                        self.assertGreater(left, previous_right, 'Glyph boxes overlap')
                        for (x, y, _, coverage), (mask_x, mask_y, expected) in zip(drawn, occupied):
                            self.assertTrue((x - left, y - top, coverage) == (mask_x, mask_y, expected),
                                            'Glyph coverage was lost or displaced during layout')
                        box = (math.floor(left * 92 / 164), math.floor(top * 38 / 68),
                               math.ceil((left + width) * 92 / 164), math.ceil((top + height) * 38 / 68))
                        small = preview.crop(box)
                        colors = small.getcolors(small.width * small.height)
                        self.assertGreater(sum(count for count, pixel in colors if max(pixel) < 190), 12,
                                           'Glyph loses visible dark strokes at the UI preview size')
                        previous_right = left + width - 1
                        cursor += len(occupied)
                    self.assertEqual(cursor, len(strokes), 'Unexpected extra glyph writes')


class CaptchaChallengeStateTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('app.mysql.MySQLDatabase.connect', side_effect=AssertionError('Real MySQL forbidden')))
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('External network forbidden')))
        self.raw = sqlite3.connect(':memory:', isolation_level=None)
        self.raw.row_factory = sqlite3.Row
        self.raw.execute('CREATE TABLE login_captchas(id TEXT PRIMARY KEY,code TEXT NOT NULL,expires_at INTEGER NOT NULL)')
        self.addCleanup(self.raw.close)
        self.connection = SyncConnectionAdapter(self.raw)
        state = SimpleNamespace(captcha_attempts=[], login_lock=threading.Lock())
        self.request = SimpleNamespace(headers={}, client=SimpleNamespace(host='198.51.100.42'),
                                       app=SimpleNamespace(state=state))

    def issue(self):
        image = 'data:image/png;base64,' + base64.b64encode(captcha.render(SYNTHETIC_CODE)).decode()
        with patch('app.captcha.generate', return_value=(SYNTHETIC_CODE, image)), \
                patch('app.logic.time.time', return_value=FIXED_TIME):
            return asyncio.run(logic.login_captcha(self.request, self.connection))

    def payload(self, identifier, code):
        return LoginInput(phone='13900000001', password='synthetic-only-password',
                          captcha_id=identifier, captcha_code=code)

    def consume(self, identifier, code, at=FIXED_TIME):
        with patch('app.logic.time.time', return_value=at):
            return asyncio.run(logic.consume_captcha(self.connection, self.payload(identifier, code)))

    def test_issue_returns_only_public_protocol_and_persists_five_minute_challenge(self):
        result = self.issue()
        self.assertEqual(set(result), {'captcha_id', 'image', 'expires_in'})
        self.assertEqual(result['expires_in'], 300)
        row = self.raw.execute('SELECT * FROM login_captchas WHERE id=?', (result['captcha_id'],)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['expires_at'], FIXED_TIME + 300)
        self.assertTrue(row['code'] == SYNTHETIC_CODE)
        payload = base64.b64decode(result['image'].partition(',')[2], validate=True)
        self.assertEqual(decoded_image(payload).size, (164, 68))

    def test_lowercase_answer_succeeds_once_and_replay_is_rejected(self):
        identifier = self.issue()['captcha_id']
        self.consume(identifier, SYNTHETIC_CODE.lower())
        self.assertEqual(self.raw.execute('SELECT COUNT(*) FROM login_captchas').fetchone()[0], 0)
        with self.assertRaises(MallError) as failure:
            self.consume(identifier, SYNTHETIC_CODE)
        self.assertEqual(failure.exception.status_code, 400)

    def test_wrong_answer_also_consumes_challenge(self):
        identifier = self.issue()['captcha_id']
        for answer in ('ZZZZ', SYNTHETIC_CODE):
            with self.assertRaises(MallError) as failure:
                self.consume(identifier, answer)
            self.assertEqual(failure.exception.status_code, 400)
        self.assertEqual(self.raw.execute('SELECT COUNT(*) FROM login_captchas').fetchone()[0], 0)

    def test_expiry_boundary_rejects_and_consumes_exactly_at_expiration(self):
        identifier = self.issue()['captcha_id']
        with self.assertRaises(MallError) as failure:
            self.consume(identifier, SYNTHETIC_CODE, at=FIXED_TIME + 300)
        self.assertEqual(failure.exception.status_code, 400)
        self.assertEqual(self.raw.execute('SELECT COUNT(*) FROM login_captchas').fetchone()[0], 0)

    def test_answer_is_valid_until_the_second_before_expiry(self):
        identifier = self.issue()['captcha_id']
        self.consume(identifier, SYNTHETIC_CODE, at=FIXED_TIME + 299)
        self.assertFalse(self.raw.in_transaction)


if __name__ == '__main__':
    unittest.main()
