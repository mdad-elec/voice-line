"""The line's main thread never waits on the copy without a bound, and a copy's reader that fails ends its turn.

Codex runs one process per turn. The caller's words while a Codex turn is open wait in the line (sent when that turn ends), so the
line never blocks on it. Should a turn's end still not come (its reader died silently), sending gives up after
providers.codex.TURN_END_WAIT_S: the stuck turn is ended as died, and the new words run. A reader that crashes logs one line and
ends its turn, as a turn whose process died (run once more if nothing was said; then the copy is down, the caller's words kept).
Claude Code: a reader that crashes logs one line and ends the turn the same way.
Run: python3 -m unittest discover -s tests -p 'test_turn_wait.py'"""
import pathlib
import sys
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line.providers import codex  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_copy_down import Mouth  # noqa: E402
from test_talker import FAKE, wait  # noqa: E402
from test_turn_dies import Fake_codex  # noqa: E402

PICKUP = "It is a calm day."


class Codex_wait(Fake_codex):
    def test_a_turn_end_that_never_comes_releases_the_sender_within_the_bound(self):
        t = self.talker(["slow", "ok"])
        t._read = lambda *a: None                       # (the reader dies silently: this turn's end never comes)
        t.send("the weather is mild today")
        del t._read
        t0 = time.monotonic()
        t.send("the river runs past the old mill")
        self.assertLess(time.monotonic() - t0, codex.TURN_END_WAIT_S + 2.0)
        self.assertGreaterEqual(time.monotonic() - t0, codex.TURN_END_WAIT_S - 0.5)
        self.assertTrue(wait(lambda: self.said))
        self.assertEqual(self.ends[0], "exited")    # (the stuck turn is ended as died, nothing of it said)
        self.assertTrue(wait(lambda: len(self.ends) == 2))
        self.assertEqual((self.ends[1], self.said), ("success", ["It is a calm day."]))

    def test_a_crashing_reader_logs_one_line_and_ends_its_turn(self):
        logs = []
        t = self.talker(["ok"])
        t.log = logs.append
        t._say = lambda text: 1 / 0                 # (the reader crashes on its first message, every time)
        t.send("the weather is mild today")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.ends, ["lost"])       # (run once more, crashed again: the copy is down)
        self.assertFalse(t.alive)
        self.assertEqual(len([x for x in logs if "reader failed" in x]), 2, logs)
        self.assertFalse(t.in_turn)


class QuietDoor(doors.FileDoor):
    """A test door whose session record stays empty: the markers are taken, but no answer row is written, so no session
    update turn ever starts and the fake Codex's scripted plan is used by the pick-up and the caller's words alone."""

    def post(self, text):
        self.sent = getattr(self, "sent", []) + [text]
        return True, ""


