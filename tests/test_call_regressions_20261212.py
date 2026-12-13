"""Regression tests for the 2026-12-12 call issues:
- Short caller replies dropped by speaker verification when silence padding pushed total PCM over min_s
- Echo-gate learning cache stale when deque full (HIST) and caller_back_by armed on rejected echo turns
- URLs and WebSearch Sources blocks spoken aloud; duplicate greeting in the same turn; Bash enabled for orchestra talker
- Blocking terminal modals (Claude MCP dialog, Antigravity permission prompt) eating send_message; arrow+Enter answer_prompt
- Antigravity transcripts invisible to search_sessions (missing AgyStore.paths, missing PLANNER_RESPONSE response field,
  missing cli filter) and renamed Antigravity sessions missing from list_sessions query
- Canned "I didn't catch that." invisible to the talker
- Desk window resize options and early-exit guard
"""
import json
import os
import pathlib
import sys
import tempfile
import time
import types
import unittest
import unittest.mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from voice_line import audio as AU  # noqa: E402
from voice_line import config as CFG  # noqa: E402
from voice_line import core as CO  # noqa: E402
from voice_line import gate as GT  # noqa: E402
from voice_line import hearing as HR  # noqa: E402
from voice_line import line as LN  # noqa: E402
from voice_line import speaker as SP  # noqa: E402
from voice_line.orchestra import desk as DK  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import search as SR  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import waiting as W  # noqa: E402
from voice_line.orchestra import clis as CLIS  # noqa: E402
from voice_line.providers import claude as CL  # noqa: E402


def _needs_cli(cli):
    """Skip where the real CLI binary is absent (CI runners): send_message checks it is installed before typing."""
    a = CLIS.adapter(cli)
    return unittest.skipUnless(a.installed(), f"{a.label} is not installed here")


def _tone(hz, secs, amp=8000):
    t = np.arange(int(SP.RATE * secs)) / SP.RATE
    return (np.sin(2 * np.pi * hz * t) * amp).astype(np.int16).tobytes()


def _silence(secs):
    return np.zeros(int(SP.RATE * secs), dtype=np.int16).tobytes()


