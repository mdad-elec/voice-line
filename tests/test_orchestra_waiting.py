"""A session waiting on the caller (waiting.py): seen in the index, digests and updates, answered on the caller's word.
Run: python3 -m unittest discover -s tests -p 'test_orchestra_waiting.py'"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import env_log, fake_bin, logged, wait  # noqa: E402
from test_orchestra_digest import H, NOW, caller, end, result, say, tool  # noqa: E402
from test_orchestra_stores import write_jsonl  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import index as ix  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402
from voice_line.orchestra import waiting as W  # noqa: E402

ASKS = "44444444-aaaa-2222-3333-444444444444"
SCREEN = """Bash command
  rm -rf build
Do you want to proceed?
❯ 1. Yes
  2. Yes, and don't ask again for rm commands in /w/app
  3. No, and tell Claude what to do differently (esc)
"""


def evs_of(rows, tmp):
    p = pathlib.Path(tmp) / "x.jsonl"
    write_jsonl(p, rows)
    return X.events("claude", p, 0)


class Pending(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_question_and_a_plan_wait_at_once(self):
        q = evs_of([caller(NOW - 5, "pick"), tool(NOW - 4, "q1", "AskUserQuestion", {"questions": [
            {"question": "Which colour?", "options": [{"label": "Red"}, {"label": "Blue"}]}]})], self.tmp.name)
        w = W.pending(q, NOW, "bypassPermissions")
        self.assertEqual(w.kind, "question")
        self.assertIn("Which colour? (options: Red, Blue)", w.what)
        p = evs_of([caller(NOW - 5, "plan it"), tool(NOW - 4, "p1", "ExitPlanMode", {"plan": "1. do a"})], self.tmp.name)
        self.assertEqual(W.pending(p, NOW).kind, "plan")

    def test_the_clis_own_status_decides_before_the_silence(self):
        rows = [caller(NOW - 100, "build"), tool(NOW - 90, "b1", "Bash", {"command": "make all"})]
        evs = evs_of(rows, self.tmp.name)
        self.assertEqual(W.pending(evs, NOW, "", "waiting").kind, "permission")
        self.assertIsNone(W.pending(evs, NOW, "", "busy"))          # (it runs: no prompt)
        self.assertEqual(W.pending(evs, NOW, "").kind, "maybe-permission")
        self.assertIsNone(W.pending(evs, NOW, "bypassPermissions"))
        self.assertIsNone(W.pending(evs, NOW - 80, ""))             # (too fresh to tell)

    def test_an_instant_tool_left_open_is_a_permission_prompt(self):
        evs = evs_of([caller(NOW - 100, "fix"), tool(NOW - 90, "e1", "Edit", {"file_path": "/w/a.py"})], self.tmp.name)
        w = W.pending(evs, NOW, "default")
        self.assertEqual((w.kind, w.what), ("permission", "Edit /w/a.py"))
        done = evs_of([caller(NOW - 100, "fix"), tool(NOW - 90, "e1", "Edit", {"file_path": "/w/a.py"}),
                       result(NOW - 89, "e1", "ok")], self.tmp.name)
        self.assertIsNone(W.pending(done, NOW, "default"))

    def test_a_turn_that_ended_on_a_question(self):
        evs = evs_of([caller(NOW - 50, "status?"), say(NOW - 40, "Two tests fail. Should I fix them now?"),
                      end(NOW - 39)], self.tmp.name)
        self.assertEqual(W.asked_you(evs), "Should I fix them now?")

    def test_the_options_on_a_terminal_screen(self):
        opts = W.options(SCREEN)
        self.assertEqual([n for n, _l in opts], ["1", "2", "3"])
        self.assertEqual([W.choose(opts, d) for d in ("allow", "always", "deny")], ["1", "2", "3"])
        self.assertIsNone(W.choose(W.options("no prompt here"), "allow"))


class FakeTmux:
    def __init__(self, screen):
        self.shown, self.pressed, self.typed = screen, [], []

    def screen(self):
        return self.shown

    def press(self, *keys):
        self.pressed += keys
        return True, ""

    def type(self, text, paste=True):
        self.typed.append(text)
        return True, ""


class WithOrchestra(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        self.rec = self.home / ".claude/projects/-w-app" / f"{ASKS}.jsonl"
        write_jsonl(self.rec, [caller(NOW - 300, "pick a colour"), say(NOW - 290, "Let me ask."),
                               tool(NOW - 280, "q1", "AskUserQuestion", {"questions": [
                                   {"question": "Which colour?", "options": [{"label": "Red"}, {"label": "Blue"}]}]})])
        os.utime(self.rec, (NOW - 280, NOW - 280))
        self.bins = fake_bin(self.dir / "bin")
        self.log = self.dir / "cli.log"
        env_log(self.log)
        self.updates, self.clock, self.target = [], [NOW], None
        self.orch = O.Orchestrator(
            self.dir / "state", clis=("claude",), stores={"claude": S.ClaudeStore(self.home)},
            adapters={c: C.adapter(c, self.bins[c]) for c in C.CLIS}, on_update=self.updates.append,
            clock=lambda: self.clock[0], typer=lambda pid: self.target, inbox_post=lambda *a, **k: None)
        self.d = DG.Digester(self.orch, hours=24)
        self.orch.digester = self.d
        self.d.refresh()

    def tearDown(self):
        self.orch.close()
        self.tmp.cleanup()

    def test_a_waiting_terminal_session_in_the_index_digest_and_once_in_the_updates(self):
        h = self.orch.handle("claude", ASKS)
        self.orch._writers = lambda cli: {ASKS: S.Writer(4242, "terminal", "waiting", "registry")}
        self.assertIn("WAITING ON YOU: question", self.orch.index_text() if hasattr(self.orch, "index_text") else "")
        text = self.d.render(NOW - H, 4000)
        self.assertIn("WAITING ON YOU: waiting for your answer", text)
        self.assertIn("Which colour?", text)
        news = self.d.waits_news()
        self.assertEqual(len(news), 1)
        self.assertTrue(news[0].startswith(f"{h} is waiting for your answer"))
        self.assertEqual(self.d.waits_news(), [])

    def test_a_terminal_prompt_is_answered_in_its_tmux_pane_or_said_to_wait_there(self):
        h = self.orch.handle("claude", ASKS)
        self.orch._writers = lambda cli: {ASKS: S.Writer(4242, "terminal", "waiting", "registry")}
        with self.rec.open("a") as fh:
            fh.write(json.dumps(result(NOW - 200, "q1", "Blue")) + "\n")
            fh.write(json.dumps(tool(NOW - 100, "b1", "Bash", {"command": "rm -rf build"})) + "\n")
        os.utime(self.rec, (NOW - 100, NOW - 100))
        self.d.refresh()
        self.assertIn("cannot type into", self.orch.call("answer_prompt", {"session": h, "decision": "allow"}))
        self.target = FakeTmux(SCREEN)
        self.assertIn("answered", self.orch.call("answer_prompt", {"session": h, "decision": "deny",
                                                                    "text": "keep the build folder"}))
        self.assertEqual(self.target.pressed, ["3"])
        self.assertEqual(self.target.typed, ["keep the build folder"])

    def test_a_run_of_mine_holds_its_permission_prompt_until_the_caller_answers(self):
        self.clock[0] = __import__("time").time()
        self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "ask to touch a file"})
        self.assertTrue(wait(lambda: any("waiting for your permission" in u for u in self.updates)), self.updates)
        line = next(u for u in self.updates if "waiting for your permission" in u)
        self.assertIn("run «touch probe.txt» (Make a file)", line)
        key = next(iter(self.orch.runs))
        self.assertEqual(self.orch.waits_of(*key)[0].source, "run")
        h = self.orch.handle(*key)
        row = {"cli": key[0], "id": key[1], "name": "touch a file", "folder": str(self.dir), "last": self.clock[0],
               "state": "running", "model": "", "effort": ""}
        self.assertIn(f"{h} claude 1m running WAITING ON YOU: permission ", ix.line(self.orch, row))
        self.assertEqual(self.orch.call("answer_prompt", {"session": h, "decision": "always"}), f"answered {h}: always")
        self.assertTrue(wait(lambda: any("answered: allow" in u for u in self.updates)), self.updates)
        ans = [r["answer"] for r in logged(self.log) if "answer" in r]
        self.assertEqual(ans[-1]["response"]["behavior"], "allow")
        self.assertTrue(ans[-1]["response"]["updatedPermissions"])

    def test_a_run_of_mines_question_gets_the_callers_answer(self):
        self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "ask a question"})
        self.assertTrue(wait(lambda: any("waiting for your answer" in u for u in self.updates)), self.updates)
        h = self.orch.handle(*next(iter(self.orch.runs)))
        self.assertIn("needs the caller's answer", self.orch.call("answer_prompt", {"session": h, "decision": "answer"}))
        self.orch.call("answer_prompt", {"session": h, "decision": "answer", "text": "Blue"})
        self.assertTrue(wait(lambda: any('"Which one?": "Blue"' in u for u in self.updates)), self.updates)


class WhereItRuns(WithOrchestra):
    def test_a_start_says_where_it_runs_and_how_to_open_it_and_the_page_shows_it(self):
        rows = []
        self.orch.on_tool = lambda name, inp: rows.append((name, inp))
        said = self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "slow work"})
        self.assertTrue(wait(lambda: any(n == "mcp__sessions__where" for n, _i in rows)), rows)
        how, opener = self.orch.where(*next(iter(self.orch.runs)))
        self.assertTrue(how.startswith("in the background on this computer, with no window"))
        self.assertIn("claude --resume ", opener)
        where = [inp for name, inp in rows if name == "mcp__sessions__where"]
        self.assertEqual(len(where), 1)
        from voice_line import page_state as P
        kind, text = P.tool_line("mcp__sessions__where", where[0])
        self.assertIn("runs in the background", text)
        self.assertIn("open it: cd ", text)

    def test_a_terminal_session_is_said_to_take_it_in_its_terminal(self):
        self.orch._writers = lambda cli: {ASKS: S.Writer(4242, "terminal", "busy", "registry")}
        how, opener = self.orch.where("claude", ASKS)
        self.assertTrue(how.startswith("in its open terminal or app"))
        self.assertEqual(opener, "")


CODEX_PROMPT_SCREEN = """
Would you like to run the following command?

  $ rm -rf ../drafts-old

