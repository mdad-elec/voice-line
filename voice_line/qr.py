"""A QR code for the terminal: the call page's address shown by `voice-line setup`, so a phone can open it. Byte mode, error
correction level M, versions 1 to 20, with no dependency. It follows ISO/IEC 18004 (the algorithm as described in Project
Nayuki's QR Code generator write-up); tests/test_qr.py reads symbols back with a real decoder (zbarimg) where one is
installed.

    encode(text) -> [[bool]]       the modules, True = dark
    terminal(text) -> str          two rows of modules per line, black on white, with a quiet zone"""
from __future__ import annotations

# (version 1..20) error-correction codewords per block, and the number of blocks, at level M
_ECC_M = [None, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26]
_BLOCKS_M = [None, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16]
_FORMAT_M = 0           # level M's two format bits
MAX_VERSION = 20


def _raw_modules(ver):
    n = (16 * ver + 128) * ver + 64
    if ver >= 2:
        align = ver // 7 + 2
        n -= (25 * align - 10) * align - 55
        if ver >= 7:
            n -= 36
    return n


def _data_codewords(ver):
    return _raw_modules(ver) // 8 - _ECC_M[ver] * _BLOCKS_M[ver]


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    out = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            out[j] = _gf_mul(out[j], root)
            if j + 1 < degree:
                out[j] ^= out[j + 1]
        root = _gf_mul(root, 0x02)
    return out


def _rs_remainder(data, divisor):
    out = [0] * len(divisor)
    for b in data:
        factor = b ^ out.pop(0)
        out.append(0)
        for i, coef in enumerate(divisor):
            out[i] ^= _gf_mul(coef, factor)
    return out


def _codewords(data, ver):
    """Data bytes -> the final interleaved codewords (data padded, error correction added)."""
    bits = []

    def put(value, n):
        bits.extend((value >> i) & 1 for i in reversed(range(n)))
    put(0b0100, 4)
    put(len(data), 8 if ver <= 9 else 16)
    for b in data:
        put(b, 8)
    cap = _data_codewords(ver) * 8
    put(0, min(4, cap - len(bits)))
    put(0, (-len(bits)) % 8)
    pad = 0xEC
    while len(bits) < cap:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    nblocks, ecc = _BLOCKS_M[ver], _ECC_M[ver]
    raw = _raw_modules(ver) // 8
    short = nblocks - raw % nblocks
    short_len = raw // nblocks
    div = _rs_divisor(ecc)
    blocks, k = [], 0
    for i in range(nblocks):
        dat = words[k:k + short_len - ecc + (0 if i < short else 1)]
        k += len(dat)
        e = _rs_remainder(dat, div)
        if i < short:
            dat = dat + [0]
        blocks.append(dat + e)
    out = []
    for i in range(len(blocks[0])):
        for j, blk in enumerate(blocks):
            if i != short_len - ecc or j >= short:
                out.append(blk[i])
    return out


def _alignment(ver, size):
    if ver == 1:
        return []
    n = ver // 7 + 2
    step = (ver * 8 + n * 3 + 5) // (n * 4 - 4) * 2
    return list(reversed([size - 7 - i * step for i in range(n - 1)] + [6]))


class _Grid:
    def __init__(self, ver):
        self.ver, self.size = ver, ver * 4 + 17
        self.m = [[False] * self.size for _ in range(self.size)]
        self.f = [[False] * self.size for _ in range(self.size)]

    def fn(self, x, y, dark):
        self.m[y][x], self.f[y][x] = dark, True

    def patterns(self):
        s = self.size
        for i in range(s):
            self.fn(6, i, i % 2 == 0)
            self.fn(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (s - 4, 3), (3, s - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < s and 0 <= y < s:
                        self.fn(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = _alignment(self.ver, s)
        last = len(pos) - 1
        for i, ax in enumerate(pos):
            for j, ay in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.fn(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        self.format_bits(0)
        if self.ver >= 7:
            rem = self.ver
            for _ in range(12):
                rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            bits = self.ver << 12 | rem
            for i in range(18):
                bit = (bits >> i) & 1 == 1
                a, b = s - 11 + i % 3, i // 3
                self.fn(a, b, bit)
                self.fn(b, a, bit)

    def format_bits(self, mask):
        data = _FORMAT_M << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        s = self.size

        def bit(i):
            return (bits >> i) & 1 == 1
        for i in range(6):
            self.fn(8, i, bit(i))
        self.fn(8, 7, bit(6))
        self.fn(8, 8, bit(7))
        self.fn(7, 8, bit(8))
        for i in range(9, 15):
            self.fn(14 - i, 8, bit(i))
        for i in range(8):
            self.fn(s - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.fn(8, s - 15 + i, bit(i))
        self.fn(8, s - 8, True)

    def place(self, words):
        s, i, total = self.size, 0, len(words) * 8
        right = s - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(s):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = s - 1 - vert if upward else vert
                    if not self.f[y][x] and i < total:
                        self.m[y][x] = (words[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1
            right -= 2

    def masked(self, mask):
        test = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
                lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
                lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
                lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)[mask]
        g = _Grid(self.ver)
        g.m = [[self.m[y][x] ^ (not self.f[y][x] and test(x, y)) for x in range(self.size)] for y in range(self.size)]
        g.f = self.f
        g.format_bits(mask)
        return g

    def penalty(self):
        """Runs, 2x2 blocks and the dark share (the standard's rules 1, 2 and 4): picks a readable mask."""
        s, m, p = self.size, self.m, 0
        for lines in (m, [list(c) for c in zip(*m)]):
            for row in lines:
                run = 1
                for a, b in zip(row, row[1:]):
                    if a == b:
                        run += 1
                    else:
                        p += run - 2 if run >= 5 else 0
                        run = 1
                p += run - 2 if run >= 5 else 0
        for y in range(s - 1):
            for x in range(s - 1):
                if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    p += 3
        dark = sum(map(sum, m))
        p += abs(dark * 20 - s * s * 10) // (s * s) * 10
        return p


def encode(text):
    data = text.encode("utf-8")
    for ver in range(1, MAX_VERSION + 1):
        if (4 + (8 if ver <= 9 else 16) + 8 * len(data)) <= _data_codewords(ver) * 8:
            break
    else:
        raise ValueError(f"too long for a QR code here ({len(data)} bytes)")
    g = _Grid(ver)
    g.patterns()
    g.place(_codewords(data, ver))
    best = min((g.masked(k) for k in range(8)), key=lambda c: c.penalty())
    return best.m


def terminal(text, quiet=2):
    m = encode(text)
    n = len(m) + 2 * quiet

    def dark(x, y):
        x, y = x - quiet, y - quiet
        return 0 <= x < len(m) and 0 <= y < len(m) and m[y][x]
    lines = []
    for y in range(0, n, 2):
        row = "".join({(True, True): "█", (True, False): "▀", (False, True): "▄",
                       (False, False): " "}[(dark(x, y), dark(x, y + 1))] for x in range(n))
        lines.append(f"\x1b[30;47m{row}\x1b[0m")
    return "\n".join(lines)
