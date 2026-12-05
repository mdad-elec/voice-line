"""(2026-11-29) A reply that arrives after the caller has moved on is never spoken; the copy answers once, knowing
both. And nothing is spoken after the call ended; a reply still pending is written to the call transcript as not said."""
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
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402


def caller(text):
    return C.CallerTurnEnd(text, evidence={"lexical_uncertain": False})


class Core_supersede(unittest.TestCase):
    def setUp(self):
        self.c = C.Core()
        self.c.step(C.CallStart("c1"), 0.0)
        self.c.step(C.Presence(True), 0.0)
        self.c.step(C.Copy(True), 0.0)

    def test_held_reply_that_never_sounded_is_dropped_when_caller_speaks_again(self):
        c = self.c
        c.step(C.CallerVoiceOn(), 1.0)                          # (the caller is speaking: the talker's sentences are held)
        c.step(C.TalkerSays("Old answer one.", 1), 1.1)
        c.step(C.TalkerSays("Old answer two.", 1), 1.2)
        self.assertTrue(all(p.state == "held" for p in c.pieces))
        out = c.step(caller("something new"), 2.0)
        self.assertEqual([p for p in c.pieces if p.refs == ["t1"]], [])
        self.assertTrue(any(isinstance(e, C.ToTalker) for e in out))
        self.assertFalse(any(isinstance(e, C.Say) and "Old answer" in e.text for e in out))
        self.assertTrue(any(e["k"] == "unsaid" and "Old answer one." in e["texts"] for e in c.entries))

    def test_a_reply_that_had_begun_to_sound_is_told_as_a_cut(self):
        c = self.c
        out = c.step(C.TalkerSays("First sentence.", 1), 5.0)
        say = next(e for e in out if isinstance(e, C.Say))
        c.step(C.PiecePlaying(say.pid), 5.1)
        c.step(C.PiecePlayed(say.pid), 5.5)
        c.step(C.CallerVoiceOn(), 5.6)
        c.step(C.TalkerSays("Second sentence.", 1), 5.7)
        out = c.step(caller("wait"), 6.5)
        cut = [e for e in out if isinstance(e, C.TalkerCut)]
        self.assertEqual(len(cut), 1)
        self.assertEqual(cut[0].heard, ("First sentence.",))
        self.assertEqual(cut[0].unheard, ("Second sentence.",))


class Line_late(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.log = d / "in.jsonl"
        os.environ["FAKE_FORK_LOG"] = str(self.log)
        self.door = doors.FileDoor(d / "door")
        self.line = runtime.Line(runtime.Transcript(d / "t.jsonl"), self.door, records.Follower(self.door.record),
                                talker=claude.TalkerConfig(command=lambda c: FAKE, calls_dir=d / "calls"))
        self.m = Mouth(); self.m.line, self.line.mouth = self.line, self.m
        self.line.boot()
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.m.said))[1] >= 2))
        self.d = d

    def tearDown(self):
        if self.line.call_rec is not None:
            self.line.feed(C.CallEnd("over"))
        os.environ.pop("FAKE_FORK_LOG", None)
        self.tmp.cleanup()

    def sent(self):
        return [json.loads(x)["content"] for x in self.log.read_text().splitlines()]

    def transcript(self):
        return next(self.d.glob("calls/*.txt")).read_text()

    def test_caller_moves_on_before_the_reply_sounds_it_is_never_spoken_and_the_copy_answers_both(self):
        self.line.feed(caller("give me the slow one"))
        time.sleep(0.2)
        self.line.pump()
        self.assertEqual(len(self.m.said), 2, "nothing of the slow reply yet")
        self.line.feed(caller("and what about the backups"))
        self.assertTrue(wait(lambda: (self.line.pump(), self.m.said[-2:])[1] == ["I heard you.", "Here is my answer."], 5), self.m.said)
        time.sleep(1.2)
        self.line.pump()
        self.assertNotIn("Here is the slow answer.", self.m.said)
        last = self.sent()[-1]
        self.assertIn("my answer to it never sounded", last)
        self.assertIn("give me the slow one", last)
        self.assertIn("and what about the backups", last)
        self.assertIn("  superseded: ", self.transcript())

    def test_a_turn_still_answering_keeps_its_own_numbers_when_callers_next_words_arrive(self):
        """The caller's next words arrive while the copy is still answering (its reply is sounding): the copy takes them and
        answers after this reply. The sentences and the end that still come from the running turn count for it, not
        for the caller's new words (numbers only: what is said and when is unchanged)."""
        ends, real = [], self.line.telemetry.turn_end
        self.line.telemetry.turn_end = lambda ft, sub, at: (ends.append((ft, sub)), real(ft, sub, at))
        n = len(self.m.said)
        self.line.feed(caller("long"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.m.said) > n)[1], 5))
        running = self.line.fork_turn
        self.line.feed(caller("and what about the backups"))
        new = self.line.fork_turn
        self.assertEqual(new, running + 1)
        tm = self.line.telemetry
        self.assertTrue(wait(lambda: (self.line.pump(), tm.by_fork[running].ended is not None)[1], 20), ends)
        self.assertIn((running, "success"), ends)
        self.assertNotIn(new, [ft for ft, _ in ends])
        self.assertIsNone(tm.by_fork[new].ended, "the running turn's end is not the caller's new words' end")
        self.assertIsNone(tm.by_fork[new].first_sentence, "the running turn's sentences are not the caller's new words' answer")
        self.assertEqual(list(self.line.unended), [])

    def test_nothing_is_spoken_after_the_hang_up_and_the_pending_reply_is_written_as_not_said(self):
        self.line.feed(caller("give me the slow one"))
        time.sleep(0.2)
        self.line.pump()
        n = len(self.m.said)
        self.line.feed(C.CallEnd("the caller hung up"))
        time.sleep(1.2)
        self.line.pump()
        self.assertEqual(len(self.m.said), n)
        self.assertIn("I did not say: (a reply was still being written when the call ended)", self.transcript())


if __name__ == "__main__":
    unittest.main()