› 1. Yes, proceed
  2. Yes, and don't ask again for commands that start with `rm -rf`
  3. No, and tell Codex what to do differently

Press enter to confirm or esc to cancel
"""

CODEX_RUNNING_SCREEN = """
• Ran pytest tests/test_slug.py
• Working (28s • esc to interrupt)
  ◦ Running python3 tools/long_check.sh
"""

CODEX_IDLE_SCREEN = """
Done: 7 passed.

›
  ? for shortcuts                                         84% context left
"""


class CodexRunningVsPrompt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        self.bins = fake_bin(self.dir / "bin")

    def tearDown(self):
        self.tmp.cleanup()

    def _codex_orch(self, sid, rows, typer=None):
        p = self.home / f".codex/sessions/2026/12/27/rollout-2026-12-27T15-21-00-{sid}.jsonl"
        write_jsonl(p, rows)
        os.utime(p, (NOW - 25, NOW - 25))
        orch = O.Orchestrator(
            self.dir / "state", clis=("codex",), stores={"codex": S.CodexStore(self.home)},
            adapters={"codex": C.adapter("codex", self.bins["codex"])},
            clock=lambda: NOW, typer=typer or (lambda pid: None),
        )
        dig = DG.Digester(orch, hours=24)
        orch.digester = dig
        dig.refresh()
        return orch, dig, p

    def test_approval_never_and_disabled_sandbox_suppress_permission_guess_but_not_questions(self):
        evs = evs_of([caller(NOW - 100, "run"), tool(NOW - 60, "t1", "exec", {})], self.tmp.name)
        self.assertIsNone(W.pending(evs, NOW, "workspace-write", "", approval="never"))
        self.assertIsNone(W.pending(evs, NOW, "disabled", ""))
        self.assertEqual(W.pending(evs, NOW, "workspace-write", "", approval="on-request").kind, "maybe-permission")
        q = evs_of([caller(NOW - 5, "pick"), tool(NOW - 4, "q1", "AskUserQuestion", {"questions": [
            {"question": "Which port?", "options": [{"label": "7412"}]}]})], self.tmp.name)
        self.assertEqual(W.pending(q, NOW, "danger-full-access", "", approval="never").kind, "question")

    def test_codex_screen_classifiers_separate_prompt_running_and_idle(self):
        self.assertEqual(W.blocking_prompt(CODEX_PROMPT_SCREEN), "Would you like to run the following command?")
        opts = W.options(CODEX_PROMPT_SCREEN)
        self.assertEqual([n for n, _l in opts], ["1", "2", "3"])
        self.assertEqual([W.choose(opts, d) for d in ("allow", "always", "deny")], ["1", "2", "3"])
        self.assertIsNone(W.blocking_prompt(CODEX_RUNNING_SCREEN))
        self.assertTrue(W.screen_running(CODEX_RUNNING_SCREEN))
        self.assertIsNone(W.blocking_prompt(CODEX_IDLE_SCREEN))
        self.assertTrue(W._at_chat_input(CODEX_IDLE_SCREEN))
        self.assertFalse(W.screen_running(CODEX_IDLE_SCREEN))

    def test_long_codex_desktop_session_with_never_approval_never_cries_wolf(self):
        sid = "01a2b3b5-b196-7190-92b0-751e73a2a35e"
        rows = [
            {"timestamp": X.iso(NOW - 2000), "type": "session_meta",
             "payload": {"id": sid, "cwd": "/w/trading", "originator": "Codex Desktop"}},
            {"timestamp": X.iso(NOW - 1900), "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "Keep both canaries live"}]}},
            {"timestamp": X.iso(NOW - 1899), "type": "event_msg", "payload": {"type": "task_started"}},
            {"timestamp": X.iso(NOW - 1800), "type": "turn_context", "payload": {
                "model": "gpt-6.3-astra", "effort": "ultra", "cwd": "/w/trading",
                "approval_policy": "never", "approvals_reviewer": "user",
                "sandbox_policy": {"type": "danger-full-access"},
                "permission_profile": {"type": "disabled"},
                "active_permission_profile": {"id": ":danger-full-access"},
            }},
        ]
        # > 600 KB of tool outputs between turn_context and the currently running 25s exec call
        pad = "z" * 20000
        for i in range(32):
            rows.append({"timestamp": X.iso(NOW - 1000 + i), "type": "response_item",
                         "payload": {"type": "custom_tool_call_output", "call_id": f"old{i}", "output": pad}})
        rows.append({"timestamp": X.iso(NOW - 25), "type": "response_item",
                     "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "call_live",
                                 "input": 'await eval(load("p"))(52068,26500,205)\n'}})
        orch, dig, _ = self._codex_orch(sid, rows)
        try:
            w = S.Writer(47023, "app", "", "open file")
            self.assertEqual(orch.waits_of("codex", sid, writer=w), [])
            self.assertEqual(dig.waits_news(writers={"codex": {sid: w}}), [])
        finally:
            orch.close()

    def test_codex_on_request_terminal_suppresses_running_screen_and_upgrades_real_prompt(self):
        sid = "55555555-aaaa-2222-3333-444444444444"
        rows = [
            {"timestamp": X.iso(NOW - 120), "type": "session_meta", "payload": {"id": sid, "cwd": "/w/textkit"}},
            {"timestamp": X.iso(NOW - 100), "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "Delete old drafts"}]}},
            {"timestamp": X.iso(NOW - 99), "type": "event_msg", "payload": {"type": "task_started"}},
            {"timestamp": X.iso(NOW - 98), "type": "turn_context", "payload": {
                "model": "gpt-6.3-astra", "cwd": "/w/textkit",
                "approval_policy": "on-request", "sandbox_policy": {"type": "workspace-write"}}},
            {"timestamp": X.iso(NOW - 35), "type": "response_item",
             "payload": {"type": "function_call", "name": "shell", "call_id": "sh1",
                         "arguments": json.dumps({"command": "rm -rf ../drafts-old"})}},
        ]
        target = FakeTmux(CODEX_RUNNING_SCREEN)
        orch, _, _ = self._codex_orch(sid, rows, typer=lambda pid: target if pid == 9100 else None)
        try:
            w = S.Writer(9100, "terminal", "", "open file")
            # Actively running on terminal screen -> NO false maybe-permission
            self.assertEqual(orch.waits_of("codex", sid, writer=w), [])

            # Real Codex permission prompt on screen -> upgraded to definite 'permission' and answerable!
            orch._wait_screen_cache.clear()
            target.shown = CODEX_PROMPT_SCREEN
            orch._writers = lambda cli: {sid: w} if cli == "codex" else {}
            waits = orch.waits_of("codex", sid, writer=w)
            self.assertEqual(len(waits), 1)
            self.assertEqual(waits[0].kind, "permission")
            self.assertNotIn("or still running", waits[0].what)
            ans = orch.call("answer_prompt", {"session": f"codex:{sid}", "decision": "allow"})
            self.assertIn("answered", ans)
            self.assertEqual(target.pressed, ["1"])
        finally:
            orch.close()

    def test_codex_app_on_request_uses_matching_child_process_to_tell_running_vs_prompt(self):
        sid = "66666666-aaaa-2222-3333-444444444444"
        rows = [
            {"timestamp": X.iso(NOW - 120), "type": "session_meta", "payload": {"id": sid, "cwd": "/w/trading"}},
            {"timestamp": X.iso(NOW - 100), "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "Run the slow suite"}]}},
            {"timestamp": X.iso(NOW - 99), "type": "event_msg", "payload": {"type": "task_started"}},
            {"timestamp": X.iso(NOW - 98), "type": "turn_context", "payload": {
                "model": "gpt-6.3-astra", "cwd": "/w/trading",
                "approval_policy": "on-request", "sandbox_policy": {"type": "workspace-write"}}},
            {"timestamp": X.iso(NOW - 35), "type": "response_item",
             "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "ex1",
                         "input": 'exec_command({cmd: "pytest tests/test_slow_canary.py"})'}},
        ]
        orch, _, _ = self._codex_orch(sid, rows)
        real_procs, real_parents = S._processes, S.system.HERE.parents
        try:
            w = S.Writer(47023, "app", "", "open file")
            # 1. Only idle persistent helpers (node_repl, codex-code-mode-host) -> prompt still surfaces
            S.system.HERE.parents = lambda: {47023: 47005, 47319: 47023, 71209: 47023}
            S._processes = lambda: [
                (47023, "/Applications/ChatGPT.app/.../codex app-server"),
                (47319, "/Applications/ChatGPT.app/.../node_repl"),
                (71209, "/Applications/ChatGPT.app/.../codex-code-mode-host --listen grpc+stdio://"),
            ]
            waits = orch.waits_of("codex", sid, writer=w)
            self.assertEqual(len(waits), 1)
            self.assertEqual(waits[0].kind, "maybe-permission")

            # 2. Unrelated thread's child command under shared app-server -> must NOT suppress this thread!
            orch._wait_proc_cache.clear() if hasattr(orch, "_wait_proc_cache") else None
            S.system.HERE.parents = lambda: {47023: 47005, 90576: 47023}
            S._processes = lambda: [
                (47023, "/Applications/ChatGPT.app/.../codex app-server"),
                (90576, "ssh ubuntu@other-host tail -f /var/log/unrelated.log"),
            ]
            waits2 = orch.waits_of("codex", sid, writer=w)
            self.assertEqual(len(waits2), 1)
            self.assertEqual(waits2[0].kind, "maybe-permission")

            # 3. Live child running THIS session's command -> actually running, NOT waiting for permission!
            orch._wait_proc_cache.clear() if hasattr(orch, "_wait_proc_cache") else None
            S.system.HERE.parents = lambda: {47023: 47005, 71209: 47023, 91234: 71209}
            S._processes = lambda: [
                (47023, "/Applications/ChatGPT.app/.../codex app-server"),
                (71209, "/Applications/ChatGPT.app/.../codex-code-mode-host --listen grpc+stdio://"),
                (91234, "/w/trading/.venv/bin/python -m pytest tests/test_slow_canary.py"),
            ]
            self.assertEqual(orch.waits_of("codex", sid, writer=w), [])

            # 4. Desktop app writer reports honestly in where() and session_screen()
            orch._writers = lambda cli: {sid: w} if cli == "codex" else {}
            how, opener = orch.where("codex", sid)
            self.assertIn("Codex desktop app", how)
            self.assertEqual(opener, "")
            self.assertIn("Codex desktop app", orch.t_session_screen(f"codex:{sid}"))
        finally:
            S._processes = real_procs
            S.system.HERE.parents = real_parents
            orch.close()

    def test_unreadable_terminal_uses_live_child_process_to_tell_running_vs_prompt(self):
        sid = "77777777-aaaa-2222-3333-444444444444"
        rows = [
            {"timestamp": X.iso(NOW - 120), "type": "session_meta", "payload": {"id": sid, "cwd": "/w/app"}},
            {"timestamp": X.iso(NOW - 100), "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "Run the check"}]}},
            {"timestamp": X.iso(NOW - 99), "type": "event_msg", "payload": {"type": "task_started"}},
            {"timestamp": X.iso(NOW - 98), "type": "turn_context", "payload": {
                "model": "gpt-6.3-astra", "cwd": "/w/app",
                "approval_policy": "on-request", "sandbox_policy": {"type": "workspace-write"}}},
            {"timestamp": X.iso(NOW - 35), "type": "response_item",
             "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "ex2",
                         "input": 'await eval(load("p"))(52068,26500,205)\n'}},
        ]
        orch, _, _ = self._codex_orch(sid, rows)
        real_procs, real_parents = S._processes, S.system.HERE.parents
        try:
            w = S.Writer(8100, "terminal", "", "open file")
            # No active child process -> waiting on prompt still surfaces
            S.system.HERE.parents = lambda: {8100: 8000}
            S._processes = lambda: [(8100, "codex")]
            self.assertEqual(orch.waits_of("codex", sid, writer=w)[0].kind, "maybe-permission")

            # Live non-helper child executing under this single-session terminal CLI -> running, not waiting
            orch._wait_proc_cache.clear()
            S.system.HERE.parents = lambda: {8100: 8000, 8155: 8100}
            S._processes = lambda: [(8100, "codex"), (8155, "/bin/zsh -lc python3 tools/long_check.sh")]
            self.assertEqual(orch.waits_of("codex", sid, writer=w), [])
        finally:
            S._processes = real_procs
            S.system.HERE.parents = real_parents
            orch.close()


AGY_WRAPPED_PROMPT_SCREEN = """
Earlier notes:
  1. Drafted the reply in local notes
  2. Verified the attachments

