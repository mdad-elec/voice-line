"""Round 9 item 2 (mechanics, no behaviour change the caller can hear except less silence): the copy's sentences that are waiting
together go to the mouth as ONE turn, so the first sentence is synthesised alone and played at once while
the rest is synthesised behind it on the same voice stream (no wait for each sentence to finish before the next is made).
What is said, and what a barge-in tells the copy the caller did not hear, are unchanged.
Run: python3 -m unittest discover -s tests -p 'test_reply_stream.py'"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402
from test_core import Sim, asked, talk  # noqa: E402

REPLY = "It failed because the disk was full. I cleared it. Then I reran it and it passed."


def answer(s):
    asked(s, "the weather is mild today")
    s.hold_mouth = True
    return talk(s, REPLY)


class One_turn_for_the_answer(unittest.TestCase):
    def test_all_sentences_go_to_the_mouth_as_one_turn(self):
        s = Sim()
        out = answer(s)
        says = [e for e in out if isinstance(e, C.Say)]
        self.assertEqual([e.text for e in says], ["It failed because the disk was full.", "I cleared it.",
                                                   "Then I reran it and it passed."])
        self.assertEqual(len({e.turn for e in says}), 1)
        closes = [e for e in out if isinstance(e, C.CloseSpeech)]
        self.assertEqual([c.turn for c in closes], [says[0].turn])
        self.assertGreater(out.index(closes[0]), out.index(says[-1]))

    def test_a_barge_in_tells_the_copy_the_unheard_rest_from_the_cut_sentence(self):
        s = Sim()
        out = answer(s)
        pids = [e.pid for e in out if isinstance(e, C.Say)]
        s.feed(C.PiecePlaying(pids[0]))
        s.feed(C.PiecePlayed(pids[0]))
        s.feed(C.PiecePlaying(pids[1]))
        s.feed(C.NearVoice())
        s.feed(C.CallerVoiceOn())
        out = s.feed(C.CallerTurnEnd("a moment please", evidence={"lexical_uncertain": False}), 1.0)
        cuts = [e for e in out if isinstance(e, C.TalkerCut)]
        self.assertEqual([(c.heard, c.unheard) for c in cuts],
                         [(("It failed because the disk was full.",), ("I cleared it.", "Then I reran it and it passed."))])


if __name__ == "__main__":
    unittest.main()
