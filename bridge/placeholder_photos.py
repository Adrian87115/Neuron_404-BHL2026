"""
Placeholder drone photos for the mock data, written as real baseline JPEG files.

Standard library only: a tiny JPEG encoder (8x8 DCT, standard quantization and
Huffman tables, YCbCr 4:4:4) plus a few procedural "aerial" scenes, one per
danger type. The pictures are obviously synthetic, which is intended: they
exist so the dashboard's photo viewer can be developed and demoed offline.

    from placeholder_photos import write_placeholder
    write_placeholder(Path("photos/DG_001_1.jpg"), "fire", variant=0)
"""

import math
import random
import struct
from pathlib import Path

WIDTH, HEIGHT = 320, 240  # multiples of 8, so there are no partial blocks
QUALITY = 80

# ===========================================================================
# JPEG encoder
# ===========================================================================

# Annex K standard tables, in natural (row-major) order.
_LUMA_Q = [
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
]
_CHROMA_Q = [
    17, 18, 24, 47, 99, 99, 99, 99,
    18, 21, 26, 66, 99, 99, 99, 99,
    24, 26, 56, 99, 99, 99, 99, 99,
    47, 66, 99, 99, 99, 99, 99, 99,
] + [99] * 32

# One DC and one AC table (the standard luminance ones) serve all three
# components: they cover every symbol, so they are valid for chroma too.
_DC_BITS = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
_DC_VALS = list(range(12))
_AC_BITS = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D]
_AC_VALS = [
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12, 0x21, 0x31, 0x41, 0x06,
    0x13, 0x51, 0x61, 0x07, 0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xA1, 0x08,
    0x23, 0x42, 0xB1, 0xC1, 0x15, 0x52, 0xD1, 0xF0, 0x24, 0x33, 0x62, 0x72,
    0x82, 0x09, 0x0A, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2A, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3A, 0x43, 0x44, 0x45,
    0x46, 0x47, 0x48, 0x49, 0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59,
    0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6A, 0x73, 0x74, 0x75,
    0x76, 0x77, 0x78, 0x79, 0x7A, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9A, 0xA2, 0xA3,
    0xA4, 0xA5, 0xA6, 0xA7, 0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6,
    0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9,
    0xCA, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xE1, 0xE2,
    0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xF1, 0xF2, 0xF3, 0xF4,
    0xF5, 0xF6, 0xF7, 0xF8, 0xF9, 0xFA,
]

# ZIGZAG[k] = natural index of the k-th coefficient in zig-zag order.
ZIGZAG = [
    r * 8 + c
    for r, c in sorted(
        ((r, c) for r in range(8) for c in range(8)),
        key=lambda p: (p[0] + p[1], p[0] if (p[0] + p[1]) % 2 else p[1]),
    )
]

# DCT basis: COS[u][x] = c(u)/2 * cos((2x+1) u pi / 16)
COS = [
    [(math.sqrt(0.5) if u == 0 else 1.0) / 2 * math.cos((2 * x + 1) * u * math.pi / 16) for x in range(8)]
    for u in range(8)
]


