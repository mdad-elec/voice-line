"""The line over the hand-off (line.py + handoff.py): a hand-off that does not start a turn is never silent. Its real reason goes
into the call record and, as an update, to the talker, which says it at once (the call of 2026-11-30: three hand-offs lost
without a word, and the talker could only guess). A failure with no call open is told at the next pick-up.
Run: python3 -m unittest tests.test_line_handoff"""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import door as l_door  # noqa: E402
from voice_line import handoff as H  # noqa: E402
from voice_line import line as l_line  # noqa: E402
from voice_line import record as l_record  # noqa: E402
from voice_line.providers import claude as l_talker  # noqa: E402
from test_talker import FAKE, Mouth  # noqa: E402

HARNESS = [sys.executable, str(HERE / "fake_harness.py")]
HOOK = "PreToolUse:Bash hook error: The run is no longer active."


def wait(cond, secs=8.0):
    t0 = time.monotonic()
    while not cond() and time.monotonic() - t0 < secs:
        time.sleep(0.02)
    return cond()


class WrappedDoor(l_door.FileDoor):
    """A session whose inbox takes a message in and starts a turn, but whose harness refuses every tool of that turn."""

    def post(self, text):
        rows = [{"type": "queue-operation", "operation": "enqueue", "timestamp": "t", "content": text},
                {"type": "user", "timestamp": "t", "isSidechain": False, "origin": {"kind": "peer"},
                 "message": {"role": "user", "content": "Another Claude session sent a message:\n" + text}},
                {"type": "assistant", "timestamp": "t", "isSidechain": False, "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": "toolu_9", "name": "Bash", "input": {"command": "ls"}}]}},
                {"type": "user", "timestamp": "t", "isSidechain": False, "permissionDecision": {"decision": "reject", "source": "hook"},
                 "message": {"role": "user", "content": [{"type": "tool_result", "is_error": True, "tool_use_id": "toolu_9",
                                                          "content": HOOK}]}}]
        with self.path.open("a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        return True, ""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def line(self, door, handoff, talker=True):
        cfg = l_talker.TalkerConfig(command=lambda c: FAKE, calls_dir=self.d / "calls") if talker else None
        ln = l_line.Line(l_line.Transcript(self.d / "thread.jsonl"), door, l_record.Follower(door.record), talker=cfg,
                         handoff=handoff)
        m = Mouth(); m.line, ln.mouth = ln, m
        self.sent = []
        real = ln._send_fork

        def spy(text, kind, **kw):
            self.sent.append((kind, text))
            return real(text, kind, **kw)
        ln._send_fork = spy
        return ln, m

    def look(self, ln):
        ln.poll()
        ln.pump()

    def record(self):
        return next(self.d.glob("calls/*.txt")).read_text()

    def start(self, ln, m):
        ln.boot()
        ln.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.look(ln), len(m.said))[1] >= 1))

    def flag(self, ln, m):
        n = len(m.said)
        ln.feed(C.CallerTurnEnd("please flag this and do it", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (self.look(ln), "flag raised: do" in self.record())[1]))
        return n


