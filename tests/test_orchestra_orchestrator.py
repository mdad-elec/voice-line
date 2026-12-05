"""The orchestrator's tools (orchestrator.py) over fake CLI processes and stores written here: start, send (idle, steer,
interrupt-and-resume, queue), a session open in a terminal, stop, settings, one writer per session, the index and its
budget, list and read. Run: python3 -m unittest discover -s tests -p 'test_orchestra_orchestrator.py'"""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import env_log, fake_bin, logged, wait  # noqa: E402
from test_orchestra_stores import CID, XID, claude_rows, codex_rows, write_jsonl  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import index as ix  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows())
        write_jsonl(self.home / f".codex/sessions/2026/12/01/rollout-2026-12-01T10-00-00-{XID}.jsonl", codex_rows())
        self.bins = fake_bin(self.dir / "bin")
        self.log = self.dir / "cli.log"
        env_log(self.log)
        self.updates, self.posts = [], []
        self.orch = self.make()

    def make(self, state=None):
        stores = {"claude": S.ClaudeStore(self.home), "codex": S.CodexStore(self.home),
                  "opencode": S.OpenCodeStore(self.bins["opencode"], lambda argv, timeout=30: []),
                  "agy": S.AgyStore(self.bins["agy"], lambda argv, timeout=30: "")}
        adapters = {c: C.adapter(c, self.bins[c]) for c in C.CLIS}
        return O.Orchestrator(state or self.dir / "state", stores=stores, adapters=adapters,
                              on_update=self.updates.append, inbox_post=lambda sid, t: (self.posts.append((sid, t)) or (True, "")),
                              typer=lambda pid: None, oc_find=lambda pid, sid: None)

    def tearDown(self):
        self.orch.close()
        self.tmp.cleanup()

    def prompts(self):
        return [x["prompt"] for x in logged(self.log) if "prompt" in x]

    def updated(self, pattern, secs=15):
        return wait(lambda: any(re.search(pattern, u) for u in self.updates), secs)