def _scaled_table(base, quality):
    scale = 5000 / quality if quality < 50 else 200 - 2 * quality
    return [max(1, min(255, int((q * scale + 50) // 100))) for q in base]


def _huffman_codes(bits, vals):
    """Canonical Huffman codes: symbol -> (code, length)."""
    codes, code, k = {}, 0, 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            codes[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return codes


_DC_CODES = _huffman_codes(_DC_BITS, _DC_VALS)
_AC_CODES = _huffman_codes(_AC_BITS, _AC_VALS)


class _BitWriter:
    def __init__(self):
        self.out = bytearray()
        self.acc = 0
        self.n = 0

    def write(self, value, length):
        self.acc = (self.acc << length) | (value & ((1 << length) - 1))
        self.n += length
        while self.n >= 8:
            self.n -= 8
            byte = (self.acc >> self.n) & 0xFF
            self.out.append(byte)
            if byte == 0xFF:
                self.out.append(0x00)  # byte stuffing
        self.acc &= (1 << self.n) - 1

    def flush(self):
        if self.n:
            self.write((1 << (8 - self.n)) - 1, 8 - self.n)  # pad with 1-bits


def _magnitude(value):
    """(size category, amplitude bits) of a DC difference or AC coefficient."""
    size = abs(value).bit_length()
    return size, (value if value >= 0 else value + (1 << size) - 1)


def _encode_block(writer, block, qtable, previous_dc):
    """DCT, quantize and entropy-code one 8x8 block. Returns the new DC value."""
    # Separable 2D DCT: rows, then columns.
    rows = [[sum(COS[u][x] * block[y * 8 + x] for x in range(8)) for u in range(8)] for y in range(8)]
    coeffs = [0] * 64
    for v in range(8):
        cv = COS[v]
        for u in range(8):
            coeffs[v * 8 + u] = sum(cv[y] * rows[y][u] for y in range(8))
    quant = [int(round(coeffs[ZIGZAG[k]] / qtable[ZIGZAG[k]])) for k in range(64)]

    diff = quant[0] - previous_dc
    size, bits = _magnitude(diff)
    writer.write(*_DC_CODES[size])
    if size:
        writer.write(bits, size)

    run = 0
    for k in range(1, 64):
        value = quant[k]
        if value == 0:
            run += 1
            continue
        while run > 15:
            writer.write(*_AC_CODES[0xF0])  # ZRL: 16 zeros
            run -= 16
        size, bits = _magnitude(value)
        writer.write(*_AC_CODES[(run << 4) | size])
        writer.write(bits, size)
        run = 0
    if run:
        writer.write(*_AC_CODES[0x00])  # EOB
    return quant[0]


def _segment(marker, payload):
    return struct.pack(">BBH", 0xFF, marker, len(payload) + 2) + payload


def encode_jpeg(pixels, width, height, quality=QUALITY):
    """pixels: flat list of (r, g, b) tuples, row-major. Returns JPEG bytes."""
    if width % 8 or height % 8:
        raise ValueError("width and height must be multiples of 8")
    luma_q = _scaled_table(_LUMA_Q, quality)
    chroma_q = _scaled_table(_CHROMA_Q, quality)

    # RGB -> level-shifted YCbCr planes.
    planes = ([], [], [])
    for r, g, b in pixels:
        planes[0].append(0.299 * r + 0.587 * g + 0.114 * b - 128)
        planes[1].append(-0.168736 * r - 0.331264 * g + 0.5 * b)
        planes[2].append(0.5 * r - 0.418688 * g - 0.081312 * b)

    writer = _BitWriter()
    dc = [0, 0, 0]
    tables = (luma_q, chroma_q, chroma_q)
    for by in range(0, height, 8):
        for bx in range(0, width, 8):
            for comp in range(3):
                plane = planes[comp]
                block = [plane[(by + y) * width + bx + x] for y in range(8) for x in range(8)]
                dc[comp] = _encode_block(writer, block, tables[comp], dc[comp])
    writer.flush()

    out = bytearray(b"\xFF\xD8")  # SOI
    out += _segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    out += _segment(0xDB, bytes([0]) + bytes(luma_q[i] for i in ZIGZAG)
                    + bytes([1]) + bytes(chroma_q[i] for i in ZIGZAG))
    out += _segment(0xC0, struct.pack(">BHHB", 8, height, width, 3)
                    + bytes([1, 0x11, 0, 2, 0x11, 1, 3, 0x11, 1]))
    out += _segment(0xC4, bytes([0x00]) + bytes(_DC_BITS) + bytes(_DC_VALS)
                    + bytes([0x10]) + bytes(_AC_BITS) + bytes(_AC_VALS))
    out += _segment(0xDA, bytes([3, 1, 0x00, 2, 0x00, 3, 0x00, 0, 63, 0]))
    out += writer.out
    out += b"\xFF\xD9"  # EOI
    return bytes(out)


# ===========================================================================
# Procedural scenes
# ===========================================================================

def _clamp(v):
    return 0 if v < 0 else 255 if v > 255 else int(v)


def _mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def _blob(x, y, cx, cy, r):
    """Soft round falloff: 1 at the centre, 0 at distance r."""
    d = math.hypot(x - cx, y - cy) / r
    return max(0.0, 1.0 - d * d)


def _render(danger_type, variant):
    """A top-down 'drone camera' frame: rooftops, streets, and the hazard."""
    rng = random.Random(f"{danger_type}-{variant}")
    w, h = WIDTH, HEIGHT

    # City block layout: a few rectangles (rooftops) on asphalt.
    roofs = []
    for _ in range(7):
        rw, rh = rng.randint(50, 110), rng.randint(40, 90)
        rx, ry = rng.randint(-20, w - 30), rng.randint(-20, h - 30)
        shade = rng.randint(120, 175)
        roofs.append((rx, ry, rw, rh, (shade, shade - 8, shade - 18)))

    cx = w * (0.45 + 0.12 * (variant - 0.5))
    cy = h * (0.48 + 0.08 * (variant - 0.5))
    blobs = [(cx + rng.uniform(-40, 40), cy + rng.uniform(-30, 30), rng.uniform(25, 60)) for _ in range(6)]

    pixels = []
    for y in range(h):
        for x in range(w):
            # Asphalt with a little grain, then rooftops.
            g = 78 + rng.randint(-6, 6)
            col = (g, g + 2, g + 6)
            for rx, ry, rw, rh, shade in roofs:
                if rx <= x < rx + rw and ry <= y < ry + rh:
                    edge = x - rx < 3 or y - ry < 3 or rx + rw - x <= 3 or ry + rh - y <= 3
                    col = tuple(c * (0.75 if edge else 1.0) for c in shade)
                    break

            if danger_type == "fire":
                heat = _blob(x, y, cx, cy, 34)
                smoke = max(_blob(x, y, bx + (y - cy) * -0.4, by, br) for bx, by, br in blobs)
                col = _mix(col, (150, 150, 155), min(1.0, smoke * 0.9))
                col = _mix(col, (255, 120 + 100 * heat, 30), min(1.0, heat * 1.6))
            elif danger_type == "collapse":
                rubble = _blob(x, y, cx, cy, 70)
                if rubble > 0:
                    grain = rng.randint(-40, 40)
                    col = _mix(col, (150 + grain, 135 + grain, 115 + grain), min(1.0, rubble * 1.8))
                dust = _blob(x, y, cx + 30, cy - 20, 90)
                col = _mix(col, (205, 195, 175), dust * 0.45)
            elif danger_type == "hazmat":
                cloud = max(_blob(x, y, bx, by, br * 1.3) for bx, by, br in blobs)
                col = _mix(col, (190, 220, 60), min(0.85, cloud))
            elif danger_type == "medical":
                # A person lying down plus a red-cross ground marker.
                body = _blob(x * 1.0, y * 2.2, cx, cy * 2.2, 22)
                col = _mix(col, (40, 90, 200), min(1.0, body * 2.5))
                mx, my = cx + 55, cy - 40
                if abs(x - mx) < 14 and abs(y - my) < 14:
                    col = (240, 240, 240)
                    if abs(x - mx) < 4 or abs(y - my) < 4:
                        col = (215, 30, 35)
            pixels.append(col)

    # Detection box around the hazard (amber), drawn like an onboard overlay.
    box = (int(cx - 60), int(cy - 48), int(cx + 60), int(cy + 48))
    for y in range(h):
        for x in range(w):
            on_x = box[0] <= x <= box[2] and (abs(y - box[1]) <= 1 or abs(y - box[3]) <= 1)
            on_y = box[1] <= y <= box[3] and (abs(x - box[0]) <= 1 or abs(x - box[2]) <= 1)
            if on_x or on_y:
                pixels[y * w + x] = (255, 196, 0)

    # Camera crosshair and corner brackets.
    for i in range(-10, 11):
        for px, py in ((w // 2 + i, h // 2), (w // 2, h // 2 + i)):
            pixels[py * w + px] = (255, 255, 255)
    for x0, y0, dx, dy in ((6, 6, 1, 1), (w - 7, 6, -1, 1), (6, h - 7, 1, -1), (w - 7, h - 7, -1, -1)):
        for i in range(18):
            pixels[y0 * w + x0 + dx * i] = (255, 255, 255)
            pixels[(y0 + dy * i) * w + x0] = (255, 255, 255)

    return [(_clamp(r), _clamp(g), _clamp(b)) for r, g, b in pixels]


def write_placeholder(path, danger_type, variant=0, overwrite=False):
    """Write one placeholder JPEG. Returns True if a file was written."""
    path = Path(path)
    if path.exists() and not overwrite:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    data = encode_jpeg(_render(danger_type, variant), WIDTH, HEIGHT)
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(data)
    temp.replace(path)
    return True


if __name__ == "__main__":
    import sys

    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "photos")
    for kind in ("fire", "collapse", "hazmat", "medical"):
        write_placeholder(folder / f"sample_{kind}.jpg", kind, overwrite=True)
        print("wrote", folder / f"sample_{kind}.jpg")
