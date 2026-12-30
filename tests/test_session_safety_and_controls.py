"""Tests for three voice-line session safety & management fixes:
1. Stopping and closing terminal sessions (Claude Code, Antigravity, Codex) via `stop_session` (tmux / iTerm2 / desk).
2. Preventing duplicate `start_session` launches in a repo/folder that already has an open or running session.
3. Structural turn-bound second approval gate for critical/irreversible actions (sending emails/DMs, external
   submissions, destructive deletes/force-push, live deploys/money) — requiring read-back and explicit confirmation
   on a NEW caller turn while never blocking emergency stops, negations, drafting, or read-only requests.

Run: .venv/bin/python -m unittest tests/test_session_safety_and_controls.py
"""
import pathlib
import re
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from unittest import mock

from voice_line.orchestra import cards as CD  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import relay  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import talker as TK  # noqa: E402
from voice_line.orchestra import tools_schema as TS  # noqa: E402


class _Store:
    def __init__(self, sessions=None, writers=None):
        self._sessions = {s.id: s for s in (sessions or ())}
        self._writers = dict(writers or {})

    def available(self): return True
    def list(self, limit=400): return list(self._sessions.values())
    def find(self, sid): return self._sessions.get(sid)
    def writers(self, own=()): return dict(self._writers)
    def turn_state(self, sid): return (True, None, "")


class _InstalledAdapter:
    def __init__(self, real):
        self._real = real

    def __getattr__(self, k):
        return getattr(self._real, k)

    def installed(self):
        return True


class _FakeTarget:
    def __init__(self, how="tmux", screen=""):
        self.how = how
        self._screen = screen
        self.pressed = []
        self.typed = []

    def screen(self):
        return self._screen

    def press(self, *keys):
        self.pressed.append(keys)
        return True, ""

    def type(self, text, paste=True):
        self.typed.append((text, paste))
        return True, ""


class _FakeDesk:
    def __init__(self, has_keys=()):
        self.alive = set(has_keys)
        self.closed = []
        self.opened = []
        self.pids = {}

    def ready(self): return True
    def has(self, cli, sid): return (cli, sid) in self.alive
    def has_name(self, name): return False
    def pane_pid(self, cli, sid): return self.pids.get((cli, sid))
    def pane_pid_name(self, name): return None

    def open(self, cli, sid, argv, folder, title):
        self.alive.add((cli, sid))
        self.opened.append((cli, sid, folder))
        return "opened it in a Terminal window"

    def open_named(self, name, argv, folder, title):
        self.opened.append((name, folder))
        return "opened it in a Terminal window"

    def rename(self, old, cli, sid):
        self.alive.add((cli, sid))
        return True

    def close(self, cli, sid):
        self.alive.discard((cli, sid))
        self.closed.append((cli, sid))
        return True


def _make_orch(td, *, stores=None, desk=None, typer=None, caller_name="mdad"):
    clis = ("claude", "agy", "codex", "opencode", "gemini")
    adapters = {c: _InstalledAdapter(C.adapter(c)) for c in clis}
    st = {c: _Store() for c in clis}
    if stores:
        st.update(stores)
    events = []
    o = O.Orchestrator(
        pathlib.Path(td) / "state",
        clis=clis,
        adapters=adapters,
        stores=st,
        desk=desk,
        typer=typer or (lambda pid: None),
        on_event=events.append,
        caller_name=caller_name,
    )
    o.verify_s = 0.0
    return o, events