class Talker(Base):
    def failing_command(self):
        env = dict(os.environ, FAKE_MODE="error")
        cmd = " ".join(f"'{x}'" for x in HARNESS + ["command"])
        return H.Handoffs({"command": H.CommandDriver(cmd, session="s1", env=env)}, mode="command", has_record=lambda: False,
                          watch_s=30)

    def test_a_failed_hand_off_is_told_to_the_talker_with_its_reason_and_said(self):
        door = l_door.FileDoor(self.d / "door")
        ln, m = self.line(door, self.failing_command())
        self.start(ln, m)
        self.flag(ln, m)
        self.assertTrue(wait(lambda: (self.look(ln), "gateway not reachable" in " ".join(m.said))[1]), m.said)
        rec = self.record()
        self.assertIn("hand-off: failed: the hand-off command failed (exit status 3)", rec)
        updates = [t for k, t in self.sent if k == "update"]
        self.assertTrue(any("did not go through" in t and "gateway not reachable" in t for t in updates), updates)

    def test_tools_refused_in_the_turn_the_inbox_started_are_told_with_the_harness_s_words(self):
        door = WrappedDoor(self.d / "door")
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox", door=door, watch_s=30)
        ln, m = self.line(door, h)
        self.start(ln, m)
        self.flag(ln, m)
        self.assertTrue(wait(lambda: (self.look(ln), HOOK in self.record())[1]))
        self.assertIn("its tools were refused", self.record())
        self.assertTrue(wait(lambda: (self.look(ln), any(HOOK in t for k, t in self.sent if k == "update"))[1]))

    def test_a_hand_off_that_starts_a_turn_is_noted_and_not_told(self):
        door = l_door.FileDoor(self.d / "door")                     # (its record shows each post read)
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox", door=door, watch_s=30)
        ln, m = self.line(door, h)
        self.start(ln, m)
        self.flag(ln, m)
        self.assertTrue(wait(lambda: (self.look(ln), "hand-off: taken in" in self.record())[1]), self.record())
        self.assertFalse(any("did not go through" in t for k, t in self.sent))

    def test_a_failure_with_no_call_open_is_told_at_the_next_pick_up(self):
        door = l_door.FileDoor(self.d / "door")
        ln, m = self.line(door, self.failing_command())
        self.start(ln, m)
        ln.feed(C.CallEnd("the caller ended it"))                             # (the ended marker fails after the call)
        self.assertTrue(wait(lambda: (ln.poll(), ln.handoff_untold)[1]))
        ln.feed(C.CallStart("c2"))
        pickup = [t for k, t in self.sent if k == "pickup"][-1]
        self.assertIn("did not go through", pickup)
        self.assertIn("gateway not reachable", pickup)
        self.assertEqual(ln.handoff_untold, [])


class No_watch(Base):
    def test_with_the_defaults_the_markers_go_through_the_door_as_before(self):
        """(handoff.build with the default settings: the inbox, no watch; nothing new is said in the call)"""
        from voice_line import config
        door = l_door.FileDoor(self.d / "door")
        h = H.build(config.build({}, env={}), door, "s1", door.record)
        ln, m = self.line(door, h)
        self.start(ln, m)
        self.flag(ln, m)
        self.assertTrue(any("· do ·" in t for t in door.posted()))
        self.assertNotIn("hand-off", self.record())
        self.assertFalse(any("did not go through" in t for k, t in self.sent))


class Orchestra(Base):
    def test_markers_skip_the_hand_off_and_the_talkers_messages_take_it(self):
        """(orchestra mode: no working session of the line's own; session.id's messages go through the hand-off)"""
        door = l_door.FileDoor(self.d / "door")
        target = l_door.FileDoor(self.d / "target")
        h = H.Handoffs({"inbox": H.InboxDriver(target)}, mode="inbox", door=target)
        cfg = l_talker.TalkerConfig(command=lambda c: FAKE, calls_dir=self.d / "calls")
        ln = l_line.Line(l_line.Transcript(self.d / "thread.jsonl"), door, l_record.Follower(door.record), talker=cfg,
                         handoff=h, handoff_markers=False)
        ln.boot()
        ln.feed(C.CallStart("c1"))
        self.assertTrue(any("· started ·" in t for t in door.posted()))
        self.assertEqual(target.posted(), [])
        self.assertEqual(ln.send_to_session("stop the build"), (True, ""))
        self.assertEqual(target.posted(), ["stop the build"])


class HeldDoor(l_door.FileDoor):
    """A session that bypasses prompts and holds what the line sends for its user's approval: nothing is read."""

    def post(self, text, priority=None):
        self.holding = getattr(self, "holding", []) + [(text, "The sender did not attest its permission mode.")]
        return True, ""

    def held(self):
        out, self.holding = getattr(self, "holding", []), []
        return out


class Held_by_the_session(Base):
    def test_a_held_hand_off_is_told_to_the_talker_as_a_fact_never_silence(self):
        door = HeldDoor(self.d / "door")
        h = H.Handoffs({"inbox": H.InboxDriver(door)}, mode="inbox", door=door)
        ln, m = self.line(door, h)
        self.start(ln, m)
        self.flag(ln, m)
        self.assertTrue(wait(lambda: (self.look(ln), any("holding my message for approval in its terminal" in t
                                                          for k, t in self.sent if k == "update"))[1]), self.sent)
        self.assertIn("hand-off: held:", self.record())


if __name__ == "__main__":
    unittest.main()
