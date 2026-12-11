"""The top of the call page shows the connected working session's own name, as its CLI records it, read only: Claude
Code's session title, Codex's thread name; else line.title, else the CLI's name. The product label beside it is
line.label. Made-up names and ids only."""
import asyncio
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from urllib.parse import quote

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from voice_line import config, door  # noqa: E402
from voice_line.providers import codex  # noqa: E402

SID = "00000000-0000-4000-8000-00000000000a"


def rows(path, *items):
    with open(path, "a") as f:
        for r in items:
            f.write(json.dumps(r) + "\n")


class ClaudeCode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        (d / "projects" / "a-project").mkdir(parents=True)
        self.rec = d / "projects" / "a-project" / f"{SID}.jsonl"
        self.door = door.ClaudeCodeDoor(SID, sessions=d / "sessions", projects=d / "projects")

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_name_given_wins_over_the_generated_title_and_the_summary(self):
        rows(self.rec, {"type": "summary", "summary": "An older summary"},
             {"type": "user", "message": {"role": "user", "content": "a custom-title in the caller's words is not a title"}},
             {"type": "ai-title", "aiTitle": "Generated title", "sessionId": SID})
        self.assertEqual(self.door.session_name(), "Generated title")
        rows(self.rec, {"type": "custom-title", "customTitle": "Release checks", "sessionId": SID},
             {"type": "ai-title", "aiTitle": "A later generated title", "sessionId": SID})
        self.assertEqual(self.door.session_name(), "Release checks")
        rows(self.rec, {"type": "custom-title", "customTitle": "Release checks, part two", "sessionId": SID})
        self.assertEqual(self.door.session_name(), "Release checks, part two")

    def test_a_session_with_no_title_has_no_name(self):
        rows(self.rec, {"type": "user", "message": {"role": "user", "content": "hello"}})
        self.assertIsNone(self.door.session_name())
        self.assertIsNone(door.ClaudeCodeDoor("no-such-session", projects=self.rec.parent.parent).session_name())

    def test_reading_the_name_never_writes_the_record(self):
        rows(self.rec, {"type": "ai-title", "aiTitle": "Generated title", "sessionId": SID})
        before, mtime = self.rec.read_bytes(), self.rec.stat().st_mtime_ns
        self.door.session_name()
        self.door.session_name()
        self.assertEqual((self.rec.read_bytes(), self.rec.stat().st_mtime_ns), (before, mtime))
        self.assertEqual(sorted(p.name for p in self.rec.parent.iterdir()), [self.rec.name])

    def test_a_half_written_last_line_waits(self):
        with open(self.rec, "a") as f:
            f.write('{"type": "custom-title", "customTitle": "Half')
        self.assertIsNone(self.door.session_name())
        with open(self.rec, "a") as f:
            f.write(' written", "sessionId": "x"}\n')
        self.assertEqual(self.door.session_name(), "Half written")


class LargeRecord(unittest.TestCase):
    """A long session record: the name is read streaming (memory far under the file's size), and a later read scans only
    what was appended."""

    def test_a_large_record_is_read_in_bounded_memory_and_appends_only(self):
        import tracemalloc
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "projects" / "p").mkdir(parents=True)
            rec = d / "projects" / "p" / f"{SID}.jsonl"
            filler = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "x" * 2000}}) + "\n"
            huge = json.dumps({"type": "user", "message": {"role": "user", "content": "y" * 300_000}}) + "\n"
            with open(rec, "w") as f:
                f.write(json.dumps({"type": "ai-title", "aiTitle": "Early title", "sessionId": SID}) + "\n")
                for i in range(20_000):                     # (about 40 MB)
                    f.write(huge if i == 500 else filler)
            size = rec.stat().st_size
            dr = door.ClaudeCodeDoor(SID, sessions=d / "sessions", projects=d / "projects")
            tracemalloc.start()
            try:
                self.assertEqual(dr.session_name(), "Early title")
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertLess(peak, 2_000_000, f"peak {peak} bytes for a {size} byte record")
            self.assertEqual(dr._names["offset"], size)
            rows(rec, {"type": "custom-title", "customTitle": "Appended name", "sessionId": SID})
            read = []
            real = door.scan_appended

            def counting(path, seen, on_line):
                before = seen.get("offset", 0)
                real(path, seen, on_line)
                read.append(seen["offset"] - before)
            with unittest.mock.patch.object(door, "scan_appended", counting):
                self.assertEqual(dr.session_name(), "Appended name")
            self.assertEqual(read, [rec.stat().st_size - size])