class StopTerminalSessionsTests(unittest.TestCase):
    def test_stop_session_interrupts_claude_and_agy_in_tmux_and_iterm2(self):
        with tempfile.TemporaryDirectory() as td:
            tgt_tmux = _FakeTarget("tmux")
            tgt_iterm = _FakeTarget("iTerm2")
            st_claude = _Store(
                sessions=[S.Session("claude", "c-1", title="Voice line", folder=td, ended=False)],
                writers={"c-1": S.Writer(4101, "terminal", "busy", "registry")},
            )
            st_agy = _Store(
                sessions=[S.Session("agy", "a-1", title="Referee outreach", folder=td, ended=False)],
                writers={"a-1": S.Writer(4102, "terminal", "active", "agy list + presence lock")},
            )
            o, _ = _make_orch(
                td,
                stores={"claude": st_claude, "agy": st_agy},
                typer=lambda pid: tgt_tmux if pid == 4101 else (tgt_iterm if pid == 4102 else None),
            )
            try:
                o.goals[("claude", "c-1")] = ["finish work", 1]
                o.queue[("claude", "c-1")] = ["follow up"]

                r1 = o.call("stop_session", {"session": "claude:c-1"})
                self.assertIn("stopped", r1.lower())
                self.assertIn("Escape", r1)
                self.assertEqual(tgt_tmux.pressed, [("Escape",)])
                self.assertNotIn(("claude", "c-1"), o.goals)
                self.assertNotIn(("claude", "c-1"), o.queue)

                r2 = o.call("stop_session", {"session": "agy:a-1"})
                self.assertIn("stopped", r2.lower())
                self.assertEqual(tgt_iterm.pressed, [("Escape",)])
            finally:
                o.close()

    def test_stop_session_close_true_closes_managed_desk_window_and_unblocks_transfer(self):
        with tempfile.TemporaryDirectory() as td:
            tgt = _FakeTarget("tmux")
            desk = _FakeDesk(has_keys={("claude", "c-82")})
            desk.pids[("claude", "c-82")] = 4200
            st_claude = _Store(
                sessions=[S.Session("claude", "c-82", title="Voice line", folder=td, ended=False)],
                writers={"c-82": S.Writer(4200, "terminal", "busy", "registry")},
            )
            o, _ = _make_orch(td, stores={"claude": st_claude}, desk=desk, typer=lambda pid: tgt if pid == 4200 else None)
            o.desked[("claude", "c-82")] = 1.0
            try:
                res = o.call("stop_session", {"session": "claude:c-82", "close": True})
                self.assertIn("closed", res.lower())
                self.assertEqual(tgt.pressed, [("Escape",)])
                self.assertEqual(desk.closed, [("claude", "c-82")])
                self.assertNotIn(("claude", "c-82"), o.desked)
            finally:
                o.close()

    def test_stop_session_close_true_exits_user_tmux_session_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            tgt = _FakeTarget("tmux")
            st_claude = _Store(
                sessions=[S.Session("claude", "c-user", title="Repo work", folder=td, ended=True)],
                writers={"c-user": S.Writer(4300, "terminal", "idle", "registry")},
            )
            o, _ = _make_orch(td, stores={"claude": st_claude}, typer=lambda pid: tgt if pid == 4300 else None)
            try:
                res = o.call("stop_session", {"session": "claude:c-user", "close": True})
                self.assertIn("/exit", res)
                self.assertEqual(tgt.pressed, [("Escape",)])
                self.assertEqual(tgt.typed, [("/exit", True)])
            finally:
                o.close()

    def test_stop_session_terminal_app_close_sends_exit_and_plain_stop_explains_options(self):
        with tempfile.TemporaryDirectory() as td:
            tgt = _FakeTarget("Terminal.app")
            st_claude = _Store(
                sessions=[S.Session("claude", "c-term", title="Plain Terminal", folder=td, ended=False)],
                writers={"c-term": S.Writer(4350, "terminal", "busy", "registry")},
            )
            o, _ = _make_orch(td, stores={"claude": st_claude}, typer=lambda pid: tgt if pid == 4350 else None)
            try:
                r_stop = o.call("stop_session", {"session": "claude:c-term"})
                self.assertIn("Terminal.app", r_stop)
                self.assertIn("cannot stop", r_stop)
                self.assertIn("close=true", r_stop)
                self.assertEqual(tgt.typed, [])

                r_close = o.call("stop_session", {"session": "claude:c-term", "close": True})
                self.assertIn("/exit", r_close)
                self.assertEqual(tgt.typed, [("/exit", True)])
            finally:
                o.close()

    def test_stop_session_still_reports_cannot_stop_for_uncontrollable_terminal_or_app(self):
        with tempfile.TemporaryDirectory() as td:
            st_claude = _Store(
                sessions=[S.Session("claude", "c-raw", title="Raw", folder=td, ended=False)],
                writers={"c-raw": S.Writer(4400, "terminal", "busy", "registry")},
            )
            st_codex = _Store(
                sessions=[S.Session("codex", "x-app", title="Trading", folder=td, ended=False)],
                writers={"x-app": S.Writer(4401, "app", "", "open file")},
            )
            o, _ = _make_orch(td, stores={"claude": st_claude, "codex": st_codex}, typer=lambda pid: None)
            try:
                self.assertIn("cannot stop", o.call("stop_session", {"session": "claude:c-raw"}))
                r_app = o.call("stop_session", {"session": "codex:x-app"})
                self.assertIn("desktop app", r_app)
                self.assertIn("cannot stop", r_app)
            finally:
                o.close()


