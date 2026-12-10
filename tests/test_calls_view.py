"""The /calls page: what the line heard, said and did, call by call, from the call records; key-protected."""
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from voice_line import calls_view as V  # noqa: E402

RECORD = """22:44:45.964Z  call: started (call c1)
22:44:46.748Z  pick-up: begun
22:44:50.685Z  I said: Hi mdad.
22:45:04.726Z  I heard: Why is nothing running?
22:45:04.727Z  I also heard: Why is nothing running.
22:45:32.248Z  my tool: mcp__sessions__send_message {"session": "c5", "text": "merge them"}
22:45:33.000Z  timing: heard 0.5 s
22:46:50.404Z  update from the computer: 1 entries, 4 of my sentences beside them
22:46:50.405Z  update entry: c5: wrote «merged» key sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789
22:47:00.000Z  I did not say: Want more?
22:47:01.000Z  call: ended (the caller ended it)
"""


class Records(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        (self.d / "call-20261209T224445Z-c1.txt").write_text(RECORD)
        (self.d / "call-20261209T224221Z-c0.txt").write_text("22:42:30.0Z  I did not say: Hi.\n")

    def test_the_calls_newest_first_with_what_sounded(self):
        cs = V.calls(self.d)
        self.assertEqual([c["call"] for c in cs], ["c1", "c0"])
        self.assertEqual((cs[0]["heard"], cs[0]["said"], cs[0]["ended"]), (1, 1, True))
        self.assertEqual(cs[0]["first"], "Why is nothing running?")
        self.assertEqual((cs[1]["heard"], cs[1]["said"]), (0, 0))

    def test_a_calls_rows_by_kind_with_secrets_masked(self):
        rows = V.rows(self.d, "c1")
        kinds = [r["kind"] for r in rows]
        for k in ("said", "heard", "heard-alt", "tool", "timing", "update", "update-entry", "unsaid", "event"):
            self.assertIn(k, kinds)
        tool = next(r for r in rows if r["kind"] == "tool")
        self.assertIn('"session": "c5"', tool["text"])
        entry = next(r for r in rows if r["kind"] == "update-entry")
        self.assertNotIn("abcdefghijklmnop", entry["text"])

    def test_no_such_call_and_no_path_tricks(self):
        self.assertIsNone(V.rows(self.d, "nope"))
        self.assertIsNone(V.rows(self.d, "../x"))
        self.assertIsNone(V.rows(self.d, "*"))
        self.assertEqual(V.calls(self.d / "missing"), [])

    def test_no_orchestra_no_work(self):
        self.assertEqual(V.work(None), {"runs": [], "news": []})


class Route(unittest.TestCase):
    def setUp(self):
        try:
            from starlette.testclient import TestClient
        except ImportError:
            self.skipTest("starlette")
        from voice_line import server
        state = pathlib.Path(tempfile.mkdtemp())
        (state / "calls").mkdir()
        (state / "calls" / "call-20261209T224445Z-c1.txt").write_text(RECORD)
        fake = mock.Mock()
        fake.line.core.call = "c1"
        fake.orch = None
        for p in (mock.patch.object(server, "page_key", lambda: "tok"), mock.patch.object(server, "Server", lambda: fake),
                  mock.patch.object(server, "STATE", state)):
            p.start()
            self.addCleanup(p.stop)
        self.c = TestClient(server.make_app())
        self.line = server.CFG.line.path.rstrip("/")

    def test_the_page_and_its_api_need_the_key(self):
        for path in ("/calls/", "/api/calls", self.line + "/calls/", self.line + "/api/calls"):
            self.assertEqual(self.c.get(path + "?k=wrong", follow_redirects=False).status_code, 403, path)
        page = self.c.get(self.line + "/calls/?k=tok")
        self.assertEqual(page.status_code, 200)
        self.assertIn("What my work is doing now", page.text)
        self.assertNotIn("__LINE_PATH__", page.text)

    def test_the_api_lists_and_reads_a_call(self):
        j = self.c.get("/api/calls?k=tok").json()
        self.assertEqual(j["live"], "c1")
        self.assertEqual(j["calls"][0]["call"], "c1")
        one = self.c.get("/api/calls?k=tok&call=c1").json()
        self.assertTrue(one["live"])
        self.assertIn("Why is nothing running?", [r["text"] for r in one["rows"]])
        self.assertEqual(self.c.get("/api/calls?k=tok&call=zz").status_code, 404)


if __name__ == "__main__":
    unittest.main()