class Tools(Base):
    def test_start_a_session_and_hear_its_answer(self):
        work = self.dir / "work"
        work.mkdir()
        ans = self.orch.call("start_session", {"cli": "codex", "folder": str(work), "prompt": "make a plan"})
        h = re.search(r"started: (x\d+)", ans).group(1)
        self.assertTrue(self.updated(rf"^{h} finished its turn, 1 tool calls\."))
        self.assertIn(f"{h} wrote: echo: make a plan", self.updates)
        self.assertFalse(self.orch.busy())

    def test_the_tool_calls_of_a_session_it_runs_go_to_the_page(self):
        seen = []
        self.orch.on_tool = lambda name, inp: seen.append(name)
        self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "hello"})
        self.assertTrue(wait(lambda: seen))
        self.assertEqual(seen, ["Read"])

    def test_start_refuses_a_missing_folder_and_a_bad_setting(self):
        self.assertIn("no folder", self.orch.call("start_session", {"cli": "claude", "folder": "/nope/x", "prompt": "p"}))
        self.assertIn("takes effort", self.orch.call("start_session", {"cli": "codex", "folder": str(self.dir),
                                                                       "prompt": "p", "effort": "max"}))

    def test_send_to_an_idle_session_resumes_it(self):
        h = self.orch.handle("claude", CID)
        self.assertIn("sent to", self.orch.call("send_message", {"session": h, "text": "carry on"}))
        self.assertTrue(self.updated(rf"^{h} finished"))
        run = [x for x in logged(self.log) if x.get("prompt") == "carry on"][0]
        self.assertEqual(run["argv"][run["argv"].index("--resume") + 1], CID)
        # (it runs on as it last ran, by its own record: a headless resume would otherwise take the CLI's defaults)
        self.assertEqual(run["argv"][run["argv"].index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(run["argv"][run["argv"].index("--permission-mode") + 1], "acceptEdits")

    def test_a_new_sessions_settings_carry_to_its_next_turns(self):
        ans = self.orch.call("start_session", {"cli": "codex", "folder": str(self.dir), "prompt": "first",
                                               "model": "gpt-small", "permission": "workspace-write"})
        h = re.search(r"started: (x\d+)", ans).group(1)
        self.assertTrue(self.updated(rf"^{h} finished"))
        self.orch.call("send_message", {"session": h, "text": "second"})
        self.assertTrue(wait(lambda: "second" in self.prompts()))
        argv = [x for x in logged(self.log) if x.get("prompt") == "second"][0]["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-small")
        self.assertIn('sandbox_mode="workspace-write"', argv)

    def test_now_steers_a_running_claude_turn(self):
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "slow work"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        time.sleep(0.5)
        self.assertIn("steered", self.orch.call("send_message", {"session": h, "text": "use the other file", "when": "now"}))
        self.assertTrue(self.updated(rf"^{h} wrote: slow done steered: use the other file"))
        self.assertTrue(self.updated(rf"^{h} finished"))
        self.assertEqual(self.prompts(), ["slow work"])         # (one turn: nothing was resumed again)

    def test_now_on_a_running_codex_turn_interrupts_and_resumes_with_it(self):
        h = self.orch.handle("codex", XID)
        self.orch.call("send_message", {"session": h, "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        self.assertIn("interrupted", self.orch.call("send_message", {"session": h, "text": "stop, wrong file", "when": "now"}))
        self.assertTrue(self.updated(rf"^{h} stopped"))
        self.assertTrue(self.updated(rf"^{h} wrote: echo: stop, wrong file"))
        self.assertEqual(self.prompts(), ["slow job", "stop, wrong file"])

    def test_after_turn_waits_for_the_end(self):
        h = self.orch.handle("codex", XID)
        self.orch.call("send_message", {"session": h, "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        self.assertIn("queued", self.orch.call("send_message", {"session": h, "text": "then the tests", "when": "after_turn"}))
        self.assertIn("queued for its turn's end: 1", self.orch.call("read_session", {"session": h}))
        self.assertTrue(self.updated(rf"^{h}: sent your 1 waiting message", 20))
        self.assertTrue(self.updated(rf"^{h} wrote: echo: then the tests", 20))
        self.assertEqual(self.prompts(), ["slow job", "then the tests"])

    def test_now_goes_alone_and_after_turn_waits_for_that_turns_end(self):
        h = self.orch.handle("codex", XID)
        self.orch.call("send_message", {"session": h, "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        self.orch.call("send_message", {"session": h, "text": "then the docs", "when": "after_turn"})
        self.orch.call("send_message", {"session": h, "text": "wrong folder", "when": "now"})
        self.assertTrue(self.updated(rf"^{h} wrote: echo: then the docs", 25))
        self.assertEqual(self.prompts(), ["slow job", "wrong folder", "then the docs"])

    def test_stop_interrupts_and_drops_the_queue(self):
        h = self.orch.handle("codex", XID)
        self.orch.call("send_message", {"session": h, "text": "slow job"})
        self.orch.call("send_message", {"session": h, "text": "later", "when": "after_turn"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        self.assertIn("dropped 1 queued", self.orch.call("stop_session", {"session": h}))
        self.assertTrue(self.updated(rf"^{h} stopped"))
        time.sleep(0.5)
        self.assertEqual(self.prompts(), ["slow job"])
        self.assertIn("not running", self.orch.call("stop_session", {"session": h}))

    def test_settings_live_on_claude_and_from_the_next_turn(self):
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "slow work"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        time.sleep(0.5)
        self.assertIn("now", self.orch.call("set_model", {"session": h, "model": "haiku"}))
        self.assertIn("next turn", self.orch.call("set_effort", {"session": h, "effort": "low"}))
        self.assertIn("takes effort", self.orch.call("set_effort", {"session": h, "effort": "huge"}))
        self.orch.call("stop_session", {"session": h})
        self.assertTrue(self.updated(rf"^{h} stopped"))
        self.orch.call("send_message", {"session": h, "text": "next"})
        self.assertTrue(wait(lambda: "next" in self.prompts()))
        argv = [x for x in logged(self.log) if x.get("prompt") == "next"][0]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        self.assertIn({"subtype": "set_model", "model": "haiku"}, [x["control"] for x in logged(self.log) if "control" in x])

    def test_fork_and_list_models(self):
        h = self.orch.handle("codex", XID)
        ans = self.orch.call("fork_session", {"session": h, "prompt": "try another way"})
        self.assertRegex(ans, r"forked from x\d+: x\d+")
        self.assertEqual(self.orch.call("list_models", {"cli": "codex"}), "gpt-small, gpt-big")
        self.assertIn("alias", self.orch.call("list_models", {"cli": "claude"}))
        self.assertIn("no headless fork", self.orch.call("fork_session", {"session": "agy:abc", "prompt": "p"}))

    def test_unknown_session_and_missing_cli(self):
        self.assertIn("no single session", self.orch.call("read_session", {"session": "zz9"}))
        self.orch.adapters["agy"] = C.adapter("agy", str(self.dir / "absent"))
        self.assertIn("not installed", self.orch.call("send_message", {"session": "agy:abc", "text": "hi"}))
        self.assertIn("no tool", self.orch.call("format_disk", {}))

    def test_read_session(self):
        h = self.orch.handle("claude", CID)
        text = self.orch.call("read_session", {"session": h})
        self.assertIn(f"{h} Claude Code · idle", text)
        self.assertIn("model: claude-opus-5-5", text)
        self.assertIn("] user: Fix the login redirect", text)
        self.assertIn("→ Read:", text)                     # (written a minute ago: active, read in full)
        brief = self.orch.call("read_session", {"session": h, "full": False})
        self.assertIn("[1 tool calls: reads and lookups]", brief)
        self.assertIn("it: Looking. Fixed it.", text)


class OneWriter(Base):
    def registry(self, pid, status):
        reg = self.home / ".claude/sessions"
        reg.mkdir(parents=True, exist_ok=True)
        (reg / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": CID, "kind": "interactive",
                                                     "status": status, "procStart": doors._proc_start(pid)}))

    def transcript(self, ended):
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows(ended=ended))
        self.orch.stores["claude"] = S.ClaudeStore(self.home)

    def test_busy_is_a_running_turn_by_the_transcript_not_a_live_process(self):
        # (the bug of 5 Dec: the caller's session's main turn had ended, background shells and subagents ran on, its CLI's own
        # status said busy: the caller's after_turn messages waited for an idle that never came)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "busy")
            self.transcript(ended=True)
            h = self.orch.handle("claude", CID)
            self.assertEqual(self.orch.state_of("claude", CID)[0], "open-terminal")
            ans = self.orch.call("send_message", {"session": h, "text": "go on", "when": "after_turn"})
            self.assertIn("through its inbox", ans)
            self.assertEqual(self.posts, [(CID, "go on")])              # (delivered at once)
            self.assertEqual(self.prompts(), [])                        # (never resumed under it)
        finally:
            p.kill()
            p.wait()

    def test_after_turn_waits_for_the_transcripts_turn_end_then_goes_in(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "idle")                                # (its status word does not decide it either)
            self.transcript(ended=False)
            h = self.orch.handle("claude", CID)
            self.assertEqual(self.orch.state_of("claude", CID)[0], "running-terminal")
            self.assertIn("goes in when that turn ends",
                          self.orch.call("send_message", {"session": h, "text": "after", "when": "after_turn"}))
            time.sleep(2.5)
            self.assertEqual(self.posts, [])
            self.transcript(ended=True)
            self.assertTrue(self.updated(rf"^{h}: its turn ended; your waiting message: handed to"))
            self.assertEqual(self.posts, [(CID, "after")])
            self.assertIn("cannot stop", self.orch.call("stop_session", {"session": h}))
        finally:
            p.kill()
            p.wait()

    def test_now_into_a_running_terminal_turn_goes_at_once(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "busy")
            self.transcript(ended=False)
            self.orch.call("send_message", {"session": f"claude:{CID}", "text": "stop, wrong file", "when": "now"})
            self.assertEqual(self.posts, [(CID, "stop, wrong file")])
        finally:
            p.kill()
            p.wait()

    def test_a_terminal_session_is_typed_into_when_it_can_be(self):
        typed = []

        class Target:
            how = "tmux"

            def type(self, text):
                typed.append(text)
                return True, ""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "busy")
            self.transcript(ended=True)
            self.orch.typer = lambda pid: Target() if pid == p.pid else None
            ans = self.orch.call("send_message", {"session": f"claude:{CID}", "text": "carry on"})
            self.assertIn("typed into", ans)
            self.assertEqual((typed, self.posts), (["carry on"], []))    # (typed; the inbox only when it cannot be)

            class Broken(Target):
                def type(self, text):
                    return False, "no pane"
            self.orch.typer = lambda pid: Broken()
            ans = self.orch.call("send_message", {"session": f"claude:{CID}", "text": "again"})
            self.assertIn("typing failed: no pane", ans)
            self.assertEqual(self.posts, [(CID, "again")])
        finally:
            p.kill()
            p.wait()

    def test_a_terminal_codex_session_gets_it_through_codex_queue(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "codex", "resume", XID])
        try:
            h = self.orch.handle("codex", XID)
            self.assertIn("queued into", self.orch.call("send_message", {"session": h, "text": "hi there"}))
            q = [x for x in logged(self.log) if "queue" in x]
            self.assertEqual((q[0]["queue"], q[0]["thread"]), ("hi there", XID))
            self.assertEqual(self.prompts(), [])
        finally:
            p.kill()
            p.wait()

    def test_a_terminal_opencode_session_is_refused(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "opencode", "-s", "ses_t"])
        try:
            self.orch.stores["opencode"] = S.OpenCodeStore(self.bins["opencode"], lambda argv, timeout=30: [
                {"id": "ses_t", "title": "t", "updated": time.time() * 1000, "directory": "/w"}])
            self.assertIn("I do not write into it", self.orch.call("send_message", {"session": "opencode:ses_t", "text": "x"}))
            self.assertEqual(self.prompts(), [])
        finally:
            p.kill()
            p.wait()

    def test_a_freshly_written_unfinished_session_counts_as_busy(self):
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows(ended=False))
        self.orch.stores["claude"] = S.ClaudeStore(self.home)
        h = self.orch.handle("claude", CID)
        self.assertIn("I do not write into it", self.orch.call("send_message", {"session": h, "text": "x"}))
        self.assertEqual(self.prompts(), [])

    def test_a_second_line_on_the_machine_cannot_run_the_same_session(self):
        # (Claude Code here: the fake registers no process, so only the lock stands between the two lines; for a real
        # one, or a Codex run, the other line also sees the run as a writer, as test_a_terminal_* show)
        other = self.make(state=self.dir / "state")             # (the same lock folder: another line's orchestrator)
        try:
            self.orch.call("send_message", {"session": f"claude:{CID}", "text": "slow job"})
            self.assertTrue(wait(lambda: len(self.prompts()) == 1))
            self.assertIn("held by another process", other.call("send_message", {"session": f"claude:{CID}", "text": "x"}))
            self.assertIn("already running here", str(self._again()))
        finally:
            other.close()

    def _again(self):
        try:
            self.orch._launch("claude", CID, ["true"], str(self.dir), "x", C.Settings())
        except LookupError as x:
            return x


class Index(Base):
    def many(self, n, days_old=0.0, name="Task"):
        now = time.time()
        for i in range(n):
            sid = f"{i:08x}-0000-0000-0000-{int(days_old):012d}"
            path = self.home / ".claude/projects/-w" / f"{sid}.jsonl"
            write_jsonl(path, claude_rows(f"{name} {i} " + "words " * 8, titled=False))
            t = now - days_old * 86400 - i * 60
            os.utime(path, (t, t))

    def test_running_first_recent_then_older_within_budget(self):
        self.many(40)
        self.many(200, days_old=30, name="Old")
        self.orch.index_tokens = 1200
        self.orch.call("send_message", {"session": f"codex:{XID}", "text": "slow job"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        text = self.orch.refresh()
        lines = text.splitlines()
        self.assertLessEqual(ix.tokens(text), 1200)
        first = next(ln for ln in lines if re.match(r"^[cxoa]\d+ ", ln))
        self.assertIn(" running ", first)
        self.assertIn("Not installed here", text) if not all(a.installed() for a in self.orch.adapters.values()) else None
        older = lines.index("Older than 7 days:")
        self.assertTrue(any("Task" in ln for ln in lines[:older]))
        self.assertTrue(any("Old" in ln for ln in lines[older:]))
        self.assertRegex(lines[-1], r"^\d+ more not shown")

    def test_same_name_sessions_collapse(self):
        now = time.time()
        for i in range(5):
            sid = f"{i:08x}-0000-0000-0000-000000000009"
            path = self.home / ".claude/projects/-w" / f"{sid}.jsonl"
            write_jsonl(path, claude_rows("Create notes.txt", titled=False))
            os.utime(path, (now - i, now - i))
        text = self.orch.refresh()
        self.assertEqual(sum('"Create notes.txt"' in ln for ln in text.splitlines()), 1)
        self.assertIn("+4 alike", text)

    def test_list_sessions_filters(self):
        self.many(3)
        self.assertIn('"Login fix"', self.orch.call("list_sessions", {"query": "login"}))
        self.assertNotIn("Task", self.orch.call("list_sessions", {"query": "login"}))
        self.assertIn("codex", self.orch.call("list_sessions", {"cli": "codex", "older": True}))
        self.assertEqual(self.orch.call("list_sessions", {"query": "nothing-like-this"}), "no sessions match")

    def test_the_handle_of_a_session_stays(self):
        a = self.orch.handle("claude", CID)
        self.orch.refresh()
        self.assertEqual(self.orch.handle("claude", CID), a)
        self.assertEqual(self.orch.resolve(a), ("claude", CID))
        self.assertEqual(self.orch.resolve(CID[:8]), ("claude", CID))


if __name__ == "__main__":
    unittest.main()