class DuplicateStartSessionGuardTests(unittest.TestCase):
    def test_start_session_refuses_duplicate_when_folder_already_has_open_session(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "code-voice-line-main"
            repo.mkdir()
            desk = _FakeDesk()
            st_claude = _Store(
                sessions=[S.Session("claude", "c-82", title="Voice line benchmark", folder=str(repo), ended=False)],
                writers={"c-82": S.Writer(5100, "terminal", "busy", "registry")},
            )
            o, _ = _make_orch(td, stores={"claude": st_claude}, desk=desk)
            try:
                # 1. Trying to open a new Antigravity session in the same repo while c-82 is still open -> REFUSED
                res = o.call("start_session", {"cli": "agy", "folder": str(repo), "prompt": "Pick up the voice line work"})
                self.assertIn("Refused", res)
                self.assertIn("already open", res)
                self.assertIn("Voice line benchmark", res)
                self.assertEqual(desk.opened, [])

                # 2. Explicit allow_duplicate=True overrides when the caller genuinely wants a parallel session
                res_ok = o.call("start_session", {
                    "cli": "agy", "folder": str(repo), "prompt": "", "allow_duplicate": True,
                })
                self.assertIn("opened a fresh Antigravity session", res_ok)
                self.assertEqual(len(desk.opened), 1)
            finally:
                o.close()

    def test_start_session_allows_transfer_once_existing_session_is_closed(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "code-voice-line-main"
            repo.mkdir()
            tgt = _FakeTarget("tmux")
            desk = _FakeDesk(has_keys={("claude", "c-82")})
            desk.pids[("claude", "c-82")] = 5200
            st_claude = _Store(
                sessions=[S.Session("claude", "c-82", title="Voice line work", folder=str(repo), ended=True)],
                writers={"c-82": S.Writer(5200, "terminal", "idle", "registry")},
            )
            o, _ = _make_orch(td, stores={"claude": st_claude}, desk=desk, typer=lambda pid: tgt if pid == 5200 else None)
            o.desked[("claude", "c-82")] = 1.0
            try:
                # Blocked while c-82 is open
                self.assertIn("Refused", o.call("start_session", {"cli": "agy", "folder": str(repo), "prompt": ""}))
                # Close c-82 first, simulate its process exiting
                o.call("stop_session", {"session": "claude:c-82", "close": True})
                st_claude._writers.clear()
                # Now starting the replacement Antigravity session succeeds cleanly!
                res = o.call("start_session", {"cli": "agy", "folder": str(repo), "prompt": ""})
                self.assertIn("opened a fresh Antigravity session", res)
            finally:
                o.close()

    def test_start_session_allows_fresh_session_when_only_idle_historical_sessions_exist(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            desk = _FakeDesk()
            st_claude = _Store(
                sessions=[S.Session("claude", "c-old", title="Old closed work", folder=str(repo), ended=True)],
                writers={},  # NOT open anywhere
            )
            o, _ = _make_orch(td, stores={"claude": st_claude}, desk=desk)
            try:
                res = o.call("start_session", {"cli": "agy", "folder": str(repo), "prompt": ""})
                self.assertIn("opened a fresh Antigravity session", res)
            finally:
                o.close()


class SecondApprovalGateTests(unittest.TestCase):
    def test_critical_action_classifier_catches_real_outreach_and_allows_safe_or_negated_text(self):
        must_gate = [
            "Yes, go ahead and send the staged emails to Alex Rivera (alex@example.com) and Samira Noor (samira@example.org), and for Dr. Casey do both—send the LinkedIn DM and email both casey.a@example.edu and casey.b@example.edu.",
            "Email Alex Rivera asking if he can be my referee.",
            "Send them the staged emails now.",
            "Reach out to Dr. Casey on LinkedIn now.",
            "Send the LinkedIn DM to Dr. Casey now.",
            "Submit my fellowship application on the portal.",
            "Deploy this hotfix to production now.",
            "Force-push main to origin.",
            "Place a live order for 25 shares on BTC.",
            "Delete all files in the production archive folder.",
        ]
        for text in must_gate:
            with self.subTest(must_gate=text):
                self.assertIsNotNone(relay.critical_action(text), f"expected gate for: {text!r}")

        must_allow = [
            # Emergency stops & negations MUST NEVER be blocked!
            "STOP IMMEDIATELY! Do NOT send any emails or LinkedIn messages! Hold everything—I did not tell you to reach out yet.",
            "Don't send anything yet; just draft the three outreach emails and stage them in referee_outreach_staged.md.",
            "Without sending any email, check whether Alex's address has valid MX records.",
            "Do not deploy. Keep the live guard unchanged.",
            # Read-only / research / engineering / meta discussion
            "Search my email for the work email addresses of Alex Rivera and Samira.",
            "Tell me right now if any of the three emails already went out.",
            "Add another requirement to the voice line work: on critical or irreversible actions like sending emails, I need a second approval gate.",
            "Fix the delete bug in tests/test_audio.py and run pytest.",
            "Review the deploy script and summarize what it does.",
        ]
        for text in must_allow:
            with self.subTest(must_allow=text):
                self.assertIsNone(relay.critical_action(text), f"unexpected gate for: {text!r}")

    def test_send_message_enforces_turn_bound_second_approval_gate_and_blocks_same_turn_self_confirm(self):
        with tempfile.TemporaryDirectory() as td:
            sent = []
            st_agy = _Store(
                sessions=[S.Session("agy", "a-79", title="Referee outreach", folder=td, ended=True)],
            )
            o, events = _make_orch(td, stores={"agy": st_agy})
            o._send_message = lambda session, text, when="queue": sent.append((session, text, when)) or f"sent to {session}."
            o.call_start()
            try:
                # Turn 1: caller says something vague ("Yeah, all of these are good ideas")
                o.on_caller_turn()
                email_cmd = (
                    "Yes, go ahead and send the staged emails to Alex Rivera (alex@example.com) "
                    "and Samira Noor (samira@example.org)."
                )
                r1 = o.call("send_message", {"session": "agy:a-79", "text": email_cmd})
                self.assertIn("HOLD", r1)
                self.assertIn("second approval gate", r1.lower())
                self.assertEqual(sent, [])
                self.assertEqual(events, [])
                m = re.search(r'confirm="([a-z0-9]+)"', r1)
                self.assertIsNotNone(m, r1)
                tok = m.group(1)

                # Same-turn self-confirmation attempt MUST BE REFUSED (cannot bypass without talking to caller!)
                r_same = o.call("send_message", {"session": "agy:a-79", "text": email_cmd, "confirm": tok})
                self.assertIn("HOLD", r_same)
                self.assertIn("same turn", r_same.lower())
                self.assertEqual(sent, [])

                # Turn 2: caller hears the read-back and speaks on a NEW turn -> pre_turn note reminds talker!
                note = o.on_caller_turn()
                self.assertIn(tok, note)
                self.assertIn("good ideas", note.lower())

                # Wrong session cannot reuse the token
                r_wrong = o.call("send_message", {"session": "claude:other", "text": email_cmd, "confirm": tok})
                self.assertIn("HOLD", r_wrong)
                self.assertEqual(sent, [])

                # Valid next-turn confirmation on the same session succeeds and consumes the one-time token!
                r_ok = o.call("send_message", {"session": "agy:a-79", "text": "Send the staged emails to Alex and Samira now.", "confirm": tok})
                self.assertEqual(r_ok, "sent to agy:a-79.")
                self.assertEqual(len(sent), 1)
                self.assertEqual(events, ["sent"])

                # Reusing the consumed token on a later critical action is rejected
                r_replay = o.call("send_message", {"session": "agy:a-79", "text": "Send the LinkedIn DM to Dr. Casey now.", "confirm": tok})
                self.assertIn("HOLD", r_replay)
                self.assertEqual(len(sent), 1)

                # Emergency stop NEVER gets gated
                r_stop = o.call("send_message", {
                    "session": "agy:a-79",
                    "text": "STOP IMMEDIATELY! Do NOT send any emails or LinkedIn messages!",
                    "when": "steer",
                })
                self.assertEqual(r_stop, "sent to agy:a-79.")
                self.assertEqual(len(sent), 2)
            finally:
                o.close()

    def test_start_session_and_fork_session_enforce_second_gate_and_handover_does_not_double_gate(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            desk = _FakeDesk()
            st_agy = _Store(
                sessions=[S.Session("agy", "a-1", title="Outreach", folder=str(repo), ended=True)],
                writers={"a-1": S.Writer(6100, "terminal", "idle", "presence")},
            )
            st_claude = _Store(
                sessions=[S.Session("claude", "c-1", title="Outreach", folder=str(repo), ended=True)],
            )
            o, _ = _make_orch(td, stores={"agy": st_agy, "claude": st_claude}, desk=desk)
            o.call_start()
            try:
                o.on_caller_turn()
                # Duplicate guard runs before staging an approval gate so no orphaned token is created
                r_dup = o.call("start_session", {
                    "cli": "agy", "folder": str(repo), "prompt": "Send the staged emails to Alex Rivera now.",
                })
                self.assertIn("Refused", r_dup)
                self.assertEqual(o.approval_gates, {})

                # With allow_duplicate=True, start_session stages the second approval gate
                r_start = o.call("start_session", {
                    "cli": "agy", "folder": str(repo), "prompt": "Send the staged emails to Alex Rivera now.",
                    "allow_duplicate": True,
                })
                self.assertIn("HOLD", r_start)
                self.assertEqual(desk.opened, [])

                # fork_session also stages the second approval gate on critical prompts
                r_fork = o.call("fork_session", {
                    "session": "claude:c-1", "prompt": "Send the staged emails to Alex Rivera now.",
                })
                self.assertIn("HOLD", r_fork)

                # Confirmed send_message that hands over to _start_session does NOT double-gate!
                r_send1 = o.call("send_message", {
                    "session": "agy:a-1", "text": "Send the staged emails to Alex Rivera now.",
                })
                self.assertIn("HOLD", r_send1)
                tok = re.search(r'confirm="([a-z0-9]+)"', r_send1).group(1)
                o.on_caller_turn()
                r_send2 = o.call("send_message", {
                    "session": "agy:a-1", "text": "Send the staged emails to Alex Rivera now.", "confirm": tok,
                })
                self.assertNotIn("HOLD", r_send2)
                self.assertIn("started a new Antigravity session", r_send2)
                self.assertEqual(len(desk.opened), 1)
            finally:
                o.close()

    def test_prompts_and_schemas_document_stop_close_duplicate_guard_and_second_gate(self):
        v2 = (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text()
        v1 = (ROOT / "voice_line" / "prompts" / "orchestra.md").read_text()
        self.assertIn("close", TS.TOOLS["stop_session"]["properties"])
        self.assertIn("allow_duplicate", TS.TOOLS["start_session"]["properties"])
        self.assertIn("confirm", TS.TOOLS["send_message"]["properties"])
        self.assertIn("confirm", TS.TOOLS["start_session"]["properties"])
        self.assertIn("confirm", TS.TOOLS["fork_session"]["properties"])
        for doc in (v2, v1):
            norm = " ".join(doc.lower().split())
            self.assertIn("email", norm)
            self.assertIn("second", norm)
            self.assertIn("cuts off", norm)
            self.assertIn("do not repeat", norm)
        self.assertIn("read back", TK.TURN_RULE.lower())
        self.assertIn("do not repeat", TK.TURN_RULE.lower())

    def test_retrying_earlier_turn_gate_without_confirm_reuses_token_without_resetting_turn_lock(self):
        with tempfile.TemporaryDirectory() as td:
            sent = []
            st_agy = _Store(sessions=[S.Session("agy", "a-79", title="Outreach", folder=td, ended=True)])
            o, _ = _make_orch(td, stores={"agy": st_agy})
            o._send_message = lambda session, text, when="queue": sent.append((session, text, when)) or f"sent to {session}."
            o.call_start()
            try:
                o.on_caller_turn()
                email_cmd = "Send the staged email to Alex Rivera (alex@example.com)."
                r1 = o.call("send_message", {"session": "agy:a-79", "text": email_cmd})
                tok = re.search(r'confirm="([a-z0-9]+)"', r1).group(1)

                # Turn 2: caller confirms ("Send it"), note reminds talker NOT to loop if read-back was cut off
                note = o.on_caller_turn()
                self.assertIn(tok, note)
                self.assertIn("cut off", note.lower())

                # Even if the talker omits confirm= on Turn 2, _check_approval_gate MUST point back to `tok`
                # WITHOUT bumping staged_turn to Turn 2 (so retrying with confirm=tok succeeds in Turn 2!)
                r2_forgot = o.call("send_message", {"session": "agy:a-79", "text": email_cmd})
                self.assertIn(f'confirm="{tok}"', r2_forgot)
                r2_ok = o.call("send_message", {"session": "agy:a-79", "text": email_cmd, "confirm": tok})
                self.assertEqual(r2_ok, "sent to agy:a-79.")
                self.assertEqual(len(sent), 1)
            finally:
                o.close()


class ReadbackBargeInNoLoopTests(unittest.TestCase):
    def test_imperative_send_it_cuts_long_readback_while_passive_backchannel_resumes(self):
        from voice_line import core as CORE

        # Passive listening backchannels stay non-cutting
        for phrase in ("okay", "ok", "yeah", "right", "yes"):
            self.assertTrue(CORE.is_confirmation(phrase), phrase)
        # Explicit imperative go-aheads MUST cut a droning readback instead of letting it run on
        for cmd in ("Send it.", "Yes, send it.", "Go ahead.", "Send", "Yeah, send it"):
            self.assertFalse(CORE.is_confirmation(cmd), cmd)

        c = CORE.Core([])
        c.step(CORE.CallStart("c1"), 1.0)
        c.step(CORE.Presence(True), 1.0)
        c.step(CORE.Copy(True), 1.0)
        out = c.step(CORE.TalkerSays("Quick check: reply to Alex Rivera with your CV attached. Good to send?", 2), 1.1)
        say = next(e for e in out if isinstance(e, CORE.Say))
        c.step(CORE.PiecePlaying(say.pid), 1.2)
        c.step(CORE.NearVoice(), 2.5)
        effs = c.step(CORE.CallerTurnEnd("Send it.", secs=0.5, evidence={"lexical_uncertain": False}), 3.0)
        self.assertTrue(any(isinstance(e, CORE.Cut) for e in effs), effs)
        self.assertFalse(any(isinstance(e, CORE.Resume) for e in effs), effs)
        cuts = [e for e in effs if isinstance(e, CORE.TalkerCut)]
        self.assertEqual(len(cuts), 1)
        self.assertTrue(cuts[0].interrupted_mid)

    def test_answered_recognizes_playing_or_mid_cut_reply_so_no_false_superseded_loop(self):
        import types
        from voice_line import core as CORE
        from voice_line import line as LINE

        c = CORE.Core([])
        c.step(CORE.CallStart("c1"), 1.0)
        c.step(CORE.Presence(True), 1.0)
        c.step(CORE.Copy(True), 1.0)
        line = types.SimpleNamespace(core=c, notes=[], call_rec=None, fork=None)

        # Held/unsounded reply -> NOT answered yet
        c.step(CORE.CallerVoiceOn(), 1.1)
        c.step(CORE.TalkerSays("Held reply.", 3), 1.2)
        self.assertFalse(LINE.Line._answered(line, 3))

        # Playing reply -> ALREADY sounding, must NOT trigger false "my answer to it never sounded"
        out = c.step(CORE.CallerVoiceOff(), 1.5)
        say = next(e for e in out if isinstance(e, CORE.Say))
        c.step(CORE.PiecePlaying(say.pid), 1.6)
        self.assertTrue(LINE.Line._answered(line, 3))

        # Cut AFTER starting to play -> caller interrupted a sounding reply, still NOT "never sounded"
        c.step(CORE.NearVoice(), 2.0)
        effs = c.step(CORE.CallerTurnEnd("Send it.", secs=0.4, evidence={"lexical_uncertain": False}), 2.5)
        self.assertTrue(LINE.Line._answered(line, 3))

        # And _fork_cut reports partial hearing instead of "nothing" when interrupted mid-sentence
        cut_ev = next(e for e in effs if isinstance(e, CORE.TalkerCut))
        LINE.Line._fork_cut(line, cut_ev)
        self.assertEqual(len(line.notes), 1)
        self.assertNotIn("«nothing»", line.notes[0])
        self.assertIn("part of", line.notes[0])


class ReadCardsAndAgyWritersLatencyTests(unittest.TestCase):
    def test_read_cards_fetches_writers_once_per_cli_not_twice_per_card(self):
        with tempfile.TemporaryDirectory() as td:
            calls = []

            class _CountingStore(_Store):
                def __init__(self, cli, sessions):
                    super().__init__(sessions=sessions)
                    self._cli = cli

                def writers(self, own=()):
                    calls.append(self._cli)
                    return {}

            now = 1_700_000_000.0
            agy_sessions = [S.Session("agy", f"a-{i}", title=f"Agy {i}", folder=td, last=now - i, ended=True) for i in range(10)]
            codex_sessions = [S.Session("codex", f"x-{i}", title=f"Codex {i}", folder=td, last=now - i, ended=True) for i in range(10)]
            claude_sessions = [S.Session("claude", f"c-{i}", title=f"Claude {i}", folder=td, last=now - i, ended=True) for i in range(5)]
            stores = {
                "agy": _CountingStore("agy", agy_sessions),
                "codex": _CountingStore("codex", codex_sessions),
                "claude": _CountingStore("claude", claude_sessions),
            }
            o, _ = _make_orch(td, stores=stores)
            o.clock = lambda: now
            try:
                all_sessions = agy_sessions + codex_sessions + claude_sessions
                evs_map = {
                    (s.cli, s.id): [{"k": "user", "at": now - 60, "text": f"work on {s.id}"},
                                    {"k": "said", "at": now - 30, "text": f"done with {s.id}"}]
                    for s in all_sessions
                }
                meta_map = {(s.cli, s.id): s for s in all_sessions}
                import threading

                class _FakeDigester:
                    mu = threading.RLock()
                    def keys(self): return list(meta_map.keys())
                    def events(self, k): return evs_map.get(k, [])
                    def meta(self, k): return meta_map.get(k)

                o.digester = _FakeDigester()
                o.cards = CD.Cards(o.digester, o)

                # All-cards read_cards {} across 25 sessions across 3 CLIs: AT MOST 1 writers() call per CLI (3 total, NOT 50!)
                calls.clear()
                res_all = o.t_read_cards()
                self.assertIn("Agy 0", res_all)
                self.assertEqual(sorted(calls), ["agy", "claude", "codex"], f"expected 1 writers() per CLI, got {calls}")

                # Single-session read_cards("agy:a-0"): AT MOST 1 writers() call (NOT 2!)
                calls.clear()
                res_one = o.t_read_cards("agy:a-0")
                self.assertIn("Agy 0", res_one)
                self.assertEqual(calls, ["agy"], f"expected 1 writers() call, got {calls}")
            finally:
                o.close()

    def test_agy_store_writers_batches_lsof_into_one_call(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            pres = home / "presence"
            pres.mkdir(parents=True)
            sids = [
                "11111111-1111-1111-1111-111111111111",
                "22222222-2222-2222-2222-222222222222",
                "33333333-3333-3333-3333-333333333333",
                "44444444-4444-4444-4444-444444444444",
            ]
            for sid in sids:
                (pres / f"{sid}.lock").write_text("")
            listing = "ID                                    SIZE    MODIFIED          STATUS  TITLE\n" + "\n".join(
                f"{sid}  10 KB   2026-12-27 20:00  active  Task {i}" for i, sid in enumerate(sids)
            )
            st = S.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
            lsof_calls = []

            def fake_run(argv, **kwargs):
                lsof_calls.append(list(argv))
                out = "\n".join([
                    "p1001", f"n{pres / (sids[0] + '.lock')}",
                    "p1002", f"n{pres / (sids[1] + '.lock')}",
                    "p1003", f"n{pres / (sids[2] + '.lock')}",
                    "p1004", f"n{pres / (sids[3] + '.lock')}",
                ]) + "\n"
                return mock.Mock(returncode=0, stdout=out)

            fake_procs = [
                (1001, "agy --mode auto"),
                (1002, "agy -p headless task"),
                (1003, "agy --agent voice-talker --model gemini-4-hydrogen-medium"),
                (1004, "agy --mode default"),
            ]
            with mock.patch("voice_line.orchestra.stores.subprocess.run", side_effect=fake_run), \
                 mock.patch("voice_line.orchestra.stores._processes", return_value=fake_procs):
                w = st.writers(own={1004})
            self.assertEqual(len(lsof_calls), 1, f"expected 1 batched lsof call, got {len(lsof_calls)}")
            self.assertEqual(set(w.keys()), {sids[0], sids[1]})
            self.assertEqual((w[sids[0]].pid, w[sids[0]].kind), (1001, "terminal"))
            self.assertEqual((w[sids[1]].pid, w[sids[1]].kind), (1002, "background"))
            self.assertIn(sids[2], st.ignore_ids)


if __name__ == "__main__":
    unittest.main()