class Codex_line(Fake_codex):
    def line(self, plan):
        self.plan.write_text(" ".join(plan))
        door = QuietDoor(self.d / "door")
        cfg = claude.TalkerConfig(command=None, calls_dir=self.d / "calls",
                                    make=lambda call, s, e, lg, tool, usage, tag: codex.CodexForkTalker(
                                        "parent-1", "m", "prompt", s, e, log=lg, on_tool=tool, on_usage=usage, on_tag=tag))
        line = runtime.Line(runtime.Transcript(self.d / "thread.jsonl"), door, records.Follower(door.record), talker=cfg)
        m = Mouth()
        m.line, line.mouth = line, m
        line.boot()
        line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (line.pump(), PICKUP in m.said and not line.fork.in_turn and not line.turn_open)[1]))
        return line, m

    def test_callers_words_during_an_open_codex_turn_never_block_the_line(self):
        line, m = self.line(["ok", "talkslow", "ok"])
        line.feed(C.CallerTurnEnd("the weather is mild today", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (line.pump(), line.poll(), "One part." in m.said)[2]))
        self.assertTrue(line.fork.in_turn)          # (its answer has sounded; the turn ends two seconds later)
        t0 = time.monotonic()
        line.feed(C.CallerTurnEnd("the river runs past the old mill", evidence={"lexical_uncertain": False}))
        self.assertLess(time.monotonic() - t0, 0.5)
        river = lambda: [i for i, r in enumerate(self.runs()) if "the river runs past the old mill" in r[-1]]  # noqa: E731
        self.assertTrue(wait(lambda: (line.pump(), line.poll(), river())[2], 10))
        self.assertEqual(river(), [2])              # (sent once, as the turn after the open one ended)
        self.assertTrue(set(m.said) <= set(C.LINES.values()) | {PICKUP, "One part."}, m.said)

    def test_words_queued_at_hang_up_are_kept_and_go_in_once_at_the_next_call(self):
        line, m = self.line(["ok", "talkslow", "ok"])
        line.feed(C.CallerTurnEnd("the weather is mild today", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (line.pump(), line.poll(), "One part." in m.said)[2]))
        line.feed(C.CallerTurnEnd("the river runs past the old mill", evidence={"lexical_uncertain": False}))
        line.feed(C.CallerTurnEnd("the hedge is green", evidence={"lexical_uncertain": False}))
        self.assertTrue(line.caller_waiting)            # (both wait for the open turn)
        line.feed(C.CallEnd("the caller ended it"))
        got = {e["uid"]: e["state"] for e in line.core.entries if e["k"] == "got"}
        self.assertEqual((got.get("p2"), got.get("p3")), ("failed", "failed"))   # (the thread says they did not go in)
        self.assertEqual(line.core.holding, ["u2", "u3"])
        m.said.clear()
        line.feed(C.CallStart("c2"))
        both = lambda: [r[-1] for r in self.runs() if "[voice line ·" in r[-1]  # noqa: E731
                        and ("the river runs past the old mill" in r[-1] or "the hedge is green" in r[-1])]
        self.assertTrue(wait(lambda: (line.pump(), line.poll(), both())[2], 10))
        for _ in range(10):
            line.pump(); line.poll(); time.sleep(0.05)
        sent = both()
        self.assertEqual(len(sent), 1, sent)
        self.assertLess(sent[0].index("the river runs past the old mill"), sent[0].index("the hedge is green"))
        self.assertEqual(sum(x == C.LINES["back"] for x in m.said), 1, m.said)

    def test_session_updates_wait_while_a_turns_end_is_not_in_yet(self):
        line, m = self.line(["ok", "ok"])
        sent = []
        line.fork.send = sent.append                # (what would go to the copy)
        line.updates, line.update_newest = ["[10:00:00Z] wrote: the shelf is tidy"], 0.0
        line.turn_open = True                       # (a turn's process is done, its end not pumped yet)
        line._deliver_updates()
        self.assertEqual(sent, [])
        line.turn_open = False
        line._deliver_updates()
        self.assertEqual(len(sent), 1)
        self.assertIn("the shelf is tidy", sent[0])

    def test_a_crashing_reader_keeps_callers_words_with_existing_sentences_only(self):
        line, m = self.line(["ok", "ok", "ok"])
        line.fork._say = lambda text: 1 / 0
        t0 = time.monotonic()
        line.feed(C.CallerTurnEnd("the weather is mild today", evidence={"lexical_uncertain": False}))
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertTrue(wait(lambda: (line.pump(), line.poll(), C.LINES["away"] in m.said)[2]))
        self.assertEqual([x for x in m.said if x != PICKUP], [C.LINES["away"]])
        self.assertEqual(line.core.holding, ["u1"])


class Silent_turn(Fake_codex):
    """A turn whose process goes silent without dying is ended after providers.codex.QUIET_S / providers.claude.QUIET_S with no output of
    any kind, as one whose process died (here the bound is shortened)."""

    def setUp(self):
        super().setUp()
        self.old_quiet, codex.QUIET_S = codex.QUIET_S, 1.0

    def tearDown(self):
        codex.QUIET_S = self.old_quiet
        super().tearDown()

    def test_codex_silent_turn_is_run_once_more(self):
        t = self.talker(["hang", "ok"])
        t.send("the weather is mild today")
        self.assertTrue(wait(lambda: self.ends, 10))
        self.assertEqual((self.ends, self.said), (["success"], ["It is a calm day."]))
        self.assertEqual(len(self.runs()), 2)

    def test_codex_silent_twice_puts_the_copy_down(self):
        t = self.talker(["hang", "hang"])
        t.send("the weather is mild today")
        self.assertTrue(wait(lambda: self.ends, 10))
        self.assertEqual((self.ends, self.said), (["lost"], []))
        self.assertFalse(t.alive)

    def test_claude_silent_turn_ends_as_died(self):
        old, claude.QUIET_S = claude.QUIET_S, 1.0
        logs, ends = [], []
        t = claude.ForkTalker(FAKE, on_sentence=lambda s: None, on_turn_end=ends.append, log=logs.append)
        try:
            t.start()
            t0 = time.monotonic()
            t.send("the clock hangs on the wall")
            self.assertTrue(wait(lambda: ends, 10))
            self.assertLess(time.monotonic() - t0, 5.0)
            self.assertEqual(ends, ["exited"])
            self.assertFalse(t.alive)
            self.assertEqual(len([x for x in logs if "no output" in x]), 1, logs)
        finally:
            claude.QUIET_S = old
            t.stop()


class Claude_reader(unittest.TestCase):
    def test_a_crashing_reader_logs_one_line_and_ends_the_turn(self):
        logs, ends = [], []
        t = claude.ForkTalker(FAKE, on_sentence=lambda s: 1 / 0, on_turn_end=ends.append, log=logs.append)
        t.start()
        try:
            t.send("the weather is mild today")
            self.assertTrue(wait(lambda: ends))
            self.assertEqual(ends, ["exited"])
            self.assertFalse(t.in_turn)
            self.assertEqual(len([x for x in logs if "reader failed" in x]), 1, logs)
        finally:
            t.stop()


if __name__ == "__main__":
    unittest.main()
