"""The hand-off drivers (voice_line/handoff.py): how what the line passes on reaches the working session, and the watch that confirms a
turn started on it or says why not. Fake CLIs only (tests/fake_harness.py): no model, no session, no network.
Run: python3 -m unittest tests.test_handoff"""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import config  # noqa: E402
from voice_line import door as l_door  # noqa: E402
from voice_line import handoff as H  # noqa: E402
from voice_line import record as l_record  # noqa: E402
from voice_line import system as l_platform  # noqa: E402

SID = "00000000-0000-4000-8000-000000000001"
FAKE = [sys.executable, str(HERE / "fake_harness.py")]
MARK = "[my phone call c1 · do · read /calls/call-1.txt lines 1-9]"


def wait_for(cond, secs=5.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class FakeDoor:
    def __init__(self, there=False, status="idle", record=None):
        self.there, self.status, self.posted, self.ok, self._record = there, status, [], True, record

    def present(self):
        return l_door.Presence(self.there, "" if self.there else "no live process for the session", 42 if self.there else None)

    def post(self, text, priority=None):
        if not self.ok:
            return False, "the inbox refused: ConnectionRefusedError"
        self.posted.append(text)
        self.priorities = getattr(self, "priorities", []) + [priority]
        return True, ""

    def record(self):
        return self._record


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.work = self.dir / "work"
        self.work.mkdir()
        self.rec = self.dir / "session.jsonl"
        self.rec.write_text(json.dumps({"type": "user", "cwd": str(self.work), "message": {"role": "user", "content": "hi"}}) + "\n")
        self.log = self.dir / "runs.jsonl"
        self.env = dict(os.environ, FAKE_LOG=str(self.log), FAKE_RECORD=str(self.rec), FAKE_MODE="ok", FAKE_SLEEP="0")

    def tearDown(self):
        self.tmp.cleanup()

    def runs(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def headless(self, harness="claude", **kw):
        return H.HeadlessDriver(harness, SID, record=lambda: self.rec, bin=FAKE + [harness], env=self.env, **kw)

    def until(self, h, pred, timeout=10.0, facts=()):
        got, end = [], time.monotonic() + timeout
        while time.monotonic() < end:
            got += h.poll(facts)
            if pred(got):
                return got
            time.sleep(0.02)
        self.fail(f"not seen in {timeout} s; events: {got}")


def kinds(events, hid=None):
    return [e.kind for e in events if hid is None or e.hid == hid]


class Headless(Base):
    def test_claude_resumes_the_session_itself_with_the_text_on_stdin_in_its_own_folder(self):
        h = H.Handoffs({"headless": self.headless()}, mode="headless")
        ok, why, hid = h.send(MARK)
        self.assertTrue(ok, why)
        ev = self.until(h, lambda g: "done" in kinds(g))
        self.assertEqual(kinds(ev, hid), ["started", "done"])
        start = self.runs()[0]
        self.assertEqual(start["text"], MARK)
        self.assertEqual(pathlib.Path(start["cwd"]).resolve(), self.work.resolve())    # (not the line's folder)
        a = start["argv"]
        self.assertEqual(a[:4], ["claude", "-p", "--resume", SID])
        self.assertNotIn("--fork-session", a)
        self.assertIn("stream-json", a)

    def test_a_fork_flag_in_the_extra_arguments_is_refused(self):
        for bad in (["--fork-session"], ["--continue"], ["--session-id", SID], ["-c"]):
            with self.assertRaises(ValueError):
                self.headless(extra=bad)

    def test_hand_offs_while_a_turn_runs_are_queued_never_run_beside_it_and_go_in_together(self):
        self.env["FAKE_SLEEP"] = "0.6"
        h = H.Handoffs({"headless": self.headless()}, mode="headless")
        _, _, first = h.send(MARK)
        self.until(h, lambda g: "started" in kinds(g, first))
        _, _, second = h.send("[my phone call c1 · decided · read x lines 10-12]")
        _, _, third = h.send("[my phone call c1 · ended · record x · last line 13]")
        ev = self.until(h, lambda g: "done" in kinds(g, third), timeout=15)
        self.assertIn("waiting", kinds(ev, second))                 # (told at once that it is the next turn)
        self.assertIn("next turn", next(e.why for e in ev if e.hid == second and e.kind == "waiting"))
        self.assertEqual(kinds(ev, second)[-2:], ["started", "done"])
        starts = [r for r in self.runs() if r["event"] == "start"]
        ends = [r for r in self.runs() if r["event"] == "end"]
        self.assertEqual(len(starts), 2)                            # (the two queued ones went in as one turn)
        self.assertGreaterEqual(starts[1]["at"], ends[0]["at"])     # (one writer: never beside the turn running)
        self.assertIn("decided", starts[1]["text"])
        self.assertIn("ended", starts[1]["text"])

    def test_an_error_result_is_reported_with_its_reason(self):
        self.env["FAKE_MODE"] = "error"
        h = H.Handoffs({"headless": self.headless()}, mode="headless")
        _, _, hid = h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("the model is overloaded", [e for e in ev if e.kind == "failed"][0].why)

    def test_a_missing_session_is_reported_with_the_cli_s_own_words(self):
        self.env["FAKE_MODE"] = "missing"
        h = H.Handoffs({"headless": self.headless()}, mode="headless")
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn(f"No conversation found with session ID: {SID}", ev[-1].why)

    def test_a_copy_under_a_new_id_is_a_failure(self):
        self.env["FAKE_MODE"] = "copy"
        h = H.Handoffs({"headless": self.headless()}, mode="headless")
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("copy", ev[-1].why)

    def test_no_turn_within_the_confirm_time_is_a_failure_and_a_late_start_is_told(self):
        self.env["FAKE_MODE"], self.env["FAKE_SLEEP"] = "silent", "0.8"
        h = H.Handoffs({"headless": self.headless()}, mode="headless", watch_s=0.3)
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("no turn started", ev[-1].why)
        self.assertIn("0.3", ev[-1].why)

    def test_a_session_open_in_another_process_waits_then_goes_in_when_it_is_let_go(self):
        holder = {"pid": 4242}
        d = self.headless(holder=lambda: f"pid {holder['pid']}" if holder["pid"] else None, poll_s=0.05)
        h = H.Handoffs({"headless": d}, mode="headless")
        _, _, hid = h.send(MARK)
        ev = self.until(h, lambda g: "waiting" in kinds(g))
        self.assertIn("pid 4242", ev[-1].why)
        self.assertEqual(self.runs(), [])                           # (nothing ran beside the other process)
        holder["pid"] = None
        ev = self.until(h, lambda g: "done" in kinds(g))
        self.assertEqual(kinds(ev, hid), ["started", "done"])

    def test_a_session_open_in_another_process_gets_it_through_that_process_at_once(self):
        door = FakeDoor(there=True)
        d = self.headless(holder=lambda: "pid 4242", poll_s=0.05, hold_s=0.3, via_holder=door.post)
        h = H.Handoffs({"headless": d}, mode="headless")
        ok, why, hid = h.send(MARK)
        self.assertTrue(ok)
        self.assertTrue(wait_for(lambda: door.posted))
        time.sleep(0.5)                                             # (past the hold time: nothing is held, nothing fails)
        self.assertEqual(door.posted, [MARK])
        self.assertEqual([e.kind for e in h.poll()], [])            # (no waiting, no failure; the watch confirms it)
        self.assertEqual(self.runs(), [])                           # (never resumed beside the process holding it)

    def test_a_steer_reaches_the_inbox_with_claude_codes_own_priority(self):
        door = FakeDoor(there=True)
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox", door=door)
        self.assertTrue(h.send("go on")[0])
        self.assertTrue(h.send("no, not that", "now")[0])
        self.assertEqual((door.posted, door.priorities), (["go on", "no, not that"], [None, "now"]))
        d = H.Direct(door)
        d.send("stop", "now")
        self.assertEqual(door.priorities[-1], "now")

    def test_a_holder_that_takes_nothing_from_outside_is_told_with_its_own_reason(self):
        door = FakeDoor(there=True)
        door.ok = False
        d = self.headless(holder=lambda: "pid 4242", poll_s=0.05, hold_s=0.3, via_holder=door.post)
        h = H.Handoffs({"headless": d}, mode="headless")
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("took no message from outside", ev[-1].why)
        self.assertIn("ConnectionRefusedError", ev[-1].why)
        self.assertNotIn("second writer", ev[-1].why)
        self.assertEqual(self.runs(), [])

    def test_an_unknown_folder_is_refused_before_anything_runs(self):
        self.rec.write_text(json.dumps({"type": "user", "cwd": str(self.dir / "gone")}) + "\n")
        h = H.Handoffs({"headless": self.headless()}, mode="headless")
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("folder", ev[-1].why)
        self.assertEqual(self.runs(), [])

    def test_codex_resumes_the_thread_with_exec_resume(self):
        h = H.Handoffs({"headless": self.headless("codex")}, mode="headless")
        _, _, hid = h.send(MARK)
        ev = self.until(h, lambda g: "done" in kinds(g))
        self.assertEqual(kinds(ev, hid), ["started", "done"])
        a = self.runs()[0]["argv"]
        self.assertEqual(a[:4], ["codex", "exec", "resume", SID])
        self.assertIn("--json", a)
        self.assertEqual(a[-1], MARK)

    def test_codex_turn_failed_is_reported(self):
        self.env["FAKE_MODE"] = "error"
        h = H.Handoffs({"headless": self.headless("codex")}, mode="headless")
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("stream disconnected", ev[-1].why)

    def test_available_needs_the_record_and_the_program(self):
        self.assertTrue(self.headless().available())
        gone = H.HeadlessDriver("claude", SID, record=lambda: None, bin=FAKE + ["claude"], env=self.env)
        self.assertFalse(gone.available())
        self.assertIn("record", gone.why_unavailable())
        nobin = H.HeadlessDriver("claude", SID, record=lambda: self.rec, bin=["no-such-program-anywhere"], env=self.env)
        self.assertFalse(nobin.available())
        self.assertIn("no-such-program-anywhere", nobin.why_unavailable())


class Command(Base):
    def driver(self, cmd=None):
        cmd = cmd or " ".join(f"'{x}'" for x in FAKE + ["command", "--flag"])
        return H.CommandDriver(cmd, session=SID, env=self.env)

    def test_the_text_is_piped_to_the_command_and_a_turn_in_the_record_confirms_it(self):
        fo = l_record.Follower(lambda: self.rec)
        fo.poll()
        h = H.Handoffs({"command": self.driver()}, mode="command", has_record=lambda: True)
        _, _, hid = h.send(MARK)
        ev = []
        end = time.monotonic() + 10
        while "started" not in kinds(ev) and time.monotonic() < end:
            ev += h.poll(fo.poll())
            time.sleep(0.02)
        self.assertIn("started", kinds(ev, hid))
        run = self.runs()[0]
        self.assertEqual(run["text"], MARK)
        self.assertEqual(run["argv"], ["command", "--flag"])

    def test_the_command_sees_the_session_id(self):
        d = H.CommandDriver(f"'{sys.executable}' -c \"import os,sys; sys.exit(0 if os.environ['HANDOFF_SESSION_ID']=='{SID}' else 5)\"",
                            session=SID, env=self.env)
        h = H.Handoffs({"command": d}, mode="command", has_record=lambda: False)
        h.send(MARK)
        ev = self.until(h, lambda g: "done" in kinds(g) or "failed" in kinds(g))
        self.assertEqual(kinds(ev), ["started", "done"])           # (no record to follow: its exit 0 is the confirmation)

    def test_a_failing_command_is_reported_with_its_exit_status_and_last_words(self):
        self.env["FAKE_MODE"] = "error"
        h = H.Handoffs({"command": self.driver()}, mode="command")
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("exit status 3", ev[-1].why)
        self.assertIn("gateway not reachable", ev[-1].why)

    def test_a_command_that_ran_but_no_turn_followed_is_a_failure(self):
        self.env.pop("FAKE_RECORD")
        h = H.Handoffs({"command": self.driver()}, mode="command", watch_s=0.4, has_record=lambda: True)
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("no turn started", ev[-1].why)

    def test_a_missing_program_is_refused_at_once(self):
        h = H.Handoffs({"command": H.CommandDriver("no-such-program-anywhere --x", session=SID)}, mode="command")
        h.send(MARK)
        ev = self.until(h, lambda g: "failed" in kinds(g))
        self.assertIn("no-such-program-anywhere", ev[-1].why)

    def test_commands_are_queued_one_at_a_time(self):
        self.env["FAKE_SLEEP"] = "0.4"
        h = H.Handoffs({"command": self.driver()}, mode="command", has_record=lambda: False)
        h.send("one")
        end = time.monotonic() + 10
        while not self.runs() and time.monotonic() < end:
            time.sleep(0.02)
        b = h.send("two")[2]
        ev = self.until(h, lambda g: "done" in kinds(g, b), timeout=15)
        self.assertEqual(kinds(ev, b), ["waiting", "started", "done"])
        starts = [r for r in self.runs() if r["event"] == "start"]
        ends = [r for r in self.runs() if r["event"] == "end"]
        self.assertEqual([s["text"] for s in starts], ["one", "two"])
        self.assertGreaterEqual(starts[1]["at"], ends[0]["at"])


class Inbox(Base):
    def test_read_in_the_record_confirms_it(self):
        door = FakeDoor(there=True)
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox", watch_s=30)
        ok, _, hid = h.send(MARK)
        self.assertTrue(ok)
        self.assertEqual(door.posted, [MARK])
        ev = h.poll([("enqueued", MARK, "t")])
        self.assertEqual(ev, [])                                    # (queued is not a turn)
        ev = h.poll([("read", "Another Claude session sent a message:\n" + MARK + "\n\nThis came from …", "t")])
        self.assertEqual(kinds(ev, hid), ["started"])

    def test_tools_refused_in_the_turn_it_started_are_a_failure_with_the_real_reason(self):
        """The call of 2026-11-30: every tool of the turn the inbox started came back «hook error: … run is no longer active»."""
        h = H.Handoffs({"inbox": H.InboxDriver(FakeDoor(there=True))}, mode="inbox", watch_s=30)
        _, _, hid = h.send(MARK)
        h.poll([("read", MARK, "t")])
        msg = "PreToolUse:Bash hook error: The OpenClaw run is no longer active."
        ev = h.poll([("step", "Bash", {"command": "ls"}, "t", "toolu_1", 9), ("refused", "Bash", msg, "t", 10),
                     ("result", "Bash", msg, "t", 10), ("refused", "Read", msg, "t", 12)])
        failed = [e for e in ev if e.kind == "failed"]
        self.assertEqual(len(failed), 1)                            # (said once, not per tool)
        self.assertEqual(failed[0].hid, hid)
        self.assertIn(msg, failed[0].why)
        self.assertIn("handoff.command", failed[0].why)             # (what would make it work)

    def test_a_refusal_after_the_turn_ended_is_not_this_hand_off_s(self):
        h = H.Handoffs({"inbox": H.InboxDriver(FakeDoor(there=True))}, mode="inbox")
        h.send(MARK)
        h.poll([("read", MARK, "t"), ("turn_end", "t")])
        self.assertEqual(h.poll([("refused", "Bash", "denied", "t", 3)]), [])

    def test_not_taken_in_within_the_confirm_time_is_a_failure_then_a_late_read_is_told(self):
        now = [100.0]
        h = H.Handoffs({"inbox": H.InboxDriver(FakeDoor(there=True, status="busy"))}, mode="inbox", watch_s=30,
                       clock=lambda: now[0])
        _, _, hid = h.send(MARK)
        now[0] = 129.0
        self.assertEqual(h.poll(), [])
        now[0] = 131.0
        ev = h.poll()
        self.assertEqual(kinds(ev, hid), ["failed"])
        self.assertIn("30 s", ev[0].why)
        self.assertEqual(kinds(h.poll([("read", MARK, "t")]), hid), ["late"])

    def test_a_refused_socket_is_refused_at_once(self):
        door = FakeDoor(there=True)
        door.ok = False
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox")
        ok, why, _ = h.send(MARK)
        self.assertFalse(ok)
        self.assertIn("refused", why)


class Inbox_without_watch(Base):
    def test_nothing_is_followed_or_told(self):
        door = FakeDoor(there=True)
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox")
        self.assertTrue(h.send(MARK)[0])
        self.assertEqual(door.posted, [MARK])
        self.assertEqual(h.poll([("read", MARK, "t"), ("refused", "Bash", "denied", "t", 3)]), [])
        self.assertEqual(h.open, {})


class HeldDoor(FakeDoor):
    """An inbox whose session holds what it is sent for its user's approval (door.ClaudeCodeDoor.held)."""

    def __init__(self, **kw):
        super().__init__(there=True, **kw)
        self.holding = []

    def held(self):
        out, self.holding = self.holding, []
        return out

    def session_name(self):
        return "the gateway session"


class Held(Base):
    CAUSE = "The sender did not attest its permission mode and this session bypasses prompts."

    def test_a_held_message_is_told_with_the_session_s_name_and_its_own_reason(self):
        door = HeldDoor()
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox", door=door)        # (no watch: still told)
        _, _, hid = h.send(MARK)
        self.assertEqual(h.poll(), [])
        door.holding.append((MARK, self.CAUSE))
        ev = h.poll()
        self.assertEqual(kinds(ev, hid), ["held"])
        self.assertIn("the gateway session is holding my message for approval in its terminal", ev[0].why)
        self.assertIn(self.CAUSE, ev[0].why)
        self.assertEqual(h.poll(), [])                                                   # (told once)

    def test_held_is_not_a_timeout_and_an_approval_later_is_told_as_taken_in_after_all(self):
        now = [100.0]
        door = HeldDoor()
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox", door=door, watch_s=30, clock=lambda: now[0])
        _, _, hid = h.send(MARK)
        door.holding.append((MARK, self.CAUSE))
        self.assertEqual(kinds(h.poll(), hid), ["held"])
        now[0] = 200.0
        self.assertEqual(h.poll(), [])                                                   # (no "failed: no turn within 30 s")
        self.assertEqual(kinds(h.poll([("read", MARK, "t")]), hid), ["late"])

    def test_a_door_with_no_held_notices_is_fine(self):
        h = H.Handoffs({"inbox": H.InboxDriver(FakeDoor(there=True))}, mode="inbox", door=FakeDoor(there=True))
        h.send(MARK)
        self.assertEqual(h.poll(), [])


class Choice(Base):
    def drivers(self, door, cmd=False):
        d = {"inbox": H.InboxDriver(door), "headless": self.headless()}
        if cmd:
            d["command"] = H.CommandDriver("true", session=SID)
        return d

    def test_auto_takes_the_command_when_one_is_set(self):
        self.assertEqual(H.Handoffs(self.drivers(FakeDoor(there=True), cmd=True), door=FakeDoor(there=True)).chosen(), "command")

    def test_auto_takes_the_inbox_while_a_process_holds_the_session(self):
        door = FakeDoor(there=True)
        self.assertEqual(H.Handoffs(self.drivers(door), door=door).chosen(), "inbox")

    def test_auto_takes_headless_when_no_process_holds_it(self):
        door = FakeDoor(there=False)
        h = H.Handoffs(self.drivers(door), door=door)
        self.assertEqual(h.chosen(), "headless")
        p = h.presence(door.present())
        self.assertTrue(p.there)                                    # (a saved session can always be resumed)

    def test_auto_falls_back_to_the_inbox_when_headless_cannot_run(self):
        door = FakeDoor(there=False)
        d = {"inbox": H.InboxDriver(door),
             "headless": H.HeadlessDriver("claude", SID, record=lambda: None, bin=FAKE + ["claude"], env=self.env)}
        h = H.Handoffs(d, door=door)
        self.assertEqual(h.chosen(), "inbox")
        self.assertFalse(h.presence(door.present()).there)

    def test_auto_stays_headless_while_its_own_turn_runs(self):
        self.env["FAKE_SLEEP"] = "0.5"
        door = FakeDoor(there=False)
        h = H.Handoffs(self.drivers(door), door=door)
        h.send(MARK)
        self.until(h, lambda g: "started" in kinds(g))
        door.there = True                                           # (as if its own run showed up as a live process)
        self.assertEqual(h.chosen(), "headless")
        self.assertTrue(h.presence(door.present()).there)


class Codex_choice(Base):
    def test_auto_never_takes_codex_queue_for_a_saved_thread(self):
        """A Codex door is "there" when the thread's rollout exists, not when a process holds it: `codex queue` reaches an idle
        thread only when it is resumed, so auto resumes it."""
        door = FakeDoor(there=True)
        h = H.Handoffs({"inbox": H.InboxDriver(door), "headless": self.headless("codex")}, door=door, inbox_when_live=False)
        self.assertEqual(h.chosen(), "headless")


def cfg(**handoff):
    return config.build({"handoff": handoff}, env={})


class Build(unittest.TestCase):
    def test_the_defaults_keep_the_inbox_and_no_watch(self):
        h = H.build(cfg(), FakeDoor(), SID, lambda: None, platform=l_platform.Linux())
        self.assertEqual((h.mode, h.watch_s), ("inbox", 0.0))       # (what the line did before the hand-off existed)
        self.assertEqual(sorted(h.drivers), ["headless", "inbox"])
        self.assertEqual(H.build(cfg(), FakeDoor(), SID, lambda: None, platform=l_platform.MacOS()).mode, "inbox")

    def test_on_windows_the_default_is_headless(self):
        """(no inbox transport there: system.py; a stand-in Windows, untested on real Windows)"""
        win = l_platform.Windows(env={})
        self.assertEqual(H.default_driver(win), "headless")
        self.assertEqual(H.build(cfg(), FakeDoor(), SID, lambda: None, platform=win).mode, "headless")

    def test_the_settings(self):
        door = FakeDoor()
        h = H.build(cfg(driver="command", command="notify-me --now", watch_s=12.0), door, SID, lambda: None)
        self.assertEqual((h.mode, h.watch_s), ("command", 12.0))
        self.assertEqual(h.drivers["command"].argv, ["notify-me", "--now"])
        h = H.build(cfg(driver="auto", args="--permission-mode auto", program="/opt/claude --x"), door, SID, lambda: None)
        self.assertEqual(h.mode, "auto")
        self.assertEqual(h.drivers["headless"].extra, ["--permission-mode", "auto"])
        self.assertEqual(h.drivers["headless"].bin, ["/opt/claude", "--x"])
        h = H.build(cfg(), door, SID, lambda: None, harness="codex")
        self.assertEqual(h.drivers["headless"].harness, "codex")
        self.assertFalse(h.inbox_when_live)

    def test_the_settings_come_from_their_variables(self):
        self.assertEqual(config.build({}, env={"VOICE_LINE_HANDOFF_DRIVER": "command",
                                               "VOICE_LINE_HANDOFF_WATCH_S": "30"}).handoff.watch_s, 30.0)

    def test_the_command_is_masked_by_check_config(self):
        self.assertEqual(config.effective(cfg(command="send --key secret"))["handoff"]["command"], "<set>")

    def test_bad_settings_stop_the_start(self):
        with self.assertRaises(config.ConfigError):
            cfg(driver="pigeon")
        with self.assertRaises(config.ConfigError):
            cfg(watch_s="soon")
        for c in (cfg(driver="command"), cfg(args="--fork-session")):
            with self.assertRaises(ValueError, msg=c.handoff):
                H.build(c, FakeDoor(), SID, lambda: None)


class Platforms(unittest.TestCase):
    """The hand-off's children as each system starts them (system.py): plain subprocess everywhere, no tmux, no socket."""

    def test_children_start_in_their_own_group(self):
        self.assertEqual(l_platform.Linux().child_options(), {"start_new_session": True})
        self.assertEqual(l_platform.MacOS().child_options(), {"start_new_session": True})
        self.assertEqual(l_platform.Windows().child_options(), {"creationflags": 0x00000200})   # CREATE_NEW_PROCESS_GROUP

    def test_a_command_line_is_split_as_its_system_does(self):
        self.assertEqual(l_platform.MacOS().split_command("notify 'a b' c"), ["notify", "a b", "c"])
        self.assertEqual(l_platform.Linux().split_command('notify "a b" c'), ["notify", "a b", "c"])
        self.assertEqual(l_platform.Windows().split_command(r'"C:\Program Files\oc\oc.exe" agent --to "a b"'),
                         [r"C:\Program Files\oc\oc.exe", "agent", "--to", "a b"])

    def test_the_session_s_folder_is_read_from_its_record_on_any_system(self):
        with tempfile.TemporaryDirectory() as d:
            rec = pathlib.Path(d) / "s.jsonl"
            rec.write_text("\n".join(json.dumps(r) for r in ({"type": "user", "cwd": r"C:\Users\someone\work"},
                                                             {"type": "assistant"}, {"type": "x"})) + "\n")
            self.assertEqual(H.session_cwd(rec), r"C:\Users\someone\work")
            rec.write_text(json.dumps({"type": "user", "cwd": "/home/someone/a"}) + "\n" + json.dumps({"cwd": "/home/someone/b"}) + "\n")
            self.assertEqual(H.session_cwd(rec), "/home/someone/b")        # (the last one: a session can move)
            self.assertIsNone(H.session_cwd(pathlib.Path(d) / "none.jsonl"))


if __name__ == "__main__":
    unittest.main()
