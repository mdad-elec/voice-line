"""What the page is told beside the conversation: the line's readiness (the loading before the orb and the text) and the
working session's tool calls as lines under the orb (icon kind + command, secrets masked), for Claude Code and Codex.
Run: python3 -m unittest tests.test_page_state"""
import asyncio
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import page_state as P  # noqa: E402
from voice_line import record  # noqa: E402
from voice_line.providers import codex  # noqa: E402


def states(r):
    return {s["id"]: s["state"] for s in r["steps"]}


class Readiness(unittest.TestCase):
    def test_before_a_call_the_models_decide(self):
        r = P.readiness(models="loading", there=None)
        self.assertFalse(r["ready"])
        self.assertEqual(states(r), {"models": "working", "session": "working"})
        r = P.readiness(models="ready", there=True)
        self.assertTrue(r["ready"])
        self.assertEqual(states(r), {"models": "done", "session": "done"})

    def test_an_away_session_is_shown_not_waited_for(self):
        r = P.readiness(models="ready", there=False, there_why="no live process for the session")
        self.assertTrue(r["ready"])
        s = next(x for x in r["steps"] if x["id"] == "session")
        self.assertEqual((s["state"], s["note"]), ("away", "no live process for the session"))

    def test_a_call_is_ready_only_when_the_copy_can_speak(self):
        base = dict(models="ready", there=True, call="c1")
        r = P.readiness(**base, media_wait=True)
        self.assertFalse(r["ready"])
        self.assertEqual(states(r), {"models": "done", "session": "done", "audio": "working", "copy": "waiting", "pickup": "waiting"})
        r = P.readiness(**base, copy=None)
        self.assertEqual((r["ready"], states(r)["copy"]), (False, "working"))
        r = P.readiness(**base, copy="up", pickup="reading")
        self.assertEqual((r["ready"], states(r)["pickup"]), (False, "working"))
        r = P.readiness(**base, copy="up", pickup="done")
        self.assertTrue(r["ready"])
        self.assertEqual(r["call"], "c1")

    def test_a_failed_step_says_which(self):
        r = P.readiness(models="ready", there=True, call="c1", copy="failed: FileNotFoundError")
        self.assertFalse(r["ready"])
        cp = next(x for x in r["steps"] if x["id"] == "copy")
        self.assertEqual((cp["state"], cp["note"]), ("failed", "FileNotFoundError"))
        r = P.readiness(models="ready", there=True, call="c1", copy="up", pickup="failed: the copy stopped (exited)")
        pk = next(x for x in r["steps"] if x["id"] == "pickup")
        self.assertEqual((r["ready"], pk["state"], pk["note"]), (False, "failed", "the copy stopped (exited)"))

    def test_a_call_ready_once_stays_ready(self):
        r = P.readiness(models="ready", there=False, call="c1", copy="failed: gone", pickup="done", latched=True)
        self.assertTrue(r["ready"])

    def test_the_models_still_loading_hold_a_call(self):
        r = P.readiness(models="loading", there=True, call="c1", copy="up", pickup="done")
        self.assertFalse(r["ready"])


