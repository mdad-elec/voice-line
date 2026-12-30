"""Tests for:
1. Live/open terminal permission switching (Antigravity, Claude Code, Codex, unmanaged tmux/iTerm2/Terminal.app, desk relaunch).
2. Smarter cross-call caller memory & directives (persistent memory.json, topic matching, conservative call sync,
   digest/news/watch suppression of ignored topics, compact last-call continuity replacing raw 30-line dumps).

Run: python3 -m unittest tests/test_live_permissions_and_memory.py
"""
import os
import pathlib
import stat
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import keys as K  # noqa: E402
from voice_line.orchestra import memory as MEM  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402
from voice_line.orchestra import tools_schema as TS  # noqa: E402


class _Store:
    def __init__(self, sessions=None, last_models=None):
        self._sessions = {s.id: s for s in (sessions or ())}
        self._last_models = dict(last_models or {})

    def available(self):
        return True

    def list(self, limit=400):
        return list(self._sessions.values())[:limit]

    def find(self, sid):
        return self._sessions.get(sid)

    def writers(self, own=()):
        return {}

    def turn_state(self, sid):
        return (True, None, "")

    def last_model(self, sid):
        return self._last_models.get(sid, ("", 0.0))


class _InstalledAdapter:
    def __init__(self, real):
        self._real = real

    def __getattr__(self, k):
        return getattr(self._real, k)

    def installed(self):
        return True


class _FakeDesk:
    def __init__(self, active=(), relaunch_ok=True, relaunch_why=""):
        self.active = set(active)
        self.relaunch_ok = relaunch_ok
        self.relaunch_why = relaunch_why
        self.relaunched = []

    def ready(self):
        return True

    def has(self, cli, sid):
        return (cli, sid) in self.active

    def pane_pid(self, cli, sid):
        return 7000 if (cli, sid) in self.active else None

    def relaunch(self, cli, sid, argv, folder):
        self.relaunched.append((cli, sid, list(argv), str(folder)))
        return self.relaunch_ok, self.relaunch_why


class _FakeTerminal:
    def __init__(self, how="tmux", screens=None, pane_pid_val=None):
        self.how = how
        self._screens = list(screens or [""])
        self._idx = 0
        self._pane_pid = pane_pid_val
        self.pressed = []
        self.typed = []
        self.relaunched = []

    def screen(self):
        return self._screens[min(self._idx, len(self._screens) - 1)]

    def press(self, *keys):
        self.pressed.append(keys)
        if self._idx + 1 < len(self._screens):
            self._idx += 1
        return True, ""

    def type(self, text, paste=True):
        self.typed.append((text, paste))
        if self._idx + 1 < len(self._screens):
            self._idx += 1
        return True, ""

    def pane_pid(self):
        return self._pane_pid

    def relaunch(self, argv, folder):
        self.relaunched.append((list(argv), str(folder)))
        return True, ""


def _make_orch(td, *, stores=None, desk=None, now=1766890000.0):
    clis = ("claude", "codex", "opencode", "agy", "gemini")
    adapters = {c: _InstalledAdapter(C.adapter(c)) for c in clis}
    st = {c: (stores or {}).get(c) or _Store() for c in clis}
    events = []
    o = O.Orchestrator(
        pathlib.Path(td) / "state",
        clis=clis,
        adapters=adapters,
        stores=st,
        on_event=events.append,
        desk=desk,
        clock=lambda: now,
    )
    o.verify_s = 0.0
    o.perm_settle_s = 0.0
    o.perm_exit_wait_s = 0.05
    o.perm_relaunch_wait_s = 0.0
    return o, events


