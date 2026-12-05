"""The caller's first words during the pick-up. A replay shaped like a call's first seven record lines (made-up sentences)
on the stand-in fork (call started; pick-up begun; the caller's words while the pick-up is still being written; then the caller's sound with
no words made out). Before: the pick-up was interrupted (its read thrown away; "my turn ended" on record line 4). After: the
pick-up ends, nothing of it is spoken, its sentences are recorded as not said and told to me once (with the caller's words), the caller's
words are answered once, and nothing is said twice.
Run: python -m unittest discover -s tests -p 'test_pickup.py'"""
import collections
import pathlib
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from voice_line import core as C  # noqa: E402
from test_talker import wait  # noqa: E402
import test_repeat as R  # noqa: E402

PICKUP = ["Hello.", "Here is what is new."]
WORDS = "script: The weather report says light rain on Tuesday."


class ReplayOfAPickup(R.Line):
    ENV = {"FAKE_FORK_PICKUP_WAIT": "3"}                     # (the pick-up's first word comes 3 s in; no re-sayer)

    def setUp(self):
        self.saved_resay = R.os.environ.pop("FAKE_FORK_RESAY", None)
        super().setUp()
        R.os.environ.pop("FAKE_FORK_RESAY", None)

    def tearDown(self):
        super().tearDown()
        if self.saved_resay is not None:
            R.os.environ["FAKE_FORK_RESAY"] = self.saved_resay

    def test_callers_first_words_during_the_pick_up(self):
        self.line.feed(C.CallStart("c000000000000000b"))                     # 1-2
        self.assertTrue(wait(lambda: self.log.exists() and len(self.sent()) >= 1))
        time.sleep(0.5)
        self.line.feed(R.caller(WORDS))                                           # 3: the caller's words, the pick-up still being written
        self.settle()
        self.line.feed(C.HearingUncertain({"reason": "no recognizer produced words for confirmed sound", "clarify": True}))
        self.settle()                                                         # 5-7: the caller's sound, no words; the timings
        self.line.feed(C.CallEnd("the caller ended it"))
        lines = self.lines()
        self.assertFalse(any(ln.startswith("my turn ended") for ln in lines), lines)
        for s in PICKUP:
            self.assertIn(f"I did not say: {s}", lines)
        said = self.said()
        self.assertFalse(set(PICKUP) & set(said), "nothing of the pick-up is said later")
        self.assertEqual(said.count("The weather report says light rain on Tuesday."), 1, lines)
        self.assertEqual([s for s, n in collections.Counter(said).items() if n > 1], [], lines)
        told = [t for t in self.sent() if "never said: «Hello. Here is what is new.»" in t]
        self.assertEqual(len(told), 1, "told once")
        self.assertIn("The weather report says light rain on Tuesday.", told[0], "with the caller's words")


if __name__ == "__main__":
    unittest.main()


class End_while_waiting(ReplayOfAPickup):
    def test_the_call_ending_while_callers_words_wait_for_the_pick_up_still_posts_the_ended_marker(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: self.log.exists() and len(self.sent()) >= 1))
        time.sleep(0.3)
        self.line.feed(R.caller(WORDS))
        self.assertTrue(self.line.caller_waiting)                               # (the caller's words wait for the pick-up)
        self.line.feed(C.CallEnd("the caller ended it"))
        posts = self.door.posted()
        self.assertRegex(posts[-1], r"^\[my phone call c1 · ended · record .* · last line \d+\]$")
        self.assertIn("call: ended (the caller ended it)", self.lines())