class ToolLines(unittest.TestCase):
    def test_claude_code_tools(self):
        cases = [
            (("Bash", {"command": "pytest -q tests", "description": "Run the tests to check the change"}), ("shell", "pytest -q tests")),
            (("Read", {"file_path": "/srv/app/main.py", "offset": 10}), ("read", "/srv/app/main.py")),
            (("Edit", {"file_path": "/srv/app/main.py", "old_string": "a", "new_string": "b"}), ("edit", "/srv/app/main.py")),
            (("Write", {"file_path": "/srv/app/new.py", "content": "print(1)"}), ("edit", "/srv/app/new.py")),
            (("Grep", {"pattern": "def main", "path": "/srv/app"}), ("search", "def main /srv/app")),
            (("Glob", {"pattern": "**/*.py"}), ("search", "**/*.py")),
            (("WebFetch", {"url": "https://example.org/a", "prompt": "Summarise the page"}), ("web", "https://example.org/a")),
            (("WebSearch", {"query": "release notes"}), ("web", "release notes")),
            (("Task", {"description": "Review the module", "prompt": "a long brief", "subagent_type": "general-purpose"}), ("agent", "Review the module")),
            (("mcp__files__list", {"folder": "/srv"}), ("other", "files.list /srv")),
        ]
        for (name, inp), want in cases:
            with self.subTest(name):
                self.assertEqual(P.tool_line(name, inp), want)

    def test_codex_tools(self):
        cases = [
            (("shell", {"command": ["bash", "-lc", "ls -la src"], "workdir": "/srv"}), ("shell", "ls -la src")),
            (("exec_command", {"cmd": "git status --short"}), ("shell", "git status --short")),
            (("apply_patch", {"input": "*** Begin Patch\n*** Update File: src/a.py\n@@\n-x\n+y\n*** Add File: src/b.py\n+z\n*** End Patch"}),
             ("edit", "src/a.py src/b.py")),
            (("view_image", {"path": "/srv/shot.png"}), ("read", "/srv/shot.png")),
        ]
        for (name, inp), want in cases:
            with self.subTest(name):
                self.assertEqual(P.tool_line(name, inp), want)

    def test_codex_code_mode(self):
        """Codex CLI's code mode: one "exec" call whose input is a short script calling tools.<name>({...}); each tool it
        calls is a line, a script that calls none is not shown."""
        code = ('const r = await tools.exec_command({cmd:"git diff --stat", yield_time_ms:1000});\n'
                'const w = await tools.web__run({search_query:[{q:"release notes"}]});\n'
                "await tools.apply_patch('*** Begin Patch\\n*** Update File: src/a.py\\n*** End Patch');")
        row = {"type": "response_item", "timestamp": "t", "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "c9",
                                                                      "input": code}}
        step = codex.facts(row)[0]
        self.assertEqual(P.tool_lines(step[1], step[2]),
                         [("shell", "git diff --stat"), ("web", "release notes"), ("edit", "src/a.py")])
        self.assertEqual(P.tool_lines("exec", {"input": "const x = all_tools.filter(t => /drive/.test(t.name)); text(x)"}), [])
        self.assertEqual(P.tool_lines("wait", {"cell_id": "1", "yield_time_ms": 10}), [])

    def test_planning_and_input_tools_are_not_lines(self):
        for name in ("TodoWrite", "update_plan", "write_stdin", "BashOutput", "KillShell", ""):
            self.assertIsNone(P.tool_line(name, {"todos": [], "chars": "y\n"}))

    def test_one_line_cut_to_length(self):
        kind, text = P.tool_line("Bash", {"command": "echo one\n  echo two\n" + "x" * 400})
        self.assertNotIn("\n", text)
        self.assertTrue(text.startswith("echo one echo two"))
        self.assertEqual(len(text), P.TOOL_CHARS)
        self.assertTrue(text.endswith("…"))

    def test_the_home_folder_is_shortened(self):
        import os
        home = os.path.expanduser("~")
        self.assertEqual(P.tool_line("Read", {"file_path": home + "/notes.md"}), ("read", "~/notes.md"))

    def test_from_the_records_of_both_providers(self):
        """The lines come from the follower's step facts, which both providers' records give."""
        claude_row = {"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make test"}}]}}
        codex_row = {"type": "response_item", "timestamp": "2026-01-01T00:00:00Z", "payload": {
            "type": "function_call", "name": "shell", "call_id": "c1", "arguments": json.dumps({"command": ["bash", "-lc", "make test"]})}}
        for facts, row in ((record.facts, claude_row), (codex.facts, codex_row)):
            step = facts(row)[0]
            self.assertEqual(step[0], "step")
            self.assertEqual(P.tool_line(step[1], step[2]), ("shell", "make test"))


# made-up values in the shapes of real secrets (none is a real key)
FAKE = {
    "openai": "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4",
    "github": "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "aws": "AKIA" + "ABCDEFGHIJKLMNOP",
    "jwt": "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0NTY3ODkwIn0" + ".c2lnbmF0dXJlLXZhbHVlLWhlcmU",
    "random": "Zq8" + "Lm2Xv9Rt4Kp7Ws1Yn6Bc3Hd5Jf0Gu",
    "hex": "9f86d081884c7d659a2feaa0c55ad015" + "a3bf4f1b2b0b822cd15d6c15b0f00a08",
}