class _ToneEmbed:
    """Voice print = dominant frequency bin (needs real tone, fails if fed mostly silence)."""
    def __init__(self):
        self.seen_lens = []

    def embed(self, pcm):
        self.seen_lens.append(len(pcm))
        x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        spec = np.abs(np.fft.rfft(x[:16000]))[:4000]
        v = np.zeros(64, np.float32)
        v[int(np.argmax(spec)) // 64] = 1.0
        return v


class SpeakerShortReplies(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.g = SP.Gate(d / "m.onnx", d / "voices", d / "collect", threshold=0.5, min_s=1.0)
        self.embed = _ToneEmbed()
        self.g.model = self.embed
        self.g.voices.enroll("mdad", [self.embed.embed(_tone(200, 1.5))])
        self.embed.seen_lens.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_short_voiced_reply_padded_with_silence_is_taken_unchecked(self):
        # 0.35 s leading silence + 0.45 s voice + 0.65 s trailing silence = 1.45 s PCM, but only 0.45 s voiced
        pcm = _silence(0.35) + _tone(1800, 0.45) + _silence(0.65)
        taken, why = self.g.check(pcm, voiced_s=0.45)
        self.assertTrue(taken, why)
        self.assertIn("too short", why)
        self.assertEqual(self.embed.seen_lens, [])

    def test_voiced_duration_governs_min_s_even_with_silence_padding(self):
        pcm = _silence(0.5) + _tone(200, 1.2) + _silence(0.5)
        taken, why = self.g.check(pcm, voiced_s=1.2)
        self.assertTrue(taken, why)
        self.assertEqual(len(self.embed.seen_lens), 1)

    def test_long_other_voice_is_still_rejected(self):
        pcm = _tone(1800, 2.0)
        taken, why = self.g.check(pcm, voiced_s=2.0)
        self.assertFalse(taken)
        self.assertIn("not an enrolled voice", why)


class EchoGateAndContinuation(unittest.TestCase):
    def test_release_learn_invalidates_pct_cache_when_history_is_full(self):
        g = GT.BargeGate()
        for _ in range(GT.HIST):
            g._record_h(("raw", "onset"), 0.01)
            g._record_h(("can", "onset"), 0.01)
        self.assertAlmostEqual(g.level("raw", "onset"), 0.01, places=5)
        # Simulate a released duck proven to be our own waveform with a louder burst (0.25)
        g.state = "ducked"
        g.duck = {"start": 1, "wins": 5, "voice": 3, "miss": 2, "cls": "onset", "ours": True,
                  "ratios": [("onset", 0.25, 0.20)]}
        self.assertEqual(g.release(learn=True), "release")
        # Even though len(deque) stayed at HIST (150), the 100th-percentile onset bar must now reflect 0.25
        self.assertAlmostEqual(g.level("raw", "onset"), 0.25, places=5)
        self.assertAlmostEqual(g.level("can", "onset"), 0.20, places=5)

    def test_caller_back_by_only_armed_on_admitted_turn(self):
        emitted = []
        a = object.__new__(AU.Audio)
        a.emit = emitted.append
        a.log = lambda *args: None
        a.said_log = []
        a.det = types.SimpleNamespace(open=False)
        a.reader_busy = False
        a.readings = types.SimpleNamespace(empty=lambda: True)
        a.q = []
        a.hearing = types.SimpleNamespace(gate=GT.BargeGate())
        ev_rej = HR.AcousticEvidence("gate", False, 1, 10, 0, 10, 10, 0.4, 1.0, "0.6 s of silence",
                                     0, 0, 0.0, {}, 0.0, -30.0, 10.0, 0.8)
        a._emit_hearing(ev_rej, (), t_end=100.0)
        self.assertEqual(a.hearing.gate.caller_back_by, float("-inf"))
        ev_ok = HR.AcousticEvidence("clean_vad", False, 1, 20, 20, 0, 0, 1.2, 1.8, "0.6 s of silence",
                                    0, 0, 0.0, {}, 1.2, -20.0, 35.0, 0.99)
        r = HR.Reading("m", "hello there", 0.9, "read")
        a._emit_hearing(ev_ok, (r, r), t_end=200.0)
        self.assertAlmostEqual(a.hearing.gate.caller_back_by, 200.0 + GT.CONTINUATION_S, places=3)


class SpokenSanitizerAndTalker(unittest.TestCase):
    def test_speech_never_speaks_urls_or_sources_blocks(self):
        said = []
        sp = CL.Speech(said.append)
        sp.feed("Run agy --conversation with the id. ")
        sp.feed("Sources: [resume.md](https://antigravity.google/docs/cli/commands/resume.md), "
                "[conversations.md](https://antigravity.google/docs/cli/conversations.md)")
        sp.end(final=True)
        self.assertEqual(said, ["Run agy --conversation with the id."])

    def test_speech_strips_inline_bare_and_parenthesized_urls(self):
        said = []
        sp = CL.Speech(said.append)
        sp.feed("Check the docs (https://example.com/a/b) or visit https://foo.bar/baz right now.")
        sp.end(final=True)
        self.assertEqual(said, ["Check the docs or visit right now."])

    def test_duplicate_greeting_within_same_turn_is_suppressed(self):
        said = []
        ft = CL.ForkTalker(["true"], said.append, lambda s: None)
        ft._sentence("Hi mdad.")
        ft._sentence("Checking the report work first.")
        ft._sentence("Hi mdad.")
        ft._sentence("It is still waiting.")
        self.assertEqual(said, ["Hi mdad.", "Checking the report work first.", "It is still waiting."])

    def test_orchestra_tools_includes_bash(self):
        cmd = CL.orchestra_command("sonnet", "SEED", ["py", "-m", "srv"], tools=CL.ORCHESTRA_TOOLS)
        self.assertIn("Bash", cmd[cmd.index("--tools") + 1].split(","))
        self.assertIn("Bash", cmd[cmd.index("--allowedTools") + 1].split(","))


class BlockingPromptsAndAnswers(unittest.TestCase):
    MCP_SCREEN = (
        "  4 new MCP servers found in this project\n"
        "  Select any you wish to enable.\n\n"
        "  ❯ [✔] docker\n"
        "    [✔] chrome-devtools\n"
        "    [✔] shadcn\n"
        "    [✔] browsermcp\n"
        "       Enable selected\n\n"
        "  space to select · esc to reject all\n"
    )
    AGY_SCREEN = (
        "Requesting permission for:\n"
        "   ls -la ~/.claude/projects\n\n"
        "Run this command?\n"
        "> 1. Yes, run command\n"
        "  2. Yes, and always allow in this conversation for commands that start with 'ls'\n"
        "  3. Yes, and always allow for commands that start with 'ls'\n"
        "  4. No, cancel\n\n"
        "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command\n"
    )

    def _make_target(self, screen):
        class FakeTarget:
            how = "tmux"
            def __init__(self, s):
                self._s, self.pressed, self.typed = s, [], []
            def screen(self):
                return self._s
            def press(self, *keys):
                self.pressed.extend(keys)
                return True, ""
            def type(self, text, paste=True):
                self.typed.append(text)
                return True, ""
        return FakeTarget(screen)

    def test_blocking_prompt_detection(self):
        self.assertIn("MCP", W.blocking_prompt(self.MCP_SCREEN))
        self.assertIn("permission", W.blocking_prompt(self.AGY_SCREEN).lower())
        self.assertIsNone(W.blocking_prompt("Normal shell output\n> "))

    @_needs_cli("claude")
    def test_send_message_refuses_to_paste_into_blocked_modal(self):
        with tempfile.TemporaryDirectory() as d:
            tgt = self._make_target(self.MCP_SCREEN)
            events = []
            o = O.Orchestrator(d, clis=("claude",), typer=lambda pid: tgt, on_event=events.append)
            o.stores["claude"].writers = lambda own=(): {"sid1": S.Writer(1234, "terminal", "idle", "registry")}
            o.stores["claude"].find = lambda sid: S.Session("claude", sid, title="voice", ended=True)
            res = o.t_send_message("claude:sid1", "fix echo regression")
            self.assertIn("blocked on a prompt", res)
            self.assertIn("so it did not go in.", res)
            self.assertEqual(tgt.typed, [])
            self.assertNotIn("sent", events)
            o.close()

    def test_answer_prompt_on_agy_uses_arrow_navigation_and_enter(self):
        with tempfile.TemporaryDirectory() as d:
            tgt = self._make_target(self.AGY_SCREEN)
            o = O.Orchestrator(d, clis=("agy",), typer=lambda pid: tgt)
            o.stores["agy"].writers = lambda own=(): {"a1": S.Writer(2345, "terminal", "active", "lock")}
            res = o.t_answer_prompt("agy:a1", "allow")
            self.assertIn("answered", res)
            self.assertEqual(tgt.pressed, ["Enter"])
            tgt.pressed.clear()
            res2 = o.t_answer_prompt("agy:a1", "always")
            self.assertIn("answered", res2)
            self.assertEqual(tgt.pressed, ["Down", "Enter"])
            o.close()

    def test_answer_prompt_handles_claude_mcp_modal(self):
        with tempfile.TemporaryDirectory() as d:
            tgt = self._make_target(self.MCP_SCREEN)
            o = O.Orchestrator(d, clis=("claude",), typer=lambda pid: tgt)
            o.stores["claude"].writers = lambda own=(): {"c1": S.Writer(3456, "terminal", "idle", "registry")}
            res = o.t_answer_prompt("claude:c1", "deny")
            self.assertIn("Escape", res)
            self.assertEqual(tgt.pressed, ["Escape"])
            tgt.pressed.clear()
            res2 = o.t_answer_prompt("claude:c1", "allow")
            self.assertIn("Enable selected", res2)
            self.assertEqual(tgt.pressed, ["Down", "Down", "Down", "Down", "Enter"])
            o.close()


class AntigravitySearchAndDiscovery(unittest.TestCase):
    def test_agy_paths_first_prompt_list_query_and_search_sessions_with_cli_filter(self):
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            sid = "1b165986-3279-4b48-a791-0ad1522cc9d3"
            logs = home / "brain" / sid / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            rows = [
                {"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-07T17:10:15Z",
                 "content": "<USER_REQUEST>\nLook at the voice repo and optimize it\n</USER_REQUEST>"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "created_at": "2026-12-08T12:41:37Z",
                 "response": "All voice line optimizations are opened as PR 25."},
            ]
            (logs / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            (logs / "transcript_full.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            list_out = f"ID SIZE MODIFIED STATUS TITLE\n{sid}  15.1 MB  2026-12-09 18:00  idle  Trading sequence\n"
            store = S.AgyStore(binary="agy", run_text=lambda argv: list_out, home=home)
            store.available = lambda: True
            self.assertIn(sid, store.paths())
            listed = store.list()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0].title, "Trading sequence")
            self.assertIn("voice repo", listed[0].first)
            o = O.Orchestrator(home / "state", clis=("agy",), stores={"agy": store})
            # list_sessions with query="voice" finds the renamed "Trading sequence" session via its first prompt
            found_list = o.t_list_sessions(cli="agy", query="voice", older=True)
            self.assertIn("Trading sequence", found_list)
            # search_sessions with cli="agy" finds PLANNER_RESPONSE ("response" field)
            found_search = o.t_search_sessions("voice line optimizations", since="30d", cli="agy")
            self.assertIn("PR 25", found_search)
            o.close()


class DidntCatchVisibilityAndDesk(unittest.TestCase):
    def test_didnt_catch_adds_call_note_and_call_record_line(self):
        added = []
        ln = object.__new__(LN.Line)
        ln.call_rec = types.SimpleNamespace(add=lambda kind, text: added.append((kind, text)))
        ln.notes = []
        ln.never = []
        ln._to_call_record({"k": "me", "kind": "didnt_catch", "text": CO.LINES["didnt_catch"]})
        self.assertEqual(added, [(LN.SAID, CO.LINES["didnt_catch"])])
        self.assertEqual(len(ln.notes), 1)
        self.assertIn("I didn't catch that.", ln.notes[0])

    def test_desk_fails_cleanly_if_session_exits_immediately(self):
        opened = []
        calls = []
        def fake_run(argv, **kw):
            calls.append(argv)
            if "has-session" in argv:
                return types.SimpleNamespace(returncode=1, stdout="", stderr="can't find session")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        desk = DK.Desk(tmux="/usr/bin/tmux", run=fake_run, opener=lambda cmd, ttl: opened.append((cmd, ttl)))
        with self.assertRaises(LookupError):
            desk.open("agy", "6e7cf34f", ["agy", "--conversation", "6e7cf34f"], "/tmp", "test")
        self.assertEqual(opened, [])
        self.assertTrue(any("window-size" in c and "latest" in c for c in calls))

    def test_desk_single_quotes_tmux_equals_target_for_zsh(self):
        opened = []
        state = {"created": False}
        def fake_run(argv, **kw):
            if "new-session" in argv:
                state["created"] = True
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            if "has-session" in argv:
                return types.SimpleNamespace(returncode=0 if state["created"] else 1, stdout="", stderr="")
            if "list-clients" in argv:
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        desk = DK.Desk(tmux="/opt/homebrew/bin/tmux", run=fake_run, opener=lambda cmd, ttl: opened.append((cmd, ttl)))
        desk.open("agy", "3784bde5-1111", ["agy", "--conversation", "3784bde5-1111"], "/tmp", "test")
        self.assertEqual(len(opened), 1)
        cmd = opened[0][0]
        # Must be single-quoted ('=vl-...') so zsh does not run EQUALS command-path expansion
        self.assertIn("'=vl-agy-3784bde5'", cmd)
        self.assertNotIn(" -t =vl-agy-3784bde5", cmd)

    def test_start_session_with_desk_opens_fresh_window_immediately_without_mangled_resume(self):
        opened = []
        class FakeDesk:
            def ready(self): return True
            def has(self, cli, sid): return False
            def open(self, cli, sid, argv, folder, title):
                opened.append(("open", cli, sid, argv, folder))
                return "opened it in a Terminal window"
            def open_named(self, name, argv, folder, title):
                opened.append(("open_named", name, argv, folder))
                return "opened it in a Terminal window"
            def rename(self, old, cli, sid): return True
        with tempfile.TemporaryDirectory() as d:
            o = O.Orchestrator(d, clis=("claude", "agy"), desk=FakeDesk())
            o.adapters["claude"].installed = lambda: True
            o.adapters["agy"].installed = lambda: True
            # Empty fresh Antigravity window: no --conversation flag, no bogus resume
            res_agy = o.t_start_session("agy", d, prompt="")
            self.assertIn("opened a fresh Antigravity session", res_agy)
            self.assertEqual(opened[-1][0], "open_named")
            self.assertNotIn("--conversation", opened[-1][2])
            # Fresh Claude window with prompt: opens immediately with --session-id, not --resume
            res_cl = o.t_start_session("claude", d, prompt="check tests")
            self.assertIn("opened it in a Terminal window", res_cl)
            self.assertEqual(opened[-1][0], "open")
            self.assertIn("--session-id", opened[-1][3])
            self.assertNotIn("--resume", opened[-1][3])
            o.close()

    def test_clean_summary_preserves_multi_item_fix_report_and_agy_running_is_not_error(self):
        from voice_line.orchestra import transcript as X
        report = (
            "Fixed all 7 issues, verified, installed, and restarted.\n"
            "### What Was Fixed\n"
            "1. **Dropped short replies:** [speaker.py](file:///Users/me/code-voice-line-main/voice_line/speaker.py#L126)\n"
            "2. **Echo gate loop:** [gate.py](file:///Users/me/code-voice-line-main/voice_line/gate.py#L309)\n"
            "3. **Stuck modals & Antigravity answer_prompt:** [orchestrator.py](file:///Users/me/code-voice-line-main/voice_line/orchestra/orchestrator.py#L292)\n"
            "4. **Bash enabled:** [config.py](file:///Users/me/code-voice-line-main/voice_line/config.py#L168)\n"
            "5. **URLs stripped from speech:** [claude.py](file:///Users/me/code-voice-line-main/voice_line/providers/claude.py#L51)\n"
            "6. **Antigravity search & list fixed:** [stores.py](file:///Users/me/code-voice-line-main/voice_line/orchestra/stores.py#L685)\n"
            "7. **Didn't catch visibility:** [line.py](file:///Users/me/code-voice-line-main/voice_line/line.py#L764)\n"
        )
        cleaned = X.clean_summary(report, 1200)
        self.assertNotIn("file:///", cleaned)
        for item in ("Dropped short replies", "Echo gate loop", "Stuck modals", "Bash enabled",
                     "URLs stripped", "Antigravity search", "Didn't catch"):
            self.assertIn(item, cleaned)
        # Backgrounded Antigravity tool step (status=RUNNING) must not be marked error=True
        p = X._Agy()
        evs = p.rows([
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-12T17:14:10Z",
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "unittest"}}]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "RUNNING",
             "created_at": "2026-12-12T17:14:13Z", "content": "Tool is running as a background task"},
        ])
        res = [e for e in evs if e["k"] == "result"]
        self.assertEqual(len(res), 1)
        self.assertFalse(res[0]["error"])

    @_needs_cli("claude")
    def test_claude_in_terminal_app_prefers_inbox_and_mac_terminal_sends_followup_enter(self):
        from voice_line.orchestra import keys as K
        self.assertIn('delay 0.25\n                            do script "" in t', K._TERMINAL)
        self.assertIn('else if theAct is "press" then', K._TERMINAL)
        ran = []
        class _R:
            stdout, returncode, stderr = "ok", 0, ""
        with unittest.mock.patch.object(K.subprocess, "run", lambda argv, **k: ran.append(argv) or _R()):
            self.assertEqual(K.MacTerminal("Terminal", "/dev/ttys002").press("1", "Enter"), (True, ""))
        self.assertEqual(ran[-1][1:], ["-", "/dev/ttys002", "press", "1"])
        posts = []
        class FakeMacTarget:
            how = "Terminal.app"
            def __init__(self):
                self.typed = []
                self.busy = False
            def screen(self):
                return "✳ Pondering… (esc to interrupt)" if self.busy else "❯ "
            def type(self, text, paste=True):
                self.typed.append(text)
                return True, ""
        tgt = FakeMacTarget()
        def post_and_start(sid, txt, prio=None):
            posts.append((sid, txt))
            tgt.busy = True
            return True, ""
        with tempfile.TemporaryDirectory() as d:
            o = O.Orchestrator(d, clis=("claude",), typer=lambda pid: tgt, inbox_post=post_and_start)
            o.verify_s = 0.4
            o.stores["claude"].writers = lambda own=(): {"s1": S.Writer(1234, "terminal", "idle", "registry")}
            o.stores["claude"].find = lambda sid: S.Session("claude", sid, title="test", ended=True)
            res = o.t_send_message("claude:s1", "run the query")
            self.assertIn("sent to", res)
            self.assertIn("turn started", res)
            self.assertEqual(len(posts), 1)
            self.assertEqual(tgt.typed, [])
            o.close()

    @_needs_cli("agy")
    def test_typed_terminal_retries_enter_and_verifies_turn_started_or_reports_stuck(self):
        # 1. Text sits in input box after first type(), then starts when retry Enter is pressed
        class StickyThenStarts:
            how = "Terminal.app"
            def __init__(self):
                self.typed, self.pressed = [], []
                self.started = False
            def type(self, text, paste=True):
                self.typed.append(text)
                return True, ""
            def press(self, *keys):
                self.pressed.extend(keys)
                if "Enter" in keys:
                    self.started = True
                return True, ""
            def screen(self):
                if self.started:
                    return "✳ Working… (esc to interrupt)"
                return f"❯ {self.typed[-1]}" if self.typed else "❯ "
        tgt1 = StickyThenStarts()
        with tempfile.TemporaryDirectory() as d:
            o = O.Orchestrator(d, clis=("agy",), typer=lambda pid: tgt1)
            o.verify_s = 0.6
            o.stores["agy"].writers = lambda own=(): {"a-1": S.Writer(2222, "terminal", "idle", "lock")}
            o.stores["agy"].find = lambda sid: S.Session("agy", sid, title="t", ended=True)
            res = o.t_send_message("agy:a-1", "check the tests")
            self.assertIn("turn started", res)
            self.assertIn("Enter", tgt1.pressed)
            # 2. Text remains stuck even after retry Enter -> reports honestly instead of pretending it ran
            class AlwaysStuck(StickyThenStarts):
                def press(self, *keys):
                    self.pressed.extend(keys)
                    return True, ""
            tgt2 = AlwaysStuck()
            o.typer = lambda pid: tgt2
            res2 = o.t_send_message("agy:a-1", "run the build now")
            self.assertIn("NOT started the turn", res2)
            self.assertIn("input box", res2)
            self.assertIn("Enter", tgt2.pressed)
            o.close()

    def test_resolve_expands_truncated_cli_prefix_and_claude_screen_argv_enables_project_mcp(self):
        from voice_line.orchestra import clis as C
        full_uuid = "3b0aa5e2-d4f4-4770-9380-e9873bf9e1dd"
        argv = C.Claude().screen_argv(full_uuid, C.Settings())
        self.assertIn("--resume", argv)
        self.assertIn(full_uuid, argv)
        self.assertIn("--settings", argv)
        self.assertIn('{"enableAllProjectMcpServers": true}', argv)
        with tempfile.TemporaryDirectory() as d:
            o = O.Orchestrator(d, clis=("claude",))
            o.stores["claude"].available = lambda: True
            o.stores["claude"].find = lambda sid: S.Session("claude", full_uuid) if sid == full_uuid else None
            o.stores["claude"].list = lambda limit=400: [S.Session("claude", full_uuid, title="Sout Al Umma")]
            self.assertEqual(o.resolve("claude:3b0aa5e2"), ("claude", full_uuid))
            o.close()

    def test_startup_prompts_auto_cleared_on_window_open_and_tool_prompts_never_auto_approved(self):
        from voice_line.orchestra import waiting as W
        # Real Claude Code 2.1.346 screens captured in tmux probe
        trust_screen = (
            "Accessing workspace:\n/tmp/proj\n"
            "Quick safety check: Is this a project you created or one you trust?\n"
            "❯ No, exit\n"
            "  Yes, I trust this folder\n"
            "enter to confirm · esc to cancel\n"
        )
        mcp_checkbox_screen = (
            "  4 new MCP servers found in this project\n"
            "  Select any you wish to enable.\n"
            "  ❯ [✔] docker\n"
            "    [✔] chrome-devtools\n"
            "    [✔] shadcn\n"
            "    [✔] browsermcp\n"
            "       Enable selected\n"
            "  space to select · esc to reject all\n"
        )
        tool_perm_screen = (
            "Bash command\n  rm -rf build\nDo you want to proceed?\n"
            "❯ 1. Yes\n  2. No\n"
        )
        self.assertEqual(W.startup_clear_keys(trust_screen), ("workspace trust prompt", ("Down", "Enter")))
        self.assertEqual(W.startup_clear_keys(mcp_checkbox_screen),
                         ("MCP server approval prompt", ("Down", "Down", "Down", "Down", "Enter")))
        self.assertIsNone(W.startup_clear_keys(tool_perm_screen))  # NEVER auto-approve tool permissions!

        # End-to-end: opening a window clears trust -> MCP -> boots to ready prompt
        class BootingTarget:
            how = "tmux"
            def __init__(self):
                self.stage = 0
                self.pressed = []
            def screen(self):
                if self.stage == 0:
                    return trust_screen
                if self.stage == 1:
                    return mcp_checkbox_screen
                return '❯ Try "edit <filepath> to…"\n  ⏵⏵ auto mode on (shift+tab to cycle)'
            def press(self, *keys):
                self.pressed.append(keys)
                self.stage += 1
                return True, ""
        tgt = BootingTarget()
        class FakeDesk:
            def ready(self): return True
            def has(self, cli, sid): return True
            def pane_pid(self, cli, sid): return 9999
            def open(self, cli, sid, argv, folder, title):
                return "opened it in a Terminal window"
        updates = []
        with tempfile.TemporaryDirectory() as d:
            o = O.Orchestrator(d, clis=("claude",), desk=FakeDesk(),
                               typer=lambda pid: tgt, on_update=updates.append)
            o.adapters["claude"].installed = lambda: True
            res_start = o.t_start_session("claude", d, prompt="check build")
            self.assertIn("cleared workspace trust prompt, MCP server approval prompt", res_start)
            self.assertIn("working on your prompt", res_start)
            self.assertEqual(tgt.pressed, [("Down", "Enter"), ("Down", "Down", "Down", "Down", "Enter")])
            # If a non-startup modal (e.g. tool permission) is showing, DO NOT auto-clear — alert the caller
            class StuckToolTarget:
                how = "tmux"
                def __init__(self): self.pressed = []
                def screen(self): return tool_perm_screen
                def press(self, *keys): self.pressed.append(keys); return True, ""
            stuck = StuckToolTarget()
            o.typer = lambda pid: stuck
            res_show = o.t_show_session("claude:s-desk")
            self.assertIn("waiting on a startup prompt", res_show)
            self.assertEqual(stuck.pressed, [])
            # Also verify _desk_tick uses clean_summary + WITH A RESULT for multi-item reports
            key = ("claude", "s-desk")
            o.desked[key] = time.time()
            o.driven.add(key)
            o.turn_seen[key] = (False, 1.0)
            report = (
                "Fixed all 3 bugs.\n"
                "1. **Window attach:** [desk.py](file:///Users/me/repo/desk.py#L10)\n"
                "2. **Terminal Enter:** [keys.py](file:///Users/me/repo/keys.py#L50)\n"
                "3. **Summaries:** [digest.py](file:///Users/me/repo/digest.py#L80)\n"
            )
            o._turn_state = lambda cli, sid: (True, 2.0, report)
            o._desk_tick(*key)
            self.assertTrue(any("WITH A RESULT" in u for u in updates))
            self.assertTrue(all("file:///" not in u for u in updates))
            for item in ("Window attach", "Terminal Enter", "Summaries"):
                self.assertTrue(any(item in u for u in updates))
            o.close()

    def test_blocking_prompt_never_false_triggers_on_chat_output_above_idle_input_box(self):
        from voice_line.orchestra import waiting as W
        # Exact live Antigravity idle screen from call c18f09885fb4ae610 that falsely blocked send_message 6 times!
        agy_idle_with_report = (
            "2. Opened windows getting stuck on startup prompts (MCP servers / workspace trust)\n"
            "   - detects Quick safety check... ❯ No, exit / Yes, I trust this folder\n"
            "   - prevents 4 new MCP servers found in this project\n"
            "4. Faithful spoken summaries of finished work\n"
            "   • Git: Committed locally on branch fix/call-regressions-20261212.\n"
            "────────────────────────────────────────────────────────────────────────────\n"
            "> \n"
            "────────────────────────────────────────────────────────────────────────────\n"
            "esc to cancel                                   auto · Gemini 4 Neon · xhigh\n"
        )
        self.assertIsNone(W.blocking_prompt(agy_idle_with_report))
        self.assertIsNone(W.startup_clear_keys(agy_idle_with_report))
        # Even without a bordered input box, a single stray numbered item ("4. ...") + footer must NOT trigger
        stray_numbered = "4. Faithful spoken summaries of finished work\nesc to cancel\n"
        self.assertIsNone(W.blocking_prompt(stray_numbered))
        # Real cross-account modal (exact live vl-claude-38736d2a screen) IS detected
        other_account = (
            "▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔▔\n"
            "  This session belongs to another account\n"
            "  Started as    another account\n"
            "  Logged in as  agent@designershaik.com\n"
            "  ❯ Exit Claude Code\n"
            "    Change login\n"
            "    Copy to agent@designershaik.com and continue\n"
            "  enter to confirm · esc to exit\n"
        )
        self.assertEqual(W.blocking_prompt(other_account), "this session belongs to another account")
        self.assertIsNone(W.startup_clear_keys(other_account))

    def test_clean_spoken_strips_markdown_bold_bullets_headings_and_backticks(self):
        from voice_line.providers import claude as PC
        self.assertEqual(
            PC.clean_spoken("**Search listing (soutalumma.net):** All fixed."),
            "Search listing (soutalumma.net): All fixed.",
        )
        self.assertEqual(
            PC.clean_spoken("- Made-up addresses like `/page/3` now return not found."),
            "Made-up addresses like /page/3 now return not found.",
        )
        self.assertEqual(
            PC.clean_spoken("### Summary [desk.py](file:///Users/me/desk.py)"),
            "Summary desk.py",
        )


if __name__ == "__main__":
    unittest.main()
