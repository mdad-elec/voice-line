"""The page key: new keys are URL-safe; a key is accepted raw or URL-encoded, and a wrong key never."""
import pathlib
import stat
import sys
import tempfile
import unittest
from urllib.parse import quote

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from voice_line import key  # noqa: E402

OLD_STYLE = "ab+cd/ef=="                  # (the shape of a key made with plain base64)


class Key(unittest.TestCase):
    def test_a_new_key_needs_no_encoding_in_an_address(self):
        for _ in range(50):
            k = key.new()
            self.assertEqual(quote(k, safe=""), k)
            self.assertGreaterEqual(len(k), 43)

    def test_the_key_is_accepted_raw_or_url_encoded(self):
        for given in (OLD_STYLE, quote(OLD_STYLE, safe=""), OLD_STYLE.replace("+", " ")):
            self.assertTrue(key.matches(given, OLD_STYLE), given)

    def test_a_wrong_or_empty_key_is_refused(self):
        for given in ("", "ab-cd/ef==", "ab+cd/ef=", quote("ab+cd/ef=", safe="")):
            self.assertFalse(key.matches(given, OLD_STYLE), given)
        self.assertFalse(key.matches("x", ""))

    def test_make_writes_a_private_file_and_keeps_an_existing_one(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "conf" / "key"
            self.assertEqual(key.make(p), 0)
            first = p.read_text()
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            self.assertEqual(key.make(p), 1)
            self.assertEqual(p.read_text(), first)
            self.assertEqual(key.make(p, force=True), 0)
            self.assertNotEqual(p.read_text(), first)


class BothServersAcceptIt(unittest.IsolatedAsyncioTestCase):
    async def test_the_leg_accepts_the_url_encoded_key(self):
        from unittest.mock import patch
        from aiohttp.test_utils import TestClient, TestServer
        from voice_line import rtc
        app = rtc.make_app((lambda: True, pathlib.Path("unused"), 18798, 18790))
        with patch.object(rtc, "read_token", return_value=OLD_STYLE):
            async with TestClient(TestServer(app)) as c:
                self.assertNotEqual((await c.get("/stats?k=" + quote(OLD_STYLE, safe=""))).status, 403)
                self.assertNotEqual((await c.get("/stats?k=" + OLD_STYLE)).status, 403)     # (+ arrives as a space)
                self.assertEqual((await c.get("/stats?k=wrong")).status, 403)


if __name__ == "__main__":
    unittest.main()