class Masking(unittest.TestCase):
    def assertMasked(self, text, secret):
        out = P.tool_line("Bash", {"command": text})[1]
        self.assertNotIn(secret, out)
        self.assertIn(P.MASK, out)
        return out

    def test_prefixed_keys(self):
        for name in ("openai", "github", "aws", "jwt"):
            with self.subTest(name):
                self.assertMasked(f"curl -s https://api.example.org/v1 -d x={FAKE[name]}", FAKE[name])

    def test_named_values(self):
        out = self.assertMasked("export API_TOKEN=plainvalue123 && run", "plainvalue123")
        self.assertIn("export API_TOKEN=", out)
        self.assertMasked("mysql --password hunter2hunter2 db", "hunter2hunter2")
        self.assertMasked('curl -H "Authorization: Bearer abcdefgh12345678" https://example.org', "abcdefgh12345678")
        self.assertMasked("git clone https://someone:s3cretpass@example.org/repo.git", "s3cretpass")
        self.assertMasked('{"client_secret": "opensesame42"}', "opensesame42")

    def test_long_random_or_hex_runs(self):
        self.assertMasked(f"deploy --with {FAKE['random']}", FAKE["random"])
        self.assertMasked(f"check {FAKE['hex']}", FAKE["hex"])

    def test_ordinary_commands_are_untouched(self):
        for cmd in ("git log --oneline -5", "pytest -q tests/test_page_state.py", "ls ~/projects/voice_line_version_two_2026",
                    "grep -rn 'def readiness' voice_line", "npm run build -- --mode production"):
            with self.subTest(cmd):
                self.assertEqual(P.tool_line("Bash", {"command": cmd})[1], cmd)

    def test_masked_in_paths_and_searches_too(self):
        out = P.tool_line("Grep", {"pattern": FAKE["openai"], "path": "/srv"})[1]
        self.assertNotIn(FAKE["openai"], out)


class Line(unittest.TestCase):
    """The line keeps the tool lines and knows when the working session is in a turn, from its record, in a call or not."""

    def make(self):
        from voice_line import door, line as L
        from voice_line.providers import claude
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = door.FileDoor(pathlib.Path(tmp.name) / "door")
        talker = claude.TalkerConfig(command=lambda call: ["true"], calls_dir=pathlib.Path(tmp.name) / "calls")
        return L.Line(L.Transcript(pathlib.Path(tmp.name) / "thread.jsonl"), d, record.Follower(d.record), talker=talker)

    def test_tool_calls_run_from_their_start_to_their_result(self):
        ln = self.make()
        self.assertFalse(ln.tools_running(now=100.0) or ln.thinking(now=100.0))          # nothing is happening: silence
        ln._watch([("step", "Bash", {"command": "make"}, "t", "id1", 3)], now=100.0)
        self.assertTrue(ln.tools_running(now=101.0))
        self.assertFalse(ln.thinking(now=101.0))                # (a tool call running is not thinking)
        self.assertEqual([(t["kind"], t["text"]) for t in ln.tools], [("shell", "make")])
        ln._watch([("step", "Read", {"file_path": "/a"}, "t", "id2", 4)], now=101.0)     # overlapping: two running
        ln._watch([("result", "Bash", "ok", "t", 5)], now=102.0)
        self.assertTrue(ln.tools_running(now=102.0))
        ln._watch([("result", "Read", "ok", "t", 6)], now=103.0)
        self.assertFalse(ln.tools_running(now=103.0))
        self.assertTrue(ln.thinking(now=103.0))                 # (its turn goes on with no tool call: thinking)
        ln._watch([("turn_end", "t")], now=104.0)
        self.assertFalse(ln.tools_running(now=104.0) or ln.thinking(now=104.0))

    def test_a_turn_end_ends_every_tool_call(self):
        ln = self.make()
        ln._watch([("step", "Bash", {"command": "make"}, "t", "id1", 3), ("turn_end", "t")], now=1.0)
        self.assertFalse(ln.tools_running(now=1.5))

    def test_a_session_silent_too_long_is_not_working(self):
        from voice_line import line as L
        ln = self.make()
        ln._watch([("step", "Bash", {"command": "make"}, "t", "id1", 3)], now=0.0)
        self.assertTrue(ln.tools_running(now=L.BUSY_STALE_S - 1))
        self.assertFalse(ln.tools_running(now=L.BUSY_STALE_S + 1))
        self.assertFalse(ln.thinking(now=L.BUSY_STALE_S + 1))

    def test_only_the_last_few_lines_are_kept(self):
        ln = self.make()
        ln._watch([("step", "Read", {"file_path": f"/f{i}"}, "t", f"i{i}", i) for i in range(20)], now=1.0)
        self.assertEqual(len(ln.tools), P.TOOL_KEEP)
        self.assertEqual(ln.tools[-1]["text"], "/f19")



