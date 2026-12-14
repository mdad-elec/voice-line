"""Tests for accurate per-CLI session controls (/goal, run_command, set_model, set_effort, set_permission)
and structural prevention of faking session controls in send_message prose.

Run: python3 -m unittest tests/test_session_controls.py
"""
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import guide as G  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import relay  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402
from voice_line.orchestra import tools_schema as TS  # noqa: E402


class _Store:
    def available(self): return True
    def list(self, limit=400): return []
    def find(self, sid): return None
    def writers(self, own=()): return {}
    def turn_state(self, sid): return (True, None)


class _FakeTyper:
    def __init__(self, how="tmux", ok=True, why=""):
        self.how = how
        self.ok = ok
        self.why = why
        self.typed = []

    def type(self, text, paste=True):
        self.typed.append((text, paste))
        return self.ok, self.why


class _InstalledAdapter:
    def __init__(self, real):
        self._real = real

    def __getattr__(self, k):
        return getattr(self._real, k)

    def installed(self):
        return True


class ControlFakingGuardTests(unittest.TestCase):
    def test_rejects_faked_goal_loop_and_slash_commands_in_send_message(self):
        bad = [
            "Take it over and run it yourself on a goal loop until you find the best strategy.",
            "Please go on a goal loop and fix every failing test.",
            "Enter goal mode and finish the migration.",
            "Put yourself in goal mode until all checks pass.",
            "/goal find the best taker strategy across crypto markets",
            "/compact keep only the deploy state",
            "/model opus",
            "/effort high",
        ]
        for text in bad:
            with self.subTest(text=text):
                err = relay.validate_send_not_faking_control(text)
                self.assertIsNotNone(err, f"expected refusal for: {text!r}")

    def test_allows_normal_messages_and_bug_reports_quoting_goal_loop(self):
        good = [
            "Check the failing test in tests/test_audio.py and fix it.",
            'When I told the voice line to put a session on a goal loop, it only wrote "go on a goal loop" in the message text.',
            "Focus on the stated goal across all crypto markets and report what survives stress tests.",
        ]
        for text in good:
            with self.subTest(text=text):
                self.assertIsNone(relay.validate_send_not_faking_control(text))