# ========================================================================= Part 1: Live terminal permission switching
class LiveTerminalPermissionTests(unittest.TestCase):
    def test_screen_permission_mode_parses_claude_and_agy_footers(self):
        cl_cases = [
            ("────────────────\n❯ \n────────────────\n  ⏵⏵ auto mode on (shift+tab to cycle)", "auto"),
            ("────────────────\n❯ \n────────────────\n  ⏸ manual mode on · ? for shortcuts", "manual"),
            ("────────────────\n❯ \n────────────────\n  ⏵⏵ accept edits on (shift+tab to cycle)", "acceptEdits"),
            ("────────────────\n❯ \n────────────────\n  ⏸ plan mode on (shift+tab to cycle)", "plan"),
            ("────────────────\n❯ \n────────────────\n  ⏵⏵ bypass permissions on (shift+tab to cycle)", "bypassPermissions"),
        ]
        for scr, expected in cl_cases:
            self.assertEqual(O._screen_permission_mode("claude", scr), expected)

        agy_cases = [
            ("────────────────\n> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n────────────────\n? for shortcuts   auto · Gemini Neon · xhigh", "auto"),
            ("────────────────\n> Plan mode: research & plan only (shift+tab to cycle)\n────────────────\n? for shortcuts   plan · Gemini Neon · xhigh", "plan"),
            ("────────────────\n> Accept-edits mode: file edits auto-approved (shift+tab to cycle)\n────────────────\n? for shortcuts   accept-edits · Gemini Neon · xhigh", "accept-edits"),
            ("────────────────\n> \n────────────────\n? for shortcuts   Gemini Neon · xhigh", "default"),
        ]
        for scr, expected in agy_cases:
            self.assertEqual(O._screen_permission_mode("agy", scr), expected)

    def test_claude_switches_live_via_btab_and_falls_back_to_relaunch_when_bypass_not_in_cycle(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            meta = S.Session(cli="claude", id="c-1", title="Test Claude", first="", folder=str(repo), last=100.0, model="opus")
            desk = _FakeDesk(active=[("claude", "c-1")])
            o, events = _make_orch(td, stores={"claude": _Store([meta])}, desk=desk)
            w = S.Writer(1001, "terminal", "idle", "registry")
            o._writers = lambda cli: {"c-1": w} if cli == "claude" else {}

            # Case 1: BTab reaches bypassPermissions in-place with zero restart
            t1 = _FakeTerminal("tmux", screens=[
                "────────────────\n❯ \n────────────────\n  ⏵⏵ auto mode on (shift+tab to cycle)",
                "────────────────\n❯ \n────────────────\n  ⏸ manual mode on",
                "────────────────\n❯ \n────────────────\n  ⏵⏵ accept edits on (shift+tab to cycle)",
                "────────────────\n❯ \n────────────────\n  ⏸ plan mode on (shift+tab to cycle)",
                "────────────────\n❯ \n────────────────\n  ⏵⏵ bypass permissions on (shift+tab to cycle)",
            ])
            o.typer = lambda pid: t1 if pid == 1001 else None
            res = o.t_set_permission("claude:c-1", "bypassPermissions")
            self.assertIn("switched permission to bypassPermissions live", res)
            self.assertEqual(t1.pressed, [("BTab",)] * 4)
            self.assertEqual(desk.relaunched, [])
            self.assertEqual(events, ["sent"])

            # Case 2: Already in bypassPermissions -> no extra keypresses
            t1.pressed.clear()
            res_same = o.t_set_permission("claude:c-1", "bypassPermissions")
            self.assertIn("already in bypassPermissions", res_same)
            self.assertEqual(t1.pressed, [])

            # Case 3: Session launched without --allow-dangerously-skip-permissions (cycle wraps without bypass) -> desk relaunch!
            t2 = _FakeTerminal("tmux", screens=[
                "────────────────\n❯ \n────────────────\n  ⏵⏵ auto mode on (shift+tab to cycle)",
                "────────────────\n❯ \n────────────────\n  ⏸ manual mode on",
                "────────────────\n❯ \n────────────────\n  ⏵⏵ accept edits on (shift+tab to cycle)",
                "────────────────\n❯ \n────────────────\n  ⏸ plan mode on (shift+tab to cycle)",
                "────────────────\n❯ \n────────────────\n  ⏵⏵ auto mode on (shift+tab to cycle)",
            ])
            o.typer = lambda pid: t2 if pid == 1001 else None
            res2 = o.t_set_permission("claude:c-1", "bypassPermissions")
            self.assertIn("restarted in its Terminal window with permission bypassPermissions", res2)
            self.assertEqual(len(desk.relaunched), 1)
            cli_r, sid_r, argv_r, folder_r = desk.relaunched[0]
            self.assertEqual((cli_r, sid_r, folder_r), ("claude", "c-1", str(repo)))
            self.assertIn("--allow-dangerously-skip-permissions", argv_r)
            self.assertIn("--permission-mode", argv_r)
            self.assertIn("bypassPermissions", argv_r)
            self.assertIn("--resume", argv_r)
            self.assertIn("c-1", argv_r)

    def test_agy_cycles_non_bypass_live_and_relaunches_in_same_window_for_bypass(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            meta = S.Session(cli="agy", id="a-1", title="Voice line work", first="", folder=str(repo), last=100.0, effort="xhigh")
            desk = _FakeDesk(active=[("agy", "a-1")])
            o, events = _make_orch(
                td,
                stores={"agy": _Store([meta], last_models={"a-1": ("gemini-4-neon", 100.0)})},
                desk=desk,
            )
            w_auto = S.Writer(2002, "terminal", "idle", "process", permission="auto")
            o._writers = lambda cli: {"a-1": w_auto} if cli == "agy" else {}

            # Case 1: auto -> plan cycles in-place via BTab with zero restart
            t1 = _FakeTerminal("tmux", screens=[
                "────────────────\n> Auto mode: edits & safe commands auto-approved\n────────────────\n? for shortcuts   auto · Gemini Neon · xhigh",
                "────────────────\n> Plan mode: research & plan only\n────────────────\n? for shortcuts   plan · Gemini Neon · xhigh",
            ])
            o.typer = lambda pid: t1 if pid == 2002 else None
            r_plan = o.t_set_permission("agy:a-1", "plan")
            self.assertIn("switched permission to plan live", r_plan)
            self.assertEqual(t1.pressed, [("BTab",)])
            self.assertEqual(desk.relaunched, [])

            # Case 2: auto -> bypass MUST relaunch in the managed desk window with --dangerously-skip-permissions,
            # preserving model, effort, and conversation ID!
            r_bp = o.t_set_permission("agy:a-1", "bypass")
            self.assertIn("restarted in its Terminal window with permission bypass", r_bp)
            self.assertEqual(len(desk.relaunched), 1)
            _, sid_r, argv_r, folder_r = desk.relaunched[0]
            self.assertEqual((sid_r, folder_r), ("a-1", str(repo)))
            self.assertIn("--dangerously-skip-permissions", argv_r)
            self.assertIn("--conversation", argv_r)
            self.assertIn("a-1", argv_r)
            self.assertIn("--model", argv_r)
            self.assertIn("gemini-4-neon", argv_r)
            self.assertIn("--effort", argv_r)
            self.assertIn("xhigh", argv_r)

            # Case 3: Leaving bypass -> auto MUST relaunch without --dangerously-skip-permissions (not just BTab)
            w_bp = S.Writer(2003, "terminal", "idle", "process", permission="bypass")
            o._writers = lambda cli: {"a-1": w_bp} if cli == "agy" else {}
            o.typer = lambda pid: t1 if pid == 2003 else None
            r_down = o.t_set_permission("agy:a-1", "auto")
            self.assertIn("restarted in its Terminal window with permission auto", r_down)
            self.assertEqual(len(desk.relaunched), 2)
            argv_down = desk.relaunched[1][2]
            self.assertNotIn("--dangerously-skip-permissions", argv_down)
            self.assertIn("--mode", argv_down)
            self.assertIn("auto", argv_down)

    def test_codex_drives_permissions_picker_live_and_screen_argv_sets_approval_policy(self):
        # Verify Codex screen_argv sets approval_policy alongside sandbox_mode
        a = C.Codex()
        argv_full = a.screen_argv("x-1", C.Settings(permission="danger-full-access"))
        self.assertIn('sandbox_mode="danger-full-access"', argv_full)
        self.assertIn('approval_policy="never"', argv_full)
        argv_ro = a.screen_argv("x-1", C.Settings(permission="read-only"))
        self.assertIn('sandbox_mode="read-only"', argv_ro)
        self.assertIn('approval_policy="on-request"', argv_ro)

        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            meta = S.Session(cli="codex", id="x-1", title="Trading audit", first="", folder=str(repo), last=100.0)
            o, events = _make_orch(td, stores={"codex": _Store([meta])})
            w = S.Writer(3003, "terminal", "idle", "process")
            o._writers = lambda cli: {"x-1": w} if cli == "codex" else {}

            picker = (
                "  Update Model Permissions\n"
                "› 1. Ask for approval (current)  Read and edit workspace files\n"
                "  2. Approve for me              Only ask for actions detected as potentially unsafe\n"
                "  3. Full Access                 Use with caution\n"
                "  4. Read Only                   Read workspace files\n"
                "  enter select · esc back"
            )
            t = _FakeTerminal("tmux", screens=[
                "› Ask Codex to do anything\n  ? for shortcuts",
                picker,
                "› Ask Codex to do anything\n  Full Access · ? for shortcuts",
            ])
            o.typer = lambda pid: t if pid == 3003 else None

            res = o.t_set_permission("codex:x-1", "danger-full-access")
            self.assertIn("switched permission to danger-full-access live", res)
            self.assertIn("/permissions", res)
            self.assertEqual(t.typed, [("/permissions", True)])
            self.assertEqual(t.pressed, [("Down", "Down", "Enter")])
            self.assertEqual(events, ["sent"])

    def test_unmanaged_terminal_relaunch_and_pid_safety_guard_and_desktop_app_refusal(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            meta_agy = S.Session(cli="agy", id="a-2", title="External agy", first="", folder=str(repo), last=100.0)
            meta_cx = S.Session(cli="codex", id="x-2", title="Codex app", first="", folder=str(repo), last=100.0)
            o, _ = _make_orch(td, stores={"agy": _Store([meta_agy]), "codex": _Store([meta_cx])})

            # 1. Unmanaged tmux pane where CLI is pane root -> respawn-pane in-place
            w_root = S.Writer(4001, "terminal", "idle", "process")
            o._writers = lambda cli: {"a-2": w_root} if cli == "agy" else {}
            t_root = _FakeTerminal("tmux", screens=[""], pane_pid_val=4001)
            o.typer = lambda pid: t_root if pid == 4001 else None
            r1 = o.t_set_permission("agy:a-2", "bypass")
            self.assertIn("restarted in its tmux pane with permission bypass", r1)
            self.assertEqual(len(t_root.relaunched), 1)
            self.assertIn("--dangerously-skip-permissions", t_root.relaunched[0][0])

            # 2. Shell-hosted Terminal.app -> sends /exit, verifies PID exited, then types resume command
            w_shell = S.Writer(4002, "terminal", "idle", "process")
            o._writers = lambda cli: {"a-2": w_shell} if cli == "agy" else {}
            t_term = _FakeTerminal("Terminal.app", screens=[""])
            o.typer = lambda pid: t_term if pid == 4002 else None
            alive = [True]

            def fake_type(text, paste=True):
                t_term.typed.append((text, paste))
                if text == "/exit":
                    alive[0] = False
                return True, ""

            t_term.type = fake_type
            o._pid_alive = lambda pid: alive[0]
            r2 = o.t_set_permission("agy:a-2", "bypass")
            self.assertIn("restarted in Terminal.app with permission bypass", r2)
            self.assertEqual(t_term.typed[0][0], "/exit")
            self.assertIn("--dangerously-skip-permissions", t_term.typed[1][0])
            self.assertIn("--conversation a-2", t_term.typed[1][0])

            # 3. SAFETY GUARD: if PID does NOT exit after /exit, NEVER type shell command into the live agent chat!
            t_stuck = _FakeTerminal("Terminal.app", screens=[""])
            o.typer = lambda pid: t_stuck if pid == 4002 else None
            o._pid_alive = lambda pid: True
            r3 = o.t_set_permission("agy:a-2", "bypass")
            self.assertIn("did not exit in time", r3)
            self.assertIn("nothing else was typed", r3)
            self.assertEqual([x[0] for x in t_stuck.typed], ["/exit"])

            # 4. Desktop app refuses honestly
            w_app = S.Writer(4003, "app", "idle", "process")
            o._writers = lambda cli: {"x-2": w_app} if cli == "codex" else {}
            o.typer = lambda pid: None
            r4 = o.t_set_permission("codex:x-2", "danger-full-access")
            self.assertIn("desktop app where permission cannot be changed remotely", r4)

    def test_iterm2_press_maps_btab_and_arrows(self):
        sent = []
        mt = K.MacTerminal("iTerm2", "/dev/ttys009")
        mt._run = lambda act, text="": (sent.append((act, text)) or (True, ""))
        ok, _ = mt.press("BTab", "Down", "Up", "Enter", "Escape")
        self.assertTrue(ok)
        self.assertEqual(sent, [
            ("keys", "\x1b[Z"),
            ("keys", "\x1b[B"),
            ("keys", "\x1b[A"),
            ("keys", "\r"),
            ("keys", "\x1b"),
        ])


# ========================================================================= Part 2: Smarter cross-call memory
class CrossCallMemoryTests(unittest.TestCase):
    def test_persistence_dedup_remove_and_precise_topic_matching(self):
        now = 1766890000.0
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "memory.json"
            m1 = MEM.CallerMemory(p, clock=lambda: now)
            e, created = m1.save("ignore", topic="fleet work", keywords="dublin")
            self.assertTrue(created)
            self.assertEqual(e["id"], "m1")
            self.assertEqual(oct(stat.S_IMODE(p.stat().st_mode)), "0o600")

            # Duplicate save updates in place instead of piling up
            e2, created2 = m1.save("ignore", topic="Fleet Work", keywords="server")
            self.assertFalse(created2)
            self.assertEqual(e2["id"], "m1")
            self.assertEqual(set(e2["keywords"]), {"dublin", "server"})

            m1.save("ignore", topic="trading work")
            m1.save("ignore", topic="voice line")
            m1.save("preference", topic="news", text="Keep morning news brief to Sudan and AI.")

            # Reload from disk (simulating daemon restart)
            m2 = MEM.CallerMemory(p, clock=lambda: now + 60)
            self.assertEqual(len(m2.entries()), 4)

            # Fleet matches Dublin fleet check, not voice-line repo
            self.assertIsNotNone(m2.match_ignored("Dublin fleet check 04:38"))
            self.assertIsNotNone(m2.match_ignored("Weekly server check"))
            # Trading matches paper traders & ETH trade, NOT traditional
            self.assertIsNotNone(m2.match_ignored("Paper traders P&L audit"))
            self.assertIsNotNone(m2.match_ignored("ETH trade ledger"))
            self.assertIsNone(m2.match_ignored("Traditional architecture notes"))
            # Multi-word topic requires ALL core tokens ("voice" AND "line")
            self.assertIsNotNone(m2.match_ignored("voice-line restart check"))
            self.assertIsNone(m2.match_ignored("command line helper"))

            # Remove fleet ignore
            removed = m2.remove(topic="fleet work", kind="ignore")
            self.assertEqual(len(removed), 1)
            self.assertIsNone(m2.match_ignored("Dublin fleet check 04:38"))

    def test_directive_extractor_catches_imperatives_and_rejects_meta_discussion(self):
        self.assertEqual(
            MEM.extract_directives_from_utterance("Ignore the trading work. I wanted you to give me the rest of the news."),
            [("ignore", "trading work")],
        )
        self.assertEqual(
            MEM.extract_directives_from_utterance("Ignore the fleet work for me."),
            [("ignore", "fleet work")],
        )
        self.assertEqual(
            MEM.extract_directives_from_utterance("Don't update me on the paper combos for now."),
            [("ignore", "paper combos")],
        )
        self.assertEqual(
            MEM.extract_directives_from_utterance("Actually, let's get back on the fleet work."),
            [("unignore", "fleet work")],
        )
        # Meta-discussion about bugs/examples MUST NOT falsely create directives
        self.assertEqual(
            MEM.extract_directives_from_utterance("For example, yesterday I told you to ignore the fleet work for me."),
            [],
        )
        self.assertEqual(
            MEM.extract_directives_from_utterance("If I say ignore the trading work, remember that on the next call."),
            [],
        )
        # Pronoun-only utterances MUST NOT create junk directives
        self.assertEqual(MEM.extract_directives_from_utterance("Ignore that."), [])
        self.assertEqual(MEM.extract_directives_from_utterance("Skip it for now."), [])

    def test_sync_calls_persists_across_multiple_calls_and_never_reapplies_cleared_directives(self):
        now = 1766890000.0
        with tempfile.TemporaryDirectory() as td:
            calls = pathlib.Path(td) / "calls"
            calls.mkdir()
            c1 = calls / "call-20261227T100000Z-c1.txt"
            c1.write_text(
                "10:00:01.000Z  I said: Morning.\n"
                "10:00:10.000Z  I heard: Ignore the fleet work for me.\n"
                "10:00:20.000Z  call: ended (caller hung up)\n"
            )
            os.utime(c1, (now - 7200, now - 7200))
            c2 = calls / "call-20261228T040000Z-c2.txt"
            c2.write_text(
                "04:00:01.000Z  I said: Hey.\n"
                "04:00:10.000Z  I heard: Give me the morning news.\n"
                "04:00:30.000Z  call: ended (caller hung up)\n"
            )
            os.utime(c2, (now - 1800, now - 1800))

            mem = MEM.CallerMemory(pathlib.Path(td) / "memory.json", clock=lambda: now)
            n = mem.sync_calls(calls, exclude_call="c3")
            self.assertEqual(n, 1)
            # Persists on call 3 even though call 1 was TWO calls ago!
            self.assertIsNotNone(mem.match_ignored("Dublin fleet check"))
            self.assertIn("fleet work", mem.seed_text(now))

            # Caller later clears it -> future sync_calls does NOT re-add from already-scanned call 1
            mem.remove(topic="fleet work", kind="ignore")
            self.assertIsNone(mem.match_ignored("Dublin fleet check"))
            self.assertEqual(mem.sync_calls(calls, exclude_call="c4"), 0)
            self.assertIsNone(mem.match_ignored("Dublin fleet check"))

    def test_digest_news_render_and_watch_collapse_ignored_topics_into_brief_ask(self):
        now = 1766890000.0
        since = now - 3600
        with tempfile.TemporaryDirectory() as td:
            fleet = S.Session(cli="agy", id="a-fleet", title="Dublin fleet check 04:38", first="", folder="/tmp/fleet", last=now - 120)
            voice = S.Session(cli="agy", id="a-voice", title="Voice-line permission fix", first="", folder="/tmp/voice", last=now - 60)
            o, _ = _make_orch(td, stores={"agy": _Store([fleet, voice])}, now=now)
            d = DG.Digester(o, 24)
            d.warmed = now
            # Populate synthetic follower events for both sessions
            fleet_evs = [
                {"k": "user", "at": now - 180, "text": "Run the 04:38 Dublin fleet check"},
                {"k": "said", "at": now - 121, "text": "VERDICT: GO — all 14 Dublin fleet containers healthy, disk 45%, zero alerts across all nodes with full telemetry details " + ("x" * 160)},
                {"k": "end", "at": now - 120},
            ]
            voice_evs = [
                {"k": "user", "at": now - 90, "text": "Fix live permissions"},
                {"k": "said", "at": now - 61, "text": "VERDICT: GO — live terminal permission switching implemented and tested across all CLIs with full coverage " + ("y" * 160)},
                {"k": "end", "at": now - 60},
            ]
            d.followers[("agy", "a-fleet")] = type("F", (), {"events": fleet_evs, "poll": lambda self: []})()
            d.followers[("agy", "a-voice")] = type("F", (), {"events": voice_evs, "poll": lambda self: []})()

            # Save ignore directive for fleet work
            res = o.call("manage_memory", {"action": "save", "kind": "ignore", "topic": "fleet work"})
            self.assertIn("saved cross-call memory", res)

            rendered = d.render(since, 4000, now=now)
            # Non-ignored voice-line result appears normally WITH A RESULT
            self.assertIn("Voice-line permission fix", rendered)
            self.assertIn("WITH A RESULT", rendered)
            # Ignored fleet work MUST NOT dump its full verdict/result text or state card
            self.assertNotIn("all 14 Dublin fleet containers healthy", rendered)
            self.assertIn("Ignored/muted topics with new activity", rendered)
            self.assertIn("ask whether they want to get back on it or keep ignoring it", rendered)
            self.assertIn("«fleet work»", rendered)
            self.assertIn("Dublin fleet check", rendered)

            # Live mid-call watch() suppresses noisy updates for ignored fleet work, passes voice-line updates
            d.unseen[("agy", "a-fleet")] = [
                {"k": "said", "at": now, "text": "VERDICT: GO — another fleet check landed " + ("z" * 200)},
                {"k": "end", "at": now},
            ]
            d.unseen[("agy", "a-voice")] = [
                {"k": "said", "at": now, "text": "All 25 unit tests passed cleanly."},
                {"k": "end", "at": now},
            ]
            updates = d.watch(refresh=False)
            joined = "\n".join(updates)
            self.assertNotIn("another fleet check landed", joined)
            self.assertIn("All 25 unit tests passed", joined)

            # Once caller un-ignores fleet work, full result shows up normally again
            o.call("manage_memory", {"action": "remove", "topic": "fleet work"})
            rendered2 = d.render(since, 4000, now=now)
            self.assertIn("all 14 Dublin fleet containers healthy", rendered2)
            self.assertNotIn("Ignored/muted topics with new activity", rendered2)

    def test_compact_last_call_replaces_verbose_30_line_transcript_dump(self):
        with tempfile.TemporaryDirectory() as td:
            calls = pathlib.Path(td)
            lines = ["04:15:18.000Z  call: started (call c1)"]
            for i in range(12):
                lines.append(f"04:16:{i:02d}.000Z  I said: Long verbose morning news briefing paragraph #{i} " + ("detail " * 40))
            lines += [
                "04:18:51.000Z  I heard: Ignore the trading work. Give me the rest of the news.",
                "04:19:23.000Z  I said: Got it, skipping trading. Here is the Gulf and global news " + ("more " * 35),
                "04:22:00.000Z  I heard: Approve the restart and switch it to skip all permissions.",
                "04:23:02.000Z  I said: Approved—the restart is running now, talk right after it's back up.",
                "04:23:23.000Z  call: ended (caller hung up)",
            ]
            (calls / "call-20261228T041518Z-c1.txt").write_text("\n".join(lines) + "\n")

            note = T.pickup("c2", calls)
            self.assertIn("Brief continuity from our last call", note)
            self.assertIn("I heard: Ignore the trading work", note)
            self.assertIn("I heard: Approve the restart", note)
            self.assertIn("Approved—the restart is running now", note)
            # Old verbose news paragraphs MUST NOT be dumped into pick-up!
            self.assertNotIn("paragraph #0", note)
            self.assertNotIn("paragraph #5", note)
            recap_part = note.split("Brief continuity from our last call", 1)[1]
            self.assertLess(len(recap_part), 1100)

    def test_manage_memory_remember_persist_seed_and_prompts_wiring(self):
        with tempfile.TemporaryDirectory() as td:
            o, _ = _make_orch(td)
            o.call("manage_memory", {"action": "save", "kind": "ignore", "topic": "fleet work"})
            r_pref = o.call("remember", {
                "text": "Prefer net dollar P&L summaries instead of gross breakdowns",
                "persist": True,
                "kind": "preference",
                "topic": "reporting",
            })
            self.assertIn("saved cross-call memory", r_pref)

            listed = o.call("manage_memory", {"action": "list"})
            self.assertIn("fleet work", listed)
            self.assertIn("net dollar", listed)

            recalled = o.call("recall", {})
            self.assertIn("Persistent caller memory", recalled)
            self.assertIn("fleet work", recalled)

            seed = T.seed(o)
            self.assertIn("## Caller memory & standing directives", seed)
            self.assertIn("fleet work", seed)
            self.assertIn("net dollar", seed)

            # Prompts and schemas cover both live permissions and manage_memory
            v2 = (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text()
            v1 = (ROOT / "voice_line" / "prompts" / "orchestra.md").read_text()
            self.assertIn("manage_memory", v2)
            self.assertIn("manage_memory", v1)
            self.assertIn("manage_memory", T.TURN_RULE)
            self.assertIn("manage_memory", TS.TOOLS)
            self.assertIn("Shift+Tab", TS.TOOLS["set_permission"]["description"])
            self.assertIn("--dangerously-skip-permissions", TS.TOOLS["set_permission"]["description"])


if __name__ == "__main__":
    unittest.main()