class CallSteps(unittest.TestCase):
    """The copy's start and its first read, as the line sees them on a call with the stand-in copy."""

    def call(self, command, env=None):
        import os
        from unittest.mock import patch
        from voice_line import core as C, door, line as L
        from voice_line.providers import claude
        from test_talker import FAKE, Mouth, wait
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = door.FileDoor(pathlib.Path(tmp.name) / "door")
        ln = L.Line(L.Transcript(pathlib.Path(tmp.name) / "thread.jsonl"), d, record.Follower(d.record),
                    talker=claude.TalkerConfig(command=lambda call: command or FAKE, calls_dir=pathlib.Path(tmp.name) / "calls"))
        mouth = Mouth()
        mouth.line, ln.mouth = ln, mouth
        ln.boot()
        with patch.dict(os.environ, env or {}):
            ln.feed(C.CallStart("c1"))
        self.addCleanup(lambda: ln.feed(C.CallEnd("test over")))
        return ln, wait

    def test_the_pickup_read_then_ready(self):
        ln, wait = self.call(None, {"FAKE_FORK_PICKUP_WAIT": "0.6"})
        self.assertEqual((ln.copy_state, ln.pickup), ("up", "reading"))
        self.assertTrue(ln.thinking())                  # (the copy is reading the session: thinking)
        self.assertTrue(wait(lambda: (ln.pump(), ln.pickup)[1] == "done", 10), ln.pickup)

    def test_a_copy_that_cannot_start_is_a_failed_step(self):
        ln, _ = self.call(["/nonexistent/copy-command"])
        self.assertTrue(ln.copy_state.startswith("failed: "), ln.copy_state)
        r = P.readiness(models="ready", there=True, call="c1", copy=ln.copy_state, pickup=ln.pickup)
        self.assertFalse(r["ready"])



class OnThePage(unittest.IsolatedAsyncioTestCase):
    """A protocol-only line with the test door and the stand-in copy: the page is told the readiness (with hello, and as it
    changes during a call) and the working session's tool lines; /api/state carries the same readiness."""

    async def test_readiness_and_tool_lines_reach_the_page(self):
        import os
        import socket
        import subprocess
        import time
        import urllib.request
        from urllib.parse import quote
        import websockets
        ROOT = pathlib.Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "key").write_text("a-test-key\n")
            (d / "door").mkdir()
            with socket.socket() as so:
                so.bind(("127.0.0.1", 0))
                port = so.getsockname()[1]
            env = {k: v for k, v in os.environ.items() if not k.startswith(("VOICE_LINE_", "FAKE_FORK_"))}
            env.update({"PYTHONPATH": str(ROOT), "VOICE_LINE_CONFIG": str(d / "none.toml"), "FAKE_FORK_PICKUP_WAIT": "1.0",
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
                got = []

                async def until(pred, secs=10):
                    deadline = time.monotonic() + secs
                    while time.monotonic() < deadline:
                        hit = next((m for m in got if pred(m)), None)
                        if hit:
                            return hit
                        try:
                            m = json.loads(await asyncio.wait_for(ws.recv(), max(0.05, deadline - time.monotonic())))
                        except asyncio.TimeoutError:
                            break
                        if isinstance(m, dict):
                            got.append(m)
                    return next((m for m in got if pred(m)), None)

                hello = await until(lambda m: m.get("type") == "hello")
                self.assertIn("readiness", hello)
                self.assertEqual([s["id"] for s in hello["readiness"]["steps"]], ["models", "session"])
                self.assertIsNotNone(await until(lambda m: m.get("type") == "ready" and m["ready"] or
                                                 m.get("type") == "hello" and m["readiness"]["ready"]))
                await ws.send(json.dumps({"type": "call_start", "ua": "test"}))
                on = await until(lambda m: m.get("type") == "call" and m.get("state") == "on")
                self.assertIsNotNone(on, got)
                call = on["call"]
                reading = await until(lambda m: m.get("type") == "ready" and m.get("call") == call and not m["ready"])
                self.assertIsNotNone(reading, got)
                self.assertEqual({s["id"]: s["state"] for s in reading["steps"]}["pickup"], "working")
                ready = await until(lambda m: m.get("type") == "ready" and m.get("call") == call and m["ready"], 15)
                self.assertIsNotNone(ready, got)
                state = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state?k=a-test-key").read())
                self.assertTrue(state["ready"])
                self.assertEqual([s["id"] for s in state["steps"]], ["models", "session", "audio", "copy", "pickup"])
                # the working session runs a command with a secret-looking value in it
                row = {"type": "assistant", "timestamp": "2026-01-01T00:00:00Z", "isSidechain": False, "message": {"content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "export API_TOKEN=notarealvalue1 && make"}}]}}
                with (d / "door" / "session.jsonl").open("a") as f:
                    f.write(json.dumps(row) + "\n")
                tools = await until(lambda m: m.get("type") == "tools" and m["rows"])
                self.assertIsNotNone(tools, got)
                self.assertEqual((tools["rows"][-1]["kind"], tools["rows"][-1]["text"]), ("shell", "export API_TOKEN=••• && make"))
                await ws.send(json.dumps({"type": "call_end"}))
                await ws.close()
            finally:
                p.terminate()
                p.wait(10)


if __name__ == "__main__":
    unittest.main()
