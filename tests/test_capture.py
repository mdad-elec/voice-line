"""The one consented echo recording (2026-11-28): one take only, kept 0600 under the lab's runtime, key required,
nothing else written. Run: python3 -m unittest discover -s tests -p 'test_capture.py'"""
import importlib
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))


class OneTake(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        runtime = pathlib.Path(__file__).resolve().parent.parent / "runtime"
        runtime.mkdir(exist_ok=True)                # (a fresh checkout has no runtime/ folder: it is never tracked)
        self.tmp = tempfile.TemporaryDirectory(dir=runtime)
        d = pathlib.Path(self.tmp.name)
        (d / "token").write_text("testkey")
        from voice_line import config
        self.saved = config.settings()
        config.use(config.build({"capture": {"dir": str(d / "capture")}, "line": {"key_file": str(d / "token")}}, env={}))
        from voice_line import capture
        self.M = importlib.reload(capture)
        self.dir = d / "capture"

    def tearDown(self):
        from voice_line import config
        config.use(self.saved)
        self.tmp.cleanup()

    def test_one_take_then_refused_and_kept_private(self):
        ok = self.M.save_take(b"\x01\x00" * 16000, {"settings": {"echoCancellation": True}, "secret": "dropped"})
        self.assertEqual(ok[0], 200)
        self.assertEqual(self.M.save_take(b"\x01\x00" * 16000, {})[0], 409)
        if os.name != "nt":  # (Windows has ACLs, not POSIX mode bits)
            for f in ("take.wav", "take.json", "taken"):
                self.assertEqual(stat.S_IMODE(os.stat(self.dir / f).st_mode), 0o600, f)
        self.assertNotIn("secret", json.loads((self.dir / "take.json").read_text()))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["take.json", "take.wav", "taken"])

    def test_too_long_or_empty_is_not_a_take(self):
        self.assertEqual(self.M.save_take(b"", {})[0], 400)
        self.assertEqual(self.M.save_take(b"\0" * (self.M.MAX_BYTES + 2), {})[0], 400)
        self.assertFalse(self.M.taken())

    async def test_the_page_needs_the_key_and_refuses_a_second_upload(self):
        from aiohttp.test_utils import TestClient, TestServer
        async with TestClient(TestServer(self.M.make_app())) as c:
            self.assertEqual((await c.get("/state")).status, 403)
            r = await c.post("/upload?k=testkey", data=b"\x01\x00" * 1600, headers={"x-take-meta": "{}"})
            self.assertEqual(r.status, 200)
            r = await c.post("/upload?k=testkey", data=b"\x01\x00" * 1600, headers={"x-take-meta": "{}"})
            self.assertEqual(r.status, 409)
            self.assertEqual((await (await c.get("/state?k=testkey")).json())["taken"], True)


if __name__ == "__main__":
    unittest.main()