class GoalAndControlRoutingTests(unittest.TestCase):
    def _orch(self, td, clis=("claude", "agy", "codex", "opencode", "gemini"), caller_name="mdad"):
        adapters = {c: _InstalledAdapter(C.adapter(c)) for c in clis}
        stores = {c: _Store() for c in clis}
        events = []
        o = O.Orchestrator(
            pathlib.Path(td) / "state",
            clis=clis,
            adapters=adapters,
            stores=stores,
            on_event=events.append,
            caller_name=caller_name,
        )
        o.verify_s = 0.0
        return o, events

    def test_antigravity_goal_uses_native_slash_goal_in_typeable_terminal(self):
        with tempfile.TemporaryDirectory() as td:
            o, events = self._orch(td)
            typer = _FakeTyper("Terminal.app")
            writer = type("W", (), {"pid": 4242, "kind": "terminal", "status": "idle", "how": "process"})()
            o._writers = lambda cli: {"a-1": writer} if cli == "agy" else {}
            o.typer = lambda pid: typer if pid == 4242 else None

            res = o.t_run_command("agy:a-1", "goal", "find the best profitable taker strategy")
            self.assertIn("native Antigravity /goal mode", res)
            self.assertEqual(typer.typed, [("/goal find the best profitable taker strategy", False)])
            self.assertEqual(events, ["sent"])
            self.assertNotIn(("agy", "a-1"), o.goals)

    def test_antigravity_goal_refuses_plainly_when_terminal_is_not_typeable(self):
        with tempfile.TemporaryDirectory() as td:
            o, events = self._orch(td)
            writer = type("W", (), {"pid": 4242, "kind": "app", "status": "idle", "how": "process"})()
            o._writers = lambda cli: {"a-1": writer} if cli == "agy" else {}
            o.typer = lambda pid: None

            res = o.t_run_command("agy:a-1", "goal", "find the best taker strategy")
            self.assertIn("cannot type into", res)
            self.assertIn("could not put", res)
            self.assertEqual(events, [])
            self.assertNotIn(("agy", "a-1"), o.goals)

    def test_antigravity_goal_uses_honest_orchestrator_loop_only_when_headless(self):
        with tempfile.TemporaryDirectory() as td:
            o, _ = self._orch(td)
            o._writers = lambda cli: {}
            sent = []
            o._go_in = lambda cli, sid, text, mode="queue": sent.append((cli, sid, text)) or "sent"

            res = o.t_run_command("agy:a-1", "goal", "verify all tests pass")
            self.assertIn("orchestrator-managed goal loop", res)
            self.assertIn(("agy", "a-1"), o.goals)
            self.assertEqual(len(sent), 1)

    def test_opencode_and_gemini_refuse_goal_plainly(self):
        with tempfile.TemporaryDirectory() as td:
            o, events = self._orch(td)
            for ref, label in (("opencode:o-1", "OpenCode"), ("gemini:g-1", "Gemini CLI")):
                res = o.t_run_command(ref, "goal", "finish the task")
                self.assertIn(f"{label} has no /goal", res)
            self.assertEqual(events, [])

    def test_goal_command_enforces_first_person_no_caller_name(self):
        with tempfile.TemporaryDirectory() as td:
            o, _ = self._orch(td, caller_name="mdad")
            with self.assertRaises(LookupError):
                o.t_run_command("agy:a-1", "goal", "From mdad (voice): finish the task")

    def test_send_message_refuses_faked_goal_loop_via_call(self):
        with tempfile.TemporaryDirectory() as td:
            o, events = self._orch(td)
            res = o.call("send_message", {
                "session": "agy:a-1",
                "text": "Take ownership of the server work and run it yourself on a goal loop until profitable.",
            })
            self.assertIn("Refused", res)
            self.assertIn("run_command", res)
            self.assertEqual(events, [])

    def test_gemini_set_effort_refused_and_guide_reports_not_supported(self):
        with tempfile.TemporaryDirectory() as td:
            o, _ = self._orch(td)
            with self.assertRaises(LookupError) as ctx:
                o.t_set_effort("gemini:g-1", "high")
            self.assertIn("does not support setting reasoning effort", str(ctx.exception))
            g = G.guide(o.adapters)
            self.assertIn("Gemini CLI", g)
            self.assertIn("Effort: not supported", g)

    def test_set_model_and_effort_type_real_commands_on_live_claude_and_agy_terminals(self):
        with tempfile.TemporaryDirectory() as td:
            o, events = self._orch(td)
            typer = _FakeTyper("tmux")
            w_claude = type("W", (), {"pid": 1001, "kind": "terminal", "status": "idle", "how": "registry"})()
            w_agy = type("W", (), {"pid": 1002, "kind": "terminal", "status": "idle", "how": "process"})()
            o._writers = lambda cli: {"c-1": w_claude} if cli == "claude" else ({"a-1": w_agy} if cli == "agy" else {})
            o.typer = lambda pid: typer if pid in (1001, 1002) else None

            r1 = o.t_set_model("claude:c-1", "opus")
            r2 = o.t_set_effort("agy:a-1", "high")
            self.assertIn("ran /model opus in its terminal", r1)
            self.assertIn("ran /effort high in its terminal", r2)
            self.assertEqual(typer.typed, [("/model opus", True), ("/effort high", False)])
            self.assertEqual(len(events), 2)

    def test_set_permission_and_codex_model_report_honestly_on_open_terminals(self):
        with tempfile.TemporaryDirectory() as td:
            o, _ = self._orch(td)
            w_claude = type("W", (), {"pid": 1001, "kind": "terminal", "status": "idle", "how": "registry"})()
            w_codex = type("W", (), {"pid": 1003, "kind": "terminal", "status": "idle", "how": "process"})()
            o._writers = lambda cli: {"c-1": w_claude} if cli == "claude" else ({"x-1": w_codex} if cli == "codex" else {})
            o.typer = lambda pid: None

            r_perm = o.t_set_permission("claude:c-1", "bypassPermissions")
            self.assertIn("already open", r_perm)
            self.assertIn("cannot be changed remotely", r_perm)

            r_codex = o.t_set_model("codex:x-1", "gpt-5")
            self.assertIn("already open", r_codex)
            self.assertIn("cannot be changed remotely", r_codex)

            # Truly idle session still reports "from its next turn"
            r_idle = o.t_set_model("claude:idle-1", "sonnet")
            self.assertIn("from its next turn", r_idle)

    def test_prompt_and_schemas_cover_real_session_controls(self):
        v2 = (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text()
        for tool in ("run_command", "set_model", "set_effort", "set_permission", "stop_session", "fork_session", "press_keys"):
            self.assertIn(tool, v2, f"orchestra-v2.md missing {tool}")
        self.assertIn("/goal", v2)
        self.assertIn("goal", TS.TOOLS["run_command"]["description"])
        self.assertIn("run_command", TS.TOOLS["send_message"]["description"])
        self.assertIn("run_command", T.TURN_RULE)
        for cmd in ("goal", "plan", "boost", "grill-me", "model", "effort", "rewind", "rename", "clear"):
            self.assertIn(cmd, G.COMMANDS["agy"])


if __name__ == "__main__":
    unittest.main()
