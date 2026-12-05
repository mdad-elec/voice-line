"""A reply's refs are the copy's turn ("t3"), and the copy's turns count from 1 again at every call while the thread keeps
every call. What the caller heard of a reply is what sounded on THIS call: a sentence an earlier call's turn of the same number
spoke is never told to the copy as heard now."""
import pathlib
import sys
import types
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import line as runtime  # noqa: E402


def caller(text):
    return C.CallerTurnEnd(text, evidence={"lexical_uncertain": False})


def played_call(c, call, t0, text, turn):
    """One call on which the copy's reply of `turn` sounded in full."""
    c.step(C.CallStart(call), t0)
    out = c.step(C.TalkerSays(text, turn), t0 + 1.0)
    say = next(e for e in out if isinstance(e, C.Say))
    c.step(C.PiecePlaying(say.pid), t0 + 1.1)
    c.step(C.PiecePlayed(say.pid), t0 + 2.0)
    c.step(C.CallEnd("over"), t0 + 3.0)


class Refs_are_per_call(unittest.TestCase):
    def setUp(self):
        self.c = C.Core()
        self.c.step(C.Presence(True), 0.0)
        self.c.step(C.Copy(True), 0.0)
        played_call(self.c, "c1", 0.0, "An earlier sentence about the weather.", 2)
        self.c.step(C.CallStart("c2"), 100.0)

    def test_a_reply_that_never_sounded_is_not_said_not_a_cut(self):
        c = self.c
        c.step(C.CallerVoiceOn(), 101.0)                        # (the caller is speaking: the copy's sentence is held)
        c.step(C.TalkerSays("A new sentence about the garden.", 2), 101.1)
        out = c.step(caller("something else"), 102.0)
        self.assertEqual([e for e in out if isinstance(e, C.TalkerCut)], [])
        mine = [e for e in c.entries if e.get("call") == "c2" and e["k"] in ("cut", "unsaid")]
        self.assertEqual([e["k"] for e in mine], ["unsaid"])

    def test_a_cut_in_the_air_tells_only_what_sounded_on_this_call(self):
        c = self.c
        out = c.step(C.TalkerSays("A new sentence about the garden.", 2), 101.0)
        say = next(e for e in out if isinstance(e, C.Say))
        c.step(C.PiecePlaying(say.pid), 101.1)
        c.step(C.CallerVoiceOn(), 101.5)
        out = c.step(caller("something else"), 102.5)
        cut = [e for e in out if isinstance(e, C.TalkerCut)]
        self.assertEqual(len(cut), 1)
        self.assertEqual(cut[0].heard, ())
        self.assertEqual(cut[0].unheard, ("A new sentence about the garden.",))

    def test_callers_words_are_unanswered_when_only_an_earlier_call_spoke_that_turn(self):
        line = types.SimpleNamespace(core=self.c)
        self.assertFalse(runtime.Line._answered(line, 2))
        out = self.c.step(C.TalkerSays("A new sentence about the garden.", 2), 101.0)
        say = next(e for e in out if isinstance(e, C.Say))
        self.c.step(C.PiecePlaying(say.pid), 101.1)
        self.c.step(C.PiecePlayed(say.pid), 102.0)
        self.assertTrue(runtime.Line._answered(line, 2))


if __name__ == "__main__":
    unittest.main()
