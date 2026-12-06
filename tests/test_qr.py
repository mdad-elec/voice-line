"""The terminal QR code of the call page's address (voice_line/qr.py): a symbol a real decoder reads back exactly (zbarimg,
where it is installed), and its terminal rendering. Run: python3 -m unittest tests.test_qr"""
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import qr  # noqa: E402


def png(matrix, path, scale=6, quiet=4):
    n = len(matrix)
    side = (n + 2 * quiet) * scale
    rows = []
    for y in range(side):
        my = y // scale - quiet
        row = bytearray([0])
        for x in range(side):
            mx = x // scale - quiet
            dark = 0 <= mx < n and 0 <= my < n and matrix[my][mx]
            row.append(0 if dark else 255)
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")
    pathlib.Path(path).write_bytes(data)


class Symbol(unittest.TestCase):
    def test_the_size_grows_with_the_text(self):
        self.assertEqual(len(qr.encode("hi")), 21)                  # (version 1)
        self.assertGreater(len(qr.encode("x" * 120)), 21)
        with self.assertRaises(ValueError):
            qr.encode("x" * 5000)

    @unittest.skipUnless(shutil.which("zbarimg"), "zbarimg is not installed")
    def test_a_decoder_reads_back_exactly_what_was_encoded(self):
        texts = ["hi", "http://127.0.0.1:8820/?k=abc",
                 "https://machine.example-tailnet.ts.net:8443/rtc/?k=" + "Zx9_-" * 9,
                 "https://line.example.org/rtc/?k=" + "a1B2c3D4e5" * 18]
        with tempfile.TemporaryDirectory() as d:
            for i, t in enumerate(texts):
                p = pathlib.Path(d) / f"{i}.png"
                png(qr.encode(t), p)
                out = subprocess.run(["zbarimg", "--raw", "-q", str(p)], capture_output=True, text=True, timeout=30)
                self.assertEqual(out.stdout.strip(), t, f"version {(len(qr.encode(t)) - 17) // 4}")


class Terminal(unittest.TestCase):
    def test_two_rows_of_modules_per_line_with_a_quiet_zone(self):
        m = qr.encode("hi")
        lines = qr.terminal("hi").splitlines()
        self.assertEqual(len(lines), (len(m) + 4 + 1) // 2)
        self.assertTrue(all("\x1b[" in x for x in lines))          # (black on white whatever the terminal's colours)


if __name__ == "__main__":
    unittest.main()
