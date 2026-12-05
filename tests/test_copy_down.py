"""The copy is down while the working session is there: the caller's words are kept, never re-sent in a loop.

A failed pass to the copy is not the working session going away. While no copy is running the caller's words are kept (the caller hears the
first-absence sentence once, "Kept." for each later one); nothing is re-sent while it stays down; when a copy runs again the
kept words go in exactly once and the caller hears the "I'm back" sentence once. No copy is restarted within a call: the next call's
copy takes them. Polled 5 times a second for 10 s on a fake clock, with a stand-in fork and a stand-in session (always there).
Run: python3 -m unittest discover -s tests -p 'test_copy_down.py'"""
import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, wait  # noqa: E402

AWAY, KEPT, BACK = C.LINES["away"], C.LINES["kept"], C.LINES["back"]
ONE, TWO = "the garden has three tall trees", "the river runs past the old mill"
POLLS = 50


class Mouth:
    def __init__(self):
        self.said = []

    def say(self, e):
        self.said.append(e.text)
        self.line.feed(C.PiecePlaying(e.pid))
        self.line.feed(C.PiecePlayed(e.pid))

    def __getattr__(self, name):            # close / cut / pause / resume / duck: nothing to do
        return lambda *a, **k: None


class Copy_down(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.log = self.d / "fork.log"
        self.now = [1000.0]
        self.copy_ok = True
        door = doors.FileDoor(self.d / "door")

        def command(call):
            if not self.copy_ok:
                return [str(self.d / "no-such-copy")]
            return ["env", f"FAKE_FORK_LOG={self.log}", *FAKE]
        self.line = runtime.Line(runtime.Transcript(self.d / "thread.jsonl"), door, records.Follower(door.record),
                                clock=lambda: self.now[0],
                                talker=claude.TalkerConfig(command=command, calls_dir=self.d / "calls"))
        self.mouth = Mouth()
        self.mouth.line, self.line.mouth = self.line, self.mouth
        self.line.boot()

    def tearDown(self):
        if self.line.fork is not None:
            self.line.fork.stop()
        self.tmp.cleanup()

    def caller(self, text):
        self.now[0] += 1.0
        self.line.feed(C.CallerTurnEnd(text, evidence={"lexical_uncertain": False}))

    def record_lines(self):
        return sum(len(p.read_text().splitlines()) for p in self.d.glob("calls/*.txt"))

    def poll(self):
        """POLLS looks at the line; -> (thread lines, call-record lines) written meanwhile, after the first look (which may
        still play what was owed and notice a copy that died)."""
        self.now[0] += 0.5
        self.line.poll()
        self.line.pump()
        t, r = len(self.line.core.entries), self.record_lines()
        for _ in range(POLLS):
            self.now[0] += 0.2
            self.line.poll()
            self.line.pump()
        return len(self.line.core.entries) - t, self.record_lines() - r

    def fixed(self):
        return [t for t in self.mouth.said if t in C.LINES.values()]

    def delivered(self, text):
        """How many of the copy's turns carried these words as the caller's (the pick-up note may quote an earlier call's record)."""
        if not self.log.exists():
            return 0
        turns = [json.loads(x)["content"] for x in self.log.read_text().splitlines()]
        return sum(text in t for t in turns if "[voice line ·" in t)

    def kept_then_down(self):
        self.caller(ONE)
        self.assertEqual(self.poll(), (0, 0))         # nothing is re-sent or written again while the copy stays down
        self.caller(TWO)
        self.assertEqual(self.poll(), (0, 0))
        self.assertEqual(self.fixed(), [AWAY, KEPT])

    def comes_back(self):
        self.line.feed(C.CallEnd("the caller ended it"))
        self.copy_ok, self.mouth.said = True, []
        self.now[0] += 5.0
        self.line.feed(C.CallStart("c2"))
        self.assertTrue(wait(lambda: (self.line.pump(), self.delivered(ONE))[1] >= 1))
        self.poll()
        self.assertEqual(self.fixed(), [BACK])
        self.assertEqual((self.delivered(ONE), self.delivered(TWO)), (1, 1))
        back = [e for e in self.line.core.entries if e["k"] == "post" and e.get("back")]
        self.assertEqual([e.get("call") for e in back], ["c2"])        # (the kept words' post is stamped with the call it went in on)
        heard = [x for p in self.d.glob("calls/*-c2.txt") for x in p.read_text().splitlines() if "I heard:" in x]
        self.assertEqual((sum(ONE in x for x in heard), sum(TWO in x for x in heard)), (1, 1))

    def test_a_the_copy_cannot_start_while_the_session_is_there(self):
        self.copy_ok = False
        self.line.feed(C.CallStart("c1"))
        self.assertIsNone(self.line.fork)
        self.kept_then_down()
        self.assertEqual(self.delivered(ONE), 0)

    def test_b_the_copy_dies_mid_call(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), self.line.fork.alive and not self.line.fork.in_turn)[1]))
        self.line.fork.stop()
        self.assertTrue(wait(lambda: not self.line.fork.alive))
        self.kept_then_down()
        self.assertEqual(self.delivered(ONE), 0)

    def test_c_the_copy_comes_back_at_the_next_call(self):
        self.copy_ok = False
        self.line.feed(C.CallStart("c1"))
        self.kept_then_down()
        self.comes_back()

    def test_c_after_the_copy_died(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), self.line.fork.alive and not self.line.fork.in_turn)[1]))
        self.line.fork.stop()
        self.assertTrue(wait(lambda: not self.line.fork.alive))
        self.kept_then_down()
        self.comes_back()


class Second_call_in_the_same_absence(unittest.TestCase):
    """What the caller hears on a second call while the absence lasts: the copy being down is told exactly as the working session
    being away (today: the first-absence sentence is not said again; "Kept." only)."""

    def run_two_calls(self, **sim):
        from test_core import Sim
        s = Sim(**sim)
        s.caller("the garden has three tall trees")
        s.feed(C.CallEnd("the caller ended it"), 1.0)
        s.feed(C.CallStart("c2"), 5.0)
        s.caller("the river runs past the old mill")
        return s.said

    def test_real_absence(self):
        self.assertEqual(self.run_two_calls(there=False), [AWAY, KEPT])

    def test_copy_down_is_told_the_same(self):
        self.assertEqual(self.run_two_calls(copy=False), self.run_two_calls(there=False))


if __name__ == "__main__":
    unittest.main()
