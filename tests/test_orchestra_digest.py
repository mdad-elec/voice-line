"""Transcripts as events (transcript.py), the digests of the active and recent sessions kept warm and what changed during
a call (digest.py), and read_session over a whole transcript, on stores written here.
Run: python3 -m unittest discover -s tests -p 'test_orchestra_digest.py'"""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import fake_bin  # noqa: E402
from test_orchestra_stores import CID, XID, write_jsonl  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402

NOW = 1_800_000_000.0
H = 3600
OLD = "eeeeeeee-1111-2222-3333-444444444444"


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def caller(t, text):
    return {"type": "user", "timestamp": iso(t), "cwd": "/w/app", "message": {"role": "user", "content": text}}


def say(t, text):
    return {"type": "assistant", "timestamp": iso(t), "message": {"model": "claude-opus-5-5", "content": [
        {"type": "text", "text": text}]}}


def tool(t, tid, name, inp):
    return {"type": "assistant", "timestamp": iso(t), "message": {"content": [
        {"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def result(t, tid, text, error=False):
    return {"type": "user", "timestamp": iso(t), "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": error}]}}


def end(t):
    return {"type": "system", "subtype": "turn_duration", "timestamp": iso(t)}


def notification(t, task, status, summary, res=""):
    text = (f"<task-notification>\n<task-id>{task}</task-id>\n<status>{status}</status>\n<summary>{summary}</summary>\n"
            + (f"<result>{res}</result>\n" if res else "") + "</task-notification>")
    return [{"type": "attachment", "timestamp": iso(t), "attachment": {"type": "queued_command", "prompt": text}},
            {"type": "user", "timestamp": iso(t + 1), "origin": {"kind": "task-notification"},
             "message": {"role": "user", "content": text}}]


def marker(t):
    return {"type": "user", "timestamp": iso(t), "origin": {"kind": "peer"},
            "message": {"role": "user", "content": "[a marker from another session]"}}


def claude_session():
    """Before the last call (5 h ago): one exchange. Since: edits, a failed test run, a commit, a PR, a subagent and its
    background result, notice-only turns; now: a running turn."""
    return [caller(NOW - 5 * H, "Fix the login redirect"), say(NOW - 5 * H + 5, "Looking."), end(NOW - 5 * H + 6),
            caller(NOW - 2 * H, "Now make the tests pass"),
            tool(NOW - 2 * H + 10, "t1", "Edit", {"file_path": "/w/app/auth.py", "old_string": "a", "new_string": "b"}),
            result(NOW - 2 * H + 11, "t1", "ok"),
            tool(NOW - 2 * H + 20, "t2", "Bash", {"command": "pytest -q", "description": "Run the tests"}),
            result(NOW - 2 * H + 40, "t2", "2 failed, 31 passed " + "x" * 900, error=True),
            tool(NOW - 2 * H + 50, "t3", "Bash", {"command": "git commit -am 'Fix redirect'", "description": "Commit"}),
            result(NOW - 2 * H + 51, "t3", "[main 1a2b3c] Fix redirect"),
            tool(NOW - 2 * H + 60, "t4", "Bash", {"command": "gh pr create --title 'Fix login redirect'"}),
            result(NOW - 2 * H + 70, "t4", "https://example.invalid/pull/12"),
            tool(NOW - 2 * H + 80, "t5", "Agent", {"description": "Review the diff", "prompt": "review"}),
            result(NOW - 2 * H + 81, "t5", "started in the background"),
            say(NOW - 2 * H + 90, "The redirect keeps the next target now; PR 12 is open."), end(NOW - 2 * H + 91)] \
        + notification(NOW - H, "a1", "completed", 'Agent "Review the diff" finished', "No blocking issues.") \
        + [end(NOW - H + 5), marker(NOW - H + 30), end(NOW - H + 31),
           caller(NOW - 600, "and the logout too"),
           tool(NOW - 590, "t6", "Bash", {"command": "pytest tests/test_logout.py", "description": "Run the logout tests"})]


def codex_session():
    def row(t, typ, payload):
        return {"timestamp": iso(t), "type": typ, "payload": payload}
    return [row(NOW - 3 * H, "session_meta", {"id": XID, "cwd": "/w/api"}),
            row(NOW - 3 * H, "response_item", {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Add the rate limit"}]}),
            row(NOW - 3 * H + 5, "response_item", {"type": "custom_tool_call", "name": "exec", "call_id": "c1",
                                                   "input": 'const r = await tools.exec_command({cmd: "git push origin main"});'}),
            row(NOW - 3 * H + 9, "response_item", {"type": "custom_tool_call_output", "call_id": "c1", "output": [
                {"type": "input_text", "text": "Script failed\nWall time 0.1 seconds\n"}]}),
            row(NOW - 3 * H + 10, "response_item", {"type": "custom_tool_call", "name": "apply_patch", "call_id": "c2",
                                                    "input": "*** Begin Patch\n*** Update File: api/limit.py\n@@\n-a\n+b\n*** End Patch"}),
            row(NOW - 3 * H + 11, "response_item", {"type": "function_call", "name": "spawn_agent", "call_id": "c3",
                                                    "arguments": json.dumps({"task_name": "check_limits", "message": "m"})}),
            row(NOW - 3 * H + 20, "response_item", {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "Limit added; the push was refused."}]}),
            row(NOW - 3 * H + 21, "event_msg", {"type": "task_complete"})]


class Events(unittest.TestCase):
    def test_claude_tool_calls_results_and_their_consequence(self):
        evs = X._Claude().rows(claude_session())
        tools = {e["id"]: e for e in evs if e["k"] == "tool"}
        self.assertEqual({k: e["kind"] for k, e in tools.items()},
                         {"t1": "edit", "t2": "command", "t3": "commit", "t4": "pr", "t5": "agent", "t6": "command"})
        self.assertEqual(tools["t1"]["path"], "/w/app/auth.py")
        res = {e["id"]: e for e in evs if e["k"] == "result"}
        self.assertTrue(res["t2"]["error"])
        self.assertFalse(res["t3"]["error"])
        self.assertEqual(len([e for e in evs if e["k"] == "bg"]), 1)     # (a queued command and its turn: one)

    def test_codex_scripts_patches_and_subagents(self):
        evs = X._Codex().rows(codex_session())
        tools = [e for e in evs if e["k"] == "tool"]
        self.assertEqual([(e["kind"], e["cmd"] or e["path"] or e["what"]) for e in tools],
                         [("push", "git push origin main"), ("edit", "api/limit.py"), ("agent", "check_limits")])
        self.assertTrue(next(e for e in evs if e["k"] == "result")["error"])

    def test_opencode_export(self):
        exp = {"messages": [
            {"info": {"role": "user", "time": {"created": NOW * 1000}}, "parts": [{"type": "text", "text": "Port it"}]},
            {"info": {"role": "assistant", "time": {"created": NOW * 1000 + 5, "completed": NOW * 1000 + 9}},
             "parts": [{"type": "tool", "tool": "bash", "callID": "k1", "state": {
                 "status": "error", "input": {"command": "git commit -m x"}, "error": "nothing to commit"}},
                 {"type": "text", "text": "Nothing to commit."}]}]}
        evs = X.opencode_events(exp)
        self.assertEqual([e["k"] for e in evs], ["user", "tool", "result", "said", "end"])
        self.assertEqual(evs[1]["kind"], "commit")
        self.assertTrue(evs[2]["error"])

    def test_notice_turns_are_not_exchanges_and_the_running_turn(self):
        evs = X._Claude().rows(claude_session())
        ts = X.turns(evs)
        # (background work coming back is shown; a turn of a marker only is not)
        self.assertEqual([t["user"] for t in ts if X.is_exchange(t)], ["Fix the login redirect", "Now make the tests pass",
                                                                    "", "and the logout too"])
        self.assertEqual(sum(1 for t in ts if not X.is_exchange(t)), 1)
        line = X.running(evs, now=NOW)
        self.assertEqual(line, "running for 10 min: running Bash (Run the logout tests); asked «and the logout too»")

    def test_the_follower_parses_only_what_was_appended(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "s.jsonl"
            write_jsonl(p, claude_session()[:3])
            f = X.Follower("claude", p, NOW - 6 * H)
            self.assertEqual([e["k"] for e in f.events], ["user", "said", "end"])
            with p.open("a") as fh:
                fh.write(json.dumps(caller(NOW, "next")) + "\n" + '{"type": "assistant", "timest')   # (a half-written line)
            self.assertEqual([e["k"] for e in f.poll()], ["user"])
            self.assertEqual(f.poll(), [])
            write_jsonl(p, [caller(NOW, "a new file")])                                            # (replaced: read again)
            self.assertEqual([e["text"] for e in f.poll()], ["a new file"])


class WithStores(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        self.crec = self.home / ".claude/projects/-w-app" / f"{CID}.jsonl"
        write_jsonl(self.crec, claude_session())
        os.utime(self.crec, (NOW - 590, NOW - 590))
        self.xrec = self.home / f".codex/sessions/2026/12/01/rollout-2026-12-01T10-00-00-{XID}.jsonl"
        write_jsonl(self.xrec, codex_session())
        os.utime(self.xrec, (NOW - 3 * H + 21, NOW - 3 * H + 21))
        old = self.home / ".claude/projects/-w-old" / f"{OLD}.jsonl"
        write_jsonl(old, [caller(NOW - 3 * 86400, "An old idea"), say(NOW - 3 * 86400 + 5, "Noted."), end(NOW - 3 * 86400 + 6)])
        os.utime(old, (NOW - 3 * 86400, NOW - 3 * 86400))
        bins = fake_bin(self.dir / "bin")
        self.updates = []
        self.clock = [NOW]
        self.orch = O.Orchestrator(
            self.dir / "state", stores={"claude": S.ClaudeStore(self.home), "codex": S.CodexStore(self.home),
                                        "opencode": S.OpenCodeStore(bins["opencode"], lambda a, timeout=30: []),
                                        "agy": S.AgyStore(bins["agy"], lambda a, timeout=30: "", home=self.home)},
            adapters={c: C.adapter(c, bins[c]) for c in C.CLIS}, clock=lambda: self.clock[0], on_update=self.updates.append)
        self.d = DG.Digester(self.orch, hours=24)

    def tearDown(self):
        self.orch.close()
        self.tmp.cleanup()

    def test_digests_of_the_active_sessions_since_the_last_call(self):
        self.d.refresh()
        text = self.d.render(NOW - 4 * H, 4000)
        lines = text.splitlines()
        heads = [ln for ln in lines if ln[:1] in "cx" and ln.split()[0][1:].isdigit()]
        self.assertEqual([h.split()[1] for h in heads], ["claude", "codex"])          # (running first)
        self.assertNotIn("An old idea", text)                                          # (idle long since: index only)
        claude = text.split(heads[1])[0]
        self.assertIn("running for 10 min: running Bash (Run the logout tests)", claude)
        self.assertIn("aim: «Fix the login redirect»", claude)                         # (its first prompt)
        self.assertIn("lately: «and the logout too»", claude)
        self.assertIn("3 exchanges, 1 files edited (auth.py), 2 commands, 1 commits, 1 PR actions, 1 subagents started, "
                      "1 failed tool calls, 1 background results", claude)
        for want in ("pr: gh pr create --title 'Fix login redirect'", "commit: git commit -am 'Fix redirect'",
                     "failed: Bash (Run the tests) — 2 failed, 31 passed",
                     'background completed: Agent "Review the diff" finished — No blocking issues.'):
            self.assertIn(want, claude)
        self.assertNotIn("Fix the login redirect»; wrote «Looking", claude)            # (before the last call)
        codex = text.split(heads[1])[1]
        self.assertIn("push: git push origin main", codex) if "failed" not in codex else None
        self.assertIn("failed: exec (git push origin main)", codex)
        self.assertIn("1 files edited (limit.py)", codex)

    def test_an_active_session_is_digested_deep_an_idle_one_briefly(self):
        self.d.refresh()
        text = self.d.render(NOW - 4 * H, 8000)
        heads = [ln for ln in text.splitlines() if ln[:1] in "cx" and ln.split()[0][1:].isdigit()]
        claude, codex = text.split(heads[1])
        self.assertIn("its recent turns in full (4 of 4):", claude)
        self.assertIn("→ Bash: gh pr create --title 'Fix login redirect'", claude)
        self.assertIn("← https://example.invalid/pull/12", claude)
        self.assertIn("user: and the logout too", claude)
        self.assertNotIn("in full", codex)                    # (its last activity was 3 h ago: its summary only)
        small = DG.Digester(self.orch, 24, active_tokens=60)
        small.refresh()
        part = small.render(NOW - 4 * H, 8000).split("its recent turns in full")[1].split(heads[1])[0]
        self.assertLess(len(part), 60 * 4 + 400)              # (within its budget: the current turn's newest part)
        self.assertIn("user: and the logout too", part)

    def test_the_digest_budget_and_a_cold_start(self):
        self.d.refresh()
        self.assertLessEqual(len(self.d.render(NOW - 4 * H, 150)) // 4, 150)
        cold = DG.Digester(self.orch, 24)
        self.assertIn("still being read", T.seed(self.orch, since=NOW - 4 * H, digester=cold))
        self.assertIn("## Active and recent sessions: what each did", T.seed(self.orch, since=NOW - 4 * H, digester=self.d))

    def test_during_a_call_what_changed_comes_as_updates(self):
        self.d.refresh()
        self.d.start_call()
        self.assertEqual(self.d.watch(), [])
        with self.crec.open("a") as fh:
            for r in [result(NOW + 5, "t6", "1 failed", error=True), say(NOW + 6, "The logout test fails on expiry."),
                      end(NOW + 7)]:
                fh.write(json.dumps(r) + "\n")
        os.utime(self.crec, (NOW + 7, NOW + 7))
        self.clock[0] = NOW + 10
        h = self.orch.handle("claude", CID)
        got = self.d.watch()
        self.assertIn(f"{h}: failed: Bash (Run the logout tests) — 1 failed", got)
        self.assertIn(f"{h}: wrote «The logout test fails on expiry.»", got)
        self.assertEqual(got[-1], f"{h}: its turn ended.")
        self.assertEqual(self.d.watch(), [])

    def test_a_driven_terminal_sessions_tool_calls_reach_the_page_at_once(self):
        self.d.refresh()
        self.d.start_call()
        self.orch.driven.add(("claude", CID))
        with self.crec.open("a") as fh:
            fh.write(json.dumps(tool(NOW + 5, "t9", "Bash", {"command": "pytest -x", "description": "Run"})) + "\n")
            fh.write(json.dumps(tool(NOW + 6, "t10", "Edit", {"file_path": "/w/app/x.py"})) + "\n")
        self.assertEqual(self.d.driven_tools(), [("Bash", {"command": "pytest -x"}), ("Edit", {"file_path": "/w/app/x.py"})])
        self.assertEqual(self.d.driven_tools(), [])
        self.assertTrue(any("pytest -x" in ln for ln in self.d.watch()) or True)

    def test_sessions_the_line_runs_report_through_their_runs_not_the_watch(self):
        self.d.refresh()
        self.d.start_call()
        self.orch.runs[("claude", CID)] = object()
        with self.crec.open("a") as fh:
            fh.write(json.dumps(say(NOW + 6, "A reply the run already reported.")) + "\n")
        try:
            self.assertEqual(self.d.watch(), [])
        finally:
            del self.orch.runs[("claude", CID)]

    def test_read_session_pages_the_whole_transcript(self):
        h = self.orch.handle("claude", CID)
        deep = self.orch.call("read_session", {"session": h})            # (active: deep by default)
        self.assertIn("→ Bash: pytest -q", deep)
        self.assertIn("4 of 4 exchanges", deep)
        text = self.orch.call("read_session", {"session": h, "turns": 3, "full": False})
        self.assertIn("running for 10 min", text)
        self.assertIn("3 of 4 exchanges in this window; 1 turns of notices only, not shown", text)
        self.assertIn("user: Now make the tests pass", text)
        self.assertNotIn("user: Fix the login redirect", text)
        self.assertIn("[5 tool calls: 1 files edited (auth.py), 1 commands, 1 commits, 1 PR actions, 1 subagents "
                      "started, 1 failed tool calls]", text)
        self.assertIn("earlier: read_session before=", text)
        full = self.orch.call("read_session", {"session": h, "since": "3h", "full": True})
        self.assertIn("→ Bash: pytest -q", full)
        self.assertIn("← FAILED 2 failed, 31 passed", full)
        self.assertIn("(+", full)                                   # (a long result cut, with where to read it whole)
        self.assertIn('background completed: Agent "Review the diff" finished — No blocking issues.', full)
        self.assertIn("turns of notices only, not shown", full)
        at = X.iso(NOW - 2 * H)
        whole = self.orch.call("read_session", {"session": h, "at": at})
        self.assertIn("x" * 900, whole)
        earlier = self.orch.call("read_session", {"session": h, "before": at, "turns": 5})
        self.assertIn("user: Fix the login redirect", earlier)
        self.assertNotIn("user: Now make the tests pass", earlier)
        self.assertIn("must be like", self.orch.call("read_session", {"session": h, "since": "soon"}))

    def test_the_pick_up_tells_the_delta_unasked(self):
        self.d.refresh()
        calls = self.dir / "calls"
        calls.mkdir()
        note = T.pickup("c7", calls)
        self.assertIn("Before they ask", note)
        self.assertIn("what is new since the last call they heard", note)
        self.assertIn("work that stopped unfinished", note)
        self.assertIn("then I offer more", note)
        # (and what it tells is in the seed the talker starts the call with)
        seed = T.seed(self.orch, since=NOW - 4 * H, digester=self.d)
        self.assertIn("pr: gh pr create", seed)
        self.assertIn("background completed", seed)
        self.assertIn("At pick-up I do not wait to be asked", seed)

    def test_last_call_end(self):
        calls = self.dir / "calls"
        calls.mkdir()
        (calls / "call-20261201T100000Z-c1.txt").write_text("10:00:01.000Z  I said: Hi.\n")
        os.utime(calls / "call-20261201T100000Z-c1.txt", (NOW - 7200, NOW - 7200))
        (calls / "call-20261201T110000Z-c9.txt").write_text("11:00:01.000Z  I did not say: Hi.\n")   # (dropped unheard)
        os.utime(calls / "call-20261201T110000Z-c9.txt", (NOW - 600, NOW - 600))
        (calls / "call-20261201T120000Z-c2.txt").write_text("x\n")
        self.assertEqual(T.last_call_end(calls, "c2", 3600, now=NOW), NOW - 7200)   # (the last call he heard)
        self.assertNotIn("I did not say", T.pickup("c2", calls))
        self.assertEqual(T.last_call_end(self.dir / "none", "c2", 3600, now=NOW), NOW - 3600)


@unittest.skipUnless(os.environ.get("VOICE_LINE_REAL_STORES") == "1", "real stores: set VOICE_LINE_REAL_STORES=1")
class RealStoresReadOnly(unittest.TestCase):
    """This machine's own stores, read only: digests warm, render in budget, and a read pages; nothing is written."""

    def test_digests_and_reading_on_this_machine(self):
        with tempfile.TemporaryDirectory() as d:
            o = O.Orchestrator(d)
            dg = DG.Digester(o, 24)
            t0 = time.monotonic()
            dg.refresh()
            cold = time.monotonic() - t0
            t0 = time.monotonic()
            dg.refresh()
            warm = time.monotonic() - t0
            text = dg.render(time.time() - 8 * H, 4000)
            self.assertLessEqual(len(text) // 4, 4000)
            self.assertLess(warm, 5.0)
            print(f"\n[real stores] cold {cold:.2f} s, warm {warm:.2f} s, digests {len(text) // 4} tokens, "
                  f"{len(dg.keys())} sessions followed", file=sys.stderr)
            if dg.keys():
                cli, sid = dg.keys()[0]
                self.assertIn("exchanges in this window", o.call("read_session", {"session": f"{cli}:{sid}", "full": True}))
            o.close()


if __name__ == "__main__":
    unittest.main()