class Codex(unittest.TestCase):
    def test_the_threads_last_name_in_the_index(self):
        with tempfile.TemporaryDirectory() as d:
            index = pathlib.Path(d) / "session_index.jsonl"
            rows(index, {"id": SID, "thread_name": "First name", "updated_at": "t1"},
                 {"id": "another-thread", "thread_name": "Not this one", "updated_at": "t2"},
                 {"id": SID, "thread_name": "Renamed", "updated_at": "t3"})
            named = codex.CodexDoor(SID, index=index)
            self.assertEqual(named.session_name(), "Renamed")
            rows(index, {"id": SID, "thread_name": "Renamed again", "updated_at": "t4"})
            self.assertEqual(named.session_name(), "Renamed again")
            self.assertEqual(named._index_seen["offset"], index.stat().st_size)
            before = index.read_bytes()
            self.assertIsNone(codex.CodexDoor("unnamed-thread", index=index).session_name())
            self.assertIsNone(codex.CodexDoor(SID, index=pathlib.Path(d) / "missing.jsonl").session_name())
            self.assertEqual(index.read_bytes(), before)


class Fallbacks(unittest.TestCase):
    def test_the_session_name_then_the_title_then_the_clis_name(self):
        from voice_line import server
        cfg = config.build({"session": {"provider": "codex"}}, env={})
        self.assertEqual(server.page_title("  A   named\nsession ", cfg), "A named session")
        self.assertEqual(server.page_title(None, cfg), "Codex")
        self.assertEqual(server.page_title(None, config.build({"session": {"provider": "claude"}}, env={})), "Claude Code")
        titled = config.build({"session": {"provider": "claude"}, "line": {"title": "My desk"}}, env={})
        self.assertEqual(server.page_title("", titled), "My desk")
        self.assertEqual(config.build({}, env={}).line.label, "Voice line W")


class ThePage(unittest.TestCase):
    def test_the_top_line_is_the_label_and_the_name_from_the_line(self):
        html = (ROOT / "voice_line" / "web" / "page.html").read_text()
        top = html.split('<header class="ct-topbar">', 1)[1].split("</header>", 1)[0]
        self.assertIn('id="label"', top)
        self.assertIn('id="title"', top)
        for fixed in ("Orchestrator", "Direct line", "Voice line N"):
            self.assertNotIn(fixed, top)
        self.assertNotIn("Direct line", html.split("<title>", 1)[1].split("</title>", 1)[0])
        self.assertIn("if (j.type === 'title') { showName(null, j.title); return; }", html)
        self.assertIn("showName(j.chat.label, j.chat.title)", html)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class OnThePage(unittest.IsolatedAsyncioTestCase):
    """A protocol-only line with the test door: the page gets the name with hello, and again at call start."""

    async def test_hello_and_call_start_carry_the_sessions_name(self):
        import websockets
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "key").write_text("a-test-key\n")
            (d / "door").mkdir()
            (d / "door" / "name").write_text("Named session\n")
            port = free_port()
            env = {k: v for k, v in os.environ.items() if not k.startswith("VOICE_LINE_")}
            env.update({"PYTHONPATH": str(ROOT), "VOICE_LINE_CONFIG": str(d / "none.toml"),
                        "VOICE_LINE_LINE_PORT": str(port), "VOICE_LINE_LINE_KEY_FILE": str(d / "key"),
                        "VOICE_LINE_LINE_STATE_DIR": str(d / "state"), "VOICE_LINE_LINE_NO_AUDIO": "1",
                        "VOICE_LINE_TEST_DOOR_DIR": str(d / "door"),
                        "VOICE_LINE_TEST_TALKER_COMMAND": f"{sys.executable} {ROOT / 'tests' / 'fake_fork.py'}"})
            (d / "none.toml").write_text("")
            p = subprocess.Popen([sys.executable, "-m", "voice_line", "serve"], env=env, cwd=d,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                url = f"ws://127.0.0.1:{port}/ws?k={quote('a-test-key')}"
                ws = None
                for _ in range(100):
                    try:
                        ws = await websockets.connect(url)
                        break
                    except OSError:
                        await asyncio.sleep(0.1)
                self.assertIsNotNone(ws, "the line did not start")
                hello = json.loads(await asyncio.wait_for(ws.recv(), 10))
                self.assertEqual(hello["type"], "hello")
                self.assertEqual((hello["chat"]["label"], hello["chat"]["title"]), ("Voice line W", "Named session"))
                # (the first view says whether work goes on and what it is, as every later one does: a page opened
                # mid-work showed nothing under the orb until the work changed)
                self.assertEqual((hello["view"]["thinking"], hello["view"]["activity"]), (False, None))
                (d / "door" / "name").write_text("Renamed session\n")
                for _ in range(50):                                  # (the protocol line is ready at once; wait if not)
                    await ws.send(json.dumps({"type": "call_start", "ua": "test"}))
                    got = []
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and not any(m.get("type") == "title" for m in got):
                        m = json.loads(await asyncio.wait_for(ws.recv(), 5))
                        if isinstance(m, dict):
                            got.append(m)
                        if any(x.get("type") == "call" and x.get("state") == "refused" for x in got):
                            break
                    if any(m.get("type") == "title" for m in got):
                        break
                    await asyncio.sleep(0.2)
                self.assertIn({"type": "title", "title": "Renamed session"}, got)
                await ws.send(json.dumps({"type": "call_end"}))
                await ws.close()
            finally:
                p.terminate()
                p.wait(10)


if __name__ == "__main__":
    unittest.main()
