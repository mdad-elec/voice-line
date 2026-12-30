"""Regression tests for:
1. Tightened inline-delegation guardrails:
   - `AgyTalker` omits `write_file`/`edit_file`/`schedule` from `AGENT_MD`, respects `enable_bash=False`,
     lowers `INLINE_CMD_TIMEOUT_S` to 8.0s, tracks parallel `run_command` steps without wiping timers
     on unrelated tool updates, caps cumulative per-turn inline `run_command` time, and fast-cuts
     interactive/blocking commands like `colab usage` or recursive `find`.
   - `ForkTalker` (`claude.py`) interrupts a hung bare `Bash` tool call past `inline_cmd_timeout_s`.
   - All talker prompts forbid interactive/OAuth/login/multi-step shell commands inline.
2. Clean terminal window cleanup protocol (`desk.py`, `orchestrator.py`, `tools_schema.py`):
   - `Desk.open()` captures the macOS Terminal.app window ID; `Desk.close()` kills tmux AND closes
     the macOS Terminal.app window (no lingering `[Process completed]` windows).
   - `Desk.reap_dead_windows()` sweeps dead `[Process completed]` voice-line Terminal windows safely.
   - `Orchestrator._desk_tick()` closes the Terminal window immediately when a managed session quits.
   - `Orchestrator._reap_desk()` / `cleanup_sessions` reaps dead windows and auto-closes finished idle
     managed windows (past `desk_idle_close_s` or immediately on `include_idle=True`) while NEVER
     closing running sessions, sessions with active goals/queues, or sessions waiting on a prompt.

Run: .venv/bin/python -m unittest tests/test_inline_and_terminal_cleanup.py
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from voice_line import config as CFG  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import desk as DK  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import talker as TK  # noqa: E402
from voice_line.orchestra import tools_schema as TS  # noqa: E402
from voice_line.orchestra import waiting as W  # noqa: E402
from voice_line.providers import agy  # noqa: E402
from voice_line.providers import claude  # noqa: E402


class _Store:
    def __init__(self, sessions=None, writers=None, turn_states=None):
        self._sessions = {s.id: s for s in (sessions or ())}
        self._writers = dict(writers or {})
        self._turn_states = dict(turn_states or {})

    def available(self): return True
    def list(self, limit=400): return list(self._sessions.values())
    def find(self, sid): return self._sessions.get(sid)
    def writers(self, own=()): return dict(self._writers)
    def turn_state(self, sid): return self._turn_states.get(sid, (True, 100.0, "done"))


class InlineDelegationHardeningTests(unittest.TestCase):
    def test_agy_agent_md_disables_file_edits_and_schedule_and_tightens_timeout(self):
        self.assertLessEqual(agy.INLINE_CMD_TIMEOUT_S, 8.0)
        head = agy.AGENT_MD.split("---", 2)[1]
        self.assertNotIn("write_file", head)
        self.assertNotIn("edit_file", head)
        self.assertNotIn("schedule", head)
        self.assertIn("run_command", head)
        with tempfile.TemporaryDirectory() as td:
            ws = agy._prepare_workspace("c1", None, root=td, enable_bash=False)
            agent_txt = (ws / ".agents" / "agents" / "voice-talker" / "agent.md").read_text(encoding="utf-8")
            fm = agent_txt.split("---", 2)[1]
            self.assertNotIn("run_command", fm)

    def test_prompts_forbid_interactive_oauth_and_chained_inline_commands(self):
        v2 = (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text(encoding="utf-8").lower()
        v1 = (ROOT / "voice_line" / "prompts" / "orchestra.md").read_text(encoding="utf-8").lower()
        rule = TK.TURN_RULE.lower()
        agent = agy.AGENT_MD.lower()
        for label, doc in (("orchestra-v2.md", v2), ("orchestra.md", v1), ("TURN_RULE", rule), ("AGENT_MD", agent)):
            with self.subTest(doc=label):
                self.assertTrue(
                    any(k in doc for k in ("interactive", "oauth", "login")),
                    f"{label} should explicitly forbid interactive/OAuth/login commands inline",
                )

    def test_agy_parallel_tool_update_does_not_wipe_running_inline_cmd_timer(self):
        """Regression: earlier `else: self._inline_cmd_at = None` wiped out an active `run_command` timer whenever
        a parallel `read_session` update arrived, letting hung commands like `colab usage` block for 180 s."""
        with tempfile.TemporaryDirectory() as td:
            fake_agy = pathlib.Path(td) / "fake_agy.py"
            fake_agy.write_text(textwrap.dedent("""\
                #!/usr/bin/env python3
                import json, sys, time
                print(json.dumps({"event": "init", "conversation_id": "conv-par-1"}), flush=True)
                for line in sys.stdin:
                    print(json.dumps({
                        "event": "step_update",
                        "step_update": {
                            "step_index": 2,
                            "step_type": "tool",
                            "state": "RUNNING",
                            "tool_name": "run_command",
                            "tool_info": {"parameters": {"CommandLine": "~/.local/bin/colab usage"}},
                        },
                    }), flush=True)
                    # Parallel MCP tool finishes right after — must NOT clear step 2's timer!
                    print(json.dumps({
                        "event": "step_update",
                        "step_update": {
                            "step_index": 3,
                            "step_type": "tool",
                            "state": "DONE",
                            "tool_name": "call_mcp_tool",
                            "tool_info": {"parameters": {"ServerName": "sessions", "ToolName": "read_cards", "Arguments": {}}},
                        },
                    }), flush=True)
                    time.sleep(30)
            """), encoding="utf-8")
            fake_agy.chmod(0o755)

            said, ended = [], []
            done_ev = threading.Event()
            t = agy.AgyTalker(
                "gemini-4-hydrogen-medium", "prompt",
                on_sentence=said.append,
                on_turn_end=lambda sub: (ended.append(sub), done_ev.set()),
                workspace_root=td, binary=str(fake_agy), cleanup_conversation=False,
                inline_cmd_timeout_s=0.4,
            )
            t.start()
            try:
                t0 = time.monotonic()
                t.send("Grab the Colab link.")
                self.assertTrue(done_ev.wait(4.0), "parallel tool wiped the inline run_command watchdog!")
                self.assertLess(time.monotonic() - t0, 3.0)
                self.assertTrue(t.alive)
                self.assertEqual(ended[-1], "success")
                self.assertTrue(any("session" in s.lower() or "inline" in s.lower() for s in said), said)
            finally:
                t.stop()

    def test_agy_interactive_command_fast_cuts_before_full_timeout(self):
        """Interactive/blocking commands (`colab usage`, `gh auth login`, `ssh`, recursive `find`) cut even faster."""
        self.assertTrue(agy.is_slow_or_interactive_cmd("~/.local/bin/colab usage"))
        self.assertTrue(agy.is_slow_or_interactive_cmd("which colab || find ~/.local /opt/homebrew -name '*colab*'"))
        self.assertTrue(agy.is_slow_or_interactive_cmd("du -hd 1 ~"))
        self.assertTrue(agy.is_slow_or_interactive_cmd("pytest tests/"))
        self.assertFalse(agy.is_slow_or_interactive_cmd("git status -sb"))
        self.assertFalse(agy.is_slow_or_interactive_cmd("df -h /"))
        self.assertFalse(agy.is_slow_or_interactive_cmd("tail -n 20 /tmp/app.log"))

    def test_claude_fork_talker_interrupts_hung_inline_bash(self):
        """Claude ForkTalker also interrupts a stuck bare `Bash` call after `inline_cmd_timeout_s`."""
        with tempfile.TemporaryDirectory() as td:
            fake_claude = pathlib.Path(td) / "fake_claude.py"
            fake_claude.write_text(textwrap.dedent("""\
                #!/usr/bin/env python3
                import json, sys, threading
                print(json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}), flush=True)
                interrupted = threading.Event()
                def reader():
                    for ln in sys.stdin:
                        obj = json.loads(ln)
                        if obj.get("type") == "user":
                            print(json.dumps({
                                "type": "assistant",
                                "message": {"content": [{"type": "tool_use", "id": "b1", "name": "Bash",
                                                         "input": {"command": "~/.local/bin/colab usage"}}]},
                            }), flush=True)
                        elif obj.get("type") == "control_request" and (obj.get("request") or {}).get("subtype") == "interrupt":
                            interrupted.set()
                            print(json.dumps({"type": "result", "subtype": "interrupted", "num_turns": 1}), flush=True)
                reader()
            """), encoding="utf-8")
            fake_claude.chmod(0o755)

            said, ended = [], []
            done_ev = threading.Event()
            ft = claude.ForkTalker(
                [sys.executable, str(fake_claude)],
                on_sentence=said.append,
                on_turn_end=lambda sub: (ended.append(sub), done_ev.set()),
                inline_cmd_timeout_s=0.35,
            )
            ft.start()
            try:
                t0 = time.monotonic()
                ft.send("Run colab usage.")
                self.assertTrue(done_ev.wait(4.0), "Claude ForkTalker did not interrupt hung inline Bash")
                self.assertLess(time.monotonic() - t0, 3.0)
                self.assertTrue(ft.alive)
                self.assertEqual(ended[-1], "interrupted")
            finally:
                ft.stop()


class TerminalWindowCleanupTests(unittest.TestCase):
    def test_desk_tracks_mac_window_id_and_closes_terminal_window_on_close(self):
        calls = []
        state = {"created": False}

        def fake_run(argv, **kw):
            calls.append((list(argv), kw.get("input", "")))
            if argv[0] == "osascript":
                script = kw.get("input", "")
                if "do script cmd" in script:
                    return types.SimpleNamespace(returncode=0, stdout="9876\n", stderr="")
                if "close w saving no" in script:
                    return types.SimpleNamespace(returncode=0, stdout="1\n", stderr="")
                return types.SimpleNamespace(returncode=0, stdout="0\n", stderr="")
            if "new-session" in argv:
                state["created"] = True
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            if "has-session" in argv:
                return types.SimpleNamespace(returncode=0 if state["created"] else 1, stdout="", stderr="")
            if "list-clients" in argv:
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            if "kill-session" in argv:
                state["created"] = False
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        desk = DK.Desk(tmux="/opt/homebrew/bin/tmux", osascript="osascript", platform="darwin", run=fake_run)
        desk.open("agy", "abcd1234-5678", ["agy", "--conversation", "abcd1234-5678"], "/tmp", "a1 · Demo")
        self.assertEqual(desk._windows.get("vl-agy-abcd1234"), ("9876", "a1 · Demo"))

        ok = desk.close("agy", "abcd1234-5678")
        self.assertTrue(ok)
        # Must have killed tmux AND invoked osascript to close Terminal window 9876
        close_calls = [(argv, inp) for argv, inp in calls if argv[0] == "osascript" and "close w saving no" in inp]
        self.assertEqual(len(close_calls), 1, calls)
        self.assertIn("9876", close_calls[0][0])
        self.assertNotIn("vl-agy-abcd1234", desk._windows)

    def test_desk_rename_preserves_window_tracking_and_reap_dead_windows_runs_safely(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append((list(argv), kw.get("input", "")))
            if argv[0] == "osascript":
                return types.SimpleNamespace(returncode=0, stdout="2\n", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        desk = DK.Desk(tmux="/opt/homebrew/bin/tmux", osascript="osascript", platform="darwin", run=fake_run)
        desk._windows["vl-agy-new-1111"] = ("5555", "Antigravity · demo")
        self.assertTrue(desk.rename("vl-agy-new-1111", "agy", "9999aaaa-bbbb"))
        self.assertNotIn("vl-agy-new-1111", desk._windows)
        self.assertEqual(desk._windows.get("vl-agy-9999aaaa"), ("5555", "Antigravity · demo"))

        reaped = desk.reap_dead_windows()
        self.assertEqual(reaped, 2)
        reap_scripts = [inp for argv, inp in calls if argv[0] == "osascript" and "processes of t" in inp]
        self.assertEqual(len(reap_scripts), 1)
        self.assertIn("count of (processes of t)", reap_scripts[0])
        self.assertIn("close w saving no", reap_scripts[0])

    def test_desk_tick_closes_terminal_window_when_managed_session_quits(self):
        class _FakeDesk:
            def __init__(self):
                self.alive = set()
                self.closed_windows = []
            def ready(self): return True
            def has(self, cli, sid): return (cli, sid) in self.alive
            def close_window(self, cli, sid):
                self.closed_windows.append((cli, sid))
                return True
            def reap_dead_windows(self): return 0
            def list_sessions(self): return []

        with tempfile.TemporaryDirectory() as td:
            desk = _FakeDesk()
            updates = []
            o = O.Orchestrator(td, clis=("agy",), stores={"agy": _Store()}, desk=desk, on_update=updates.append)
            try:
                o.desked[("agy", "a-gone")] = 100.0
                o._desk_tick("agy", "a-gone")
                self.assertEqual(desk.closed_windows, [("agy", "a-gone")])
                self.assertNotIn(("agy", "a-gone"), o.desked)
            finally:
                o.close()

    def test_reap_desk_and_cleanup_sessions_close_finished_idle_windows_but_spare_active_and_waiting(self):
        class _FakeDesk:
            def __init__(self, sessions):
                self.sessions = dict(sessions)  # name -> activity_ts
                self.closed = []
                self.closed_names = []
                self.reaped_dead = 2
            def ready(self): return True
            def name(self, cli, sid): return DK.Desk.name(cli, sid)
            def has(self, cli, sid): return self.name(cli, sid) in self.sessions
            def has_name(self, name): return name in self.sessions
            def session_activity(self, cli, sid): return self.sessions.get(self.name(cli, sid))
            def list_sessions(self): return [(n, True, ts) for n, ts in self.sessions.items()]
            def close(self, cli, sid):
                n = self.name(cli, sid)
                self.sessions.pop(n, None)
                self.closed.append((cli, sid))
                return True
            def close_name(self, name):
                self.sessions.pop(name, None)
                self.closed_names.append(name)
                return True
            def reap_dead_windows(self):
                n, self.reaped_dead = self.reaped_dead, 0
                return n

        now = 1_700_005_000.0
        with tempfile.TemporaryDirectory() as td:
            # 1. Idle finished > 20 min ago -> MUST be auto-closed!
            s_old = S.Session("agy", "old11111-aaaa", title="Finished job", folder=td, last=now - 1300, ended=True)
            # 2. Recently finished 2 min ago -> spared by automatic 15-min reap, closed on include_idle=True!
            s_recent = S.Session("agy", "rec22222-bbbb", title="Recent done", folder=td, last=now - 120, ended=True)
            # 3. Currently running turn -> NEVER closed (even with include_idle=True)!
            s_run = S.Session("agy", "run33333-cccc", title="Active build", folder=td, last=now - 1500, ended=False)
            # 4. Waiting on caller permission prompt -> NEVER closed (even with include_idle=True)!
            s_wait = S.Session("agy", "wai44444-dddd", title="Needs OK", folder=td, last=now - 1500, ended=True)

            st = _Store(
                sessions=[s_old, s_recent, s_run, s_wait],
                turn_states={
                    s_old.id: (True, now - 1300, "done"),
                    s_recent.id: (True, now - 120, "done"),
                    s_run.id: (False, now - 1500, ""),
                    s_wait.id: (True, now - 1500, ""),
                },
            )
            desk = _FakeDesk({
                DK.Desk.name("agy", s_old.id): now - 1300,
                DK.Desk.name("agy", s_recent.id): now - 120,
                DK.Desk.name("agy", s_run.id): now - 1500,
                DK.Desk.name("agy", s_wait.id): now - 1500,
            })
            o = O.Orchestrator(
                td, clis=("agy",), stores={"agy": st}, desk=desk,
                clock=lambda: now, desk_idle_close_s=900.0,
            )
            o.waits_of = lambda cli, sid, **kw: [W.Wait("permission", "run cmd", now - 60, "t1")] if sid == s_wait.id else []
            o.desked = {
                ("agy", s_old.id): now - 1400,
                ("agy", s_recent.id): now - 200,
                ("agy", s_run.id): now - 1600,
                ("agy", s_wait.id): now - 1600,
            }
            try:
                # Automatic sweep (include_idle=False): closes dead windows + s_old ONLY
                res1 = o.call("cleanup_sessions", {})
                self.assertIn("cleanup_sessions", TS.TOOLS)
                self.assertEqual(desk.closed, [("agy", s_old.id)])
                self.assertIn("2", res1)  # 2 dead windows reaped
                self.assertIn("1", res1)  # 1 idle finished session closed
                self.assertIn(("agy", s_recent.id), o.desked)
                self.assertIn(("agy", s_run.id), o.desked)
                self.assertIn(("agy", s_wait.id), o.desked)

                # Explicit caller cleanup (include_idle=True): closes s_recent too, STILL spares s_run & s_wait!
                desk.closed.clear()
                res2 = o.call("cleanup_sessions", {"include_idle": True})
                self.assertEqual(desk.closed, [("agy", s_recent.id)])
                self.assertNotIn(("agy", s_recent.id), o.desked)
                self.assertIn(("agy", s_run.id), o.desked)
                self.assertIn(("agy", s_wait.id), o.desked)
                self.assertIn("2 active", res2.lower())
            finally:
                o.close()

    def test_config_exposes_desk_idle_close_min_default(self):
        self.assertGreater(CFG.settings().orchestra.desk_idle_close_min, 0)


if __name__ == "__main__":
    unittest.main()