Requesting permission for:
   python3 /Users/alex/scripts/send_reply.py --to dr.casey@example.edu --attach cv.pdf

Run this command?
> 1. Yes, run command
  2. Yes, and always allow in this conversation for commands that start with
  'python3 /Users/alex/scripts/send_reply.py --to dr.casey@example.edu'
  3. Yes, and always allow for commands that start with 'python3
/Users/alex/scripts/send_reply.py'
  4. No, cancel

  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command
"""

AGY_BOXED_HIGHLIGHTED_SCREEN = """
┌──────────────────────────────────────────────────────────────────────────┐
│ Run this command?                                                        │
│   1. Yes, run command                                                    │
│ ▸ 2. Yes, and always allow in this conversation for commands starting    │
│   with 'python3 send_reply.py'                                           │
│   3. Yes, and always allow for commands starting with 'python3'          │
│      12. stray number inside wrapped preview                             │
│   4. No, cancel                                                          │
└──────────────────────────────────────────────────────────────────────────┘
  ↑/↓ Navigate · esc to cancel
"""


class AntigravityWrappedPromptOptions(unittest.TestCase):
    def test_wrapped_continuation_lines_do_not_truncate_prompt_to_only_option_4(self):
        opts = W.options(AGY_WRAPPED_PROMPT_SCREEN)
        self.assertEqual([n for n, _ in opts], ["1", "2", "3", "4"], opts)
        self.assertIn("Yes, run command", opts[0][1])
        self.assertIn("send_reply.py", opts[1][1])
        self.assertIn("No, cancel", opts[3][1])
        self.assertEqual(W.selected_option(AGY_WRAPPED_PROMPT_SCREEN), 0)
        self.assertEqual(W.choose(opts, "allow"), "1")
        self.assertEqual(W.choose(opts, "always"), "2")
        self.assertEqual(W.choose(opts, "deny"), "4")
        self.assertIsNotNone(W.blocking_prompt(AGY_WRAPPED_PROMPT_SCREEN))

    def test_boxed_prompt_with_triangle_cursor_and_stray_number_keeps_all_options_and_cursor(self):
        opts = W.options(AGY_BOXED_HIGHLIGHTED_SCREEN)
        self.assertEqual([n for n, _ in opts], ["1", "2", "3", "4"], opts)
        self.assertEqual(W.selected_option(AGY_BOXED_HIGHLIGHTED_SCREEN), 1)
        self.assertEqual(W.choose(opts, "allow"), "1")
        self.assertEqual(W.choose(opts, "always"), "2")
        self.assertEqual(W.choose(opts, "deny"), "4")

    def test_answer_prompt_on_wrapped_agy_screen_succeeds_for_allow_always_and_deny(self):
        with tempfile.TemporaryDirectory() as td:
            tgt = FakeTmux(AGY_WRAPPED_PROMPT_SCREEN)
            orch = O.Orchestrator(td, clis=("agy",), typer=lambda pid: tgt)
            try:
                orch.stores["agy"].writers = lambda own=(): {"a3": S.Writer(3333, "terminal", "active", "lock")}
                res_allow = orch.call("answer_prompt", {"session": "agy:a3", "decision": "allow"})
                self.assertIn("answered", res_allow, res_allow)
                self.assertIn("Yes, run command", res_allow)
                self.assertEqual(tgt.pressed, ["Enter"])

                tgt.pressed.clear()
                res_always = orch.call("answer_prompt", {"session": "agy:a3", "decision": "always"})
                self.assertIn("answered", res_always, res_always)
                self.assertEqual(tgt.pressed, ["Down", "Enter"])

                tgt.pressed.clear()
                res_deny = orch.call("answer_prompt", {"session": "agy:a3", "decision": "deny"})
                self.assertIn("answered", res_deny, res_deny)
                self.assertEqual(tgt.pressed, ["Down", "Down", "Down", "Enter"])
            finally:
                orch.close()


if __name__ == "__main__":
    unittest.main()
