"""copy.fallback: the talker's provider says its usage limit is reached mid-call; the next talker takes the call over with
the call so far, says it switched, and the next calls start on it for fallback_hold_s."""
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
from voice_line.orchestra import talker as OT  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402


class Fallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.door = doors.FileDoor(self.d / "door")
        self.made = []

    def tearDown(self):
        self.tmp.cleanup()

    def line(self, fallbacks):
        def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag):
            self.made.append(call)
            return claude.ForkTalker(FAKE, on_sentence, on_end, log=lg, on_tool=on_tool, on_usage=on_usage, on_tag=on_tag)
        fb = tuple((label, make) for label in fallbacks)
        ln = runtime.Line(runtime.Transcript(self.d / "thread.jsonl"), self.door, records.Follower(self.door.record),
                          talker=claude.TalkerConfig(command=lambda c: FAKE, calls_dir=self.d / "calls", fallbacks=fb))
        m = Mouth(); m.line, ln.mouth = ln, m
        ln.boot()
        ln.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (ln.pump(), len(m.said))[1] >= 2))
        return ln, m

    def record(self):
        return next(self.d.glob("calls/*.txt")).read_text()

    def test_a_usage_limit_hands_the_call_to_the_fallback(self):
        ln, m = self.line(["codex:gpt-test"])
        ln.feed(C.CallerTurnEnd("hitlimit please check the tests", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (ln.pump(), "I switched talkers." in " ".join(m.said))[1]))
        self.assertEqual(self.made, ["c1"])
        self.assertEqual(ln.talker_idx, 1)
        rec = self.record()
        self.assertIn("usage limit reached: switching to codex:gpt-test", rec)
        self.assertIn("my turn ended: limited", rec)
        self.assertNotIn("my turn ended: exited", rec)                # (the replaced talker's own end is not this call's)
        self.assertTrue(ln.fork.alive)
        ln.feed(C.CallEnd("the caller ended it"))
        self.assertEqual(ln._talker_index(), 1)          # (the next call starts on the fallback, within the hold)
        ln.limited_at -= ln.talker.fallback_hold_s + 1
        self.assertEqual(ln._talker_index(), 0)          # (after it: the first talker again)

    def test_no_fallback_left_is_said_in_the_record(self):
        ln, m = self.line([])
        ln.feed(C.CallerTurnEnd("hitlimit please", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (ln.pump(), "no fallback talker is left" in self.record())[1]))
        ln.feed(C.CallEnd("the caller ended it"))


class Parsing(unittest.TestCase):
    def test_limit_texts(self):
        for t in ("Claude AI usage limit reached|1800000000", "You've hit your session limit · resets 3pm",
                  "You exceeded your current quota", "Error: 429 rate_limit_error"):
            self.assertTrue(claude.is_limit(t), t)
        for t in ("", None, "Overloaded", "the tests failed"):
            self.assertFalse(claude.is_limit(t), t)

    def test_fallback_entries(self):
        logs = []
        got = OT.fallback_talkers(["codex:gpt-x", "agy:gemini-4-neon-medium", "bogus:model", "claude", f"claude:{'sonnet'}"], logs.append)
        self.assertNotIn(("bogus", "model"), got)
        self.assertTrue(any("bogus:model" in x for x in logs))
        self.assertTrue(any("'claude'" in x for x in logs))


if __name__ == "__main__":
    unittest.main()
