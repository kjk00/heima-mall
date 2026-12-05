"""Dependency-free login captcha: distorted bitmap text rendered as PNG."""
import base64
import math
import secrets
import struct
import zlib

ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
LENGTH = 4
SCALE = 6
GLYPH_WIDTH, GLYPH_HEIGHT = 5, 7
MARGIN, GAP, JITTER = 10, 8, 6
WIDTH = 2 * MARGIN + LENGTH * GLYPH_WIDTH * SCALE + (LENGTH - 1) * GAP
HEIGHT = GLYPH_HEIGHT * SCALE + 2 * MARGIN + JITTER

# 5x7 bitmap rows, most significant bit on the left.
FONT = {
    'A': (0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    'B': (0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E),
    'C': (0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E),
    'D': (0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E),
    'E': (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F),
    'F': (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10),
    'G': (0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F),
    'H': (0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    'J': (0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C),
    'K': (0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11),
    'L': (0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F),
    'M': (0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11),
    'N': (0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11),
    'P': (0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10),
    'Q': (0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D),
    'R': (0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11),
    'S': (0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E),
    'T': (0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    'U': (0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    'V': (0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04),
    'W': (0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11),
    'X': (0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11),
    'Y': (0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04),
    'Z': (0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F),
    '2': (0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F),
    '3': (0x1F, 0x01, 0x02, 0x06, 0x01, 0x11, 0x0E),
    '4': (0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02),
    '5': (0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E),
    '6': (0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E),
    '7': (0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08),
    '8': (0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E),
    '9': (0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C),
}


def dark_color():
    return tuple(secrets.randbelow(100) + 20 for _ in range(3))


def png_bytes(width, height, pixels):
    raw = b''.join(b'\x00' + bytes(pixels[row * width * 3:(row + 1) * width * 3]) for row in range(height))

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


def _blend(pixels, x, y, color, coverage=255):
    if 0 <= x < WIDTH and 0 <= y < HEIGHT:
        offset = (y * WIDTH + x) * 3
        if coverage == 255:
            pixels[offset:offset + 3] = bytes(color)
        else:
            inverse = 255 - coverage
            for channel in range(3):
                pixels[offset + channel] = (pixels[offset + channel] * inverse
                                            + color[channel] * coverage) // 255


def _draw_curve(pixels, color, thickness=1):
    """Draw a bounded cubic curve across the image, rather than straight strikes."""
    points = ((-4, secrets.randbelow(HEIGHT)),
              (WIDTH // 3 + secrets.randbelow(25) - 12, secrets.randbelow(HEIGHT)),
              (WIDTH * 2 // 3 + secrets.randbelow(25) - 12, secrets.randbelow(HEIGHT)),
              (WIDTH + 4, secrets.randbelow(HEIGHT)))
    radius = thickness // 2
    for step in range(WIDTH * 2 + 1):
        t = step / (WIDTH * 2)
        inverse = 1 - t
        weights = (inverse ** 3, 3 * inverse ** 2 * t, 3 * inverse * t ** 2, t ** 3)
        x = round(sum(weight * point[0] for weight, point in zip(weights, points)))
        y = round(sum(weight * point[1] for weight, point in zip(weights, points)))
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                _blend(pixels, x + dx, y + dy, color)


def _glyph_mask(character):
    """Return a tightly bounded, independently warped antialiased glyph mask."""
    rows = FONT[character]
    source_width = 27 + secrets.randbelow(6)
    source_height = 38 + secrets.randbelow(7)
    angle = (secrets.randbelow(25) - 12) * math.pi / 180
    cosine, sine = math.cos(angle), math.sin(angle)
    shear = (secrets.randbelow(25) - 12) / 100
    bend_x = .7 + secrets.randbelow(9) / 10
    bend_y = .4 + secrets.randbelow(7) / 10
    phase_x = secrets.randbelow(629) / 100
    phase_y = secrets.randbelow(629) / 100
    extent_x = source_width / 2 + abs(shear) * source_height / 2 + bend_x
    extent_y = source_height / 2 + bend_y
    half_width = cosine * extent_x + abs(sine) * extent_y
    half_height = abs(sine) * extent_x + cosine * extent_y
    width, height = 29 + secrets.randbelow(5), 43 + secrets.randbelow(6)
    x_scale, y_scale = 2 * half_width / width, 2 * half_height / height
    x_wave, y_wave = math.tau / source_height, math.tau / source_width
    mask = bytearray(width * height)

    # Inverse mapping avoids holes from forward splatting. Four subpixel samples
    # keep strokes smooth and legible when the browser shrinks the small image.
    for y in range(height):
        for x in range(width):
            hits = 0
            for dy in (.25, .75):
                target_y = (y + dy - height / 2) * y_scale
                for dx in (.25, .75):
                    target_x = (x + dx - width / 2) * x_scale
                    rotated_x = cosine * target_x + sine * target_y
                    rotated_y = -sine * target_x + cosine * target_y
                    source_y = rotated_y - bend_y * math.sin(rotated_x * y_wave + phase_y)
                    source_x = rotated_x - shear * source_y - bend_x * math.sin(source_y * x_wave + phase_x)
                    column = (source_x / source_width + .5) * GLYPH_WIDTH
                    row = (source_y / source_height + .5) * GLYPH_HEIGHT
                    if 0 <= column < GLYPH_WIDTH and 0 <= row < GLYPH_HEIGHT:
                        hits += bool(rows[int(row)] & (1 << (GLYPH_WIDTH - 1 - int(column))))
            mask[y * width + x] = hits * 255 // 4

    occupied = [index for index, value in enumerate(mask) if value]
    left = min(index % width for index in occupied)
    right = max(index % width for index in occupied) + 1
    top, bottom = occupied[0] // width, occupied[-1] // width + 1
    cropped = bytearray().join(mask[y * width + left:y * width + right] for y in range(top, bottom))
    return right - left, bottom - top, cropped


def render(code):
    background = tuple(secrets.randbelow(12) + 242 for _ in range(3))
    pixels = bytearray(background * (WIDTH * HEIGHT))

    # Layer pale broad curves, short fragments and speckles behind the text.
    # Their contrast stays below the glyphs, so interference survives resizing
    # without covering distinguishing strokes of the deliberately small font.
    for _ in range(3):
        _draw_curve(pixels, tuple(secrets.randbelow(24) + 199 for _ in range(3)), thickness=2)
    for _ in range(22):
        x, y = secrets.randbelow(WIDTH), secrets.randbelow(HEIGHT)
        color = tuple(secrets.randbelow(20) + 209 for _ in range(3))
        for dx in range(3 + secrets.randbelow(6)):
            _blend(pixels, x + dx, y, color)
    for _ in range(150):
        _blend(pixels, secrets.randbelow(WIDTH), secrets.randbelow(HEIGHT),
               tuple(secrets.randbelow(45) + 175 for _ in range(3)))

    glyphs = [_glyph_mask(character) for character in code]
    gaps = [4 + secrets.randbelow(5) for _ in range(max(0, len(glyphs) - 1))]
    available = WIDTH - sum(width for width, _, _ in glyphs) - sum(gaps)
    left = 4 + secrets.randbelow(max(1, available - 7))
    ink = dark_color()
    for index, (width, height, mask) in enumerate(glyphs):
        top = 6 + secrets.randbelow(HEIGHT - height - 11)
        # All letters share ink, so a unique flat color cannot isolate a letter.
        color = ink
        for y in range(height):
            for x in range(width):
                coverage = mask[y * width + x]
                if coverage:
                    _blend(pixels, left + x, top + y, color, coverage)
        left += width + (gaps[index] if index < len(gaps) else 0)

    # Only one hairline uses the same ink; the other stays low contrast.
    # Both are curves crossing letter boundaries, with a fixed work budget.
    _draw_curve(pixels, ink)
    _draw_curve(pixels, tuple(secrets.randbelow(24) + 164 for _ in range(3)))
    return png_bytes(WIDTH, HEIGHT, pixels)


def generate():
    code = ''.join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    image = 'data:image/png;base64,' + base64.b64encode(render(code)).decode()
    return code, image
