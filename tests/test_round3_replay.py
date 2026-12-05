"""Round 3: a recorded call's shape, replayed through the core: every utterance with words is delivered to the copy. The
call is synthetic (neutral sentences in the thread file's own row format: single readings, disagreeing pairs, a continuation,
sounds with no words), 10 utterances in all. In the first real call 7 of 10 utterances never reached the session; here every
utterance with words must end typed (taken in by the copy).
Run: python3 -m unittest discover -s tests -p 'test_round3_replay.py'
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402
from test_core import Sim  # noqa: E402

# the rows of one call in the thread file's format: k = "caller" is an utterance of the caller
CALL = [
    {"k": "caller", "call": "c1", "text": "Please look at the failing build first."},
    {"k": "caller", "call": "c1", "text": "And then tell me what changed in the config.", "other": "And then tell me what changed in the conflict.", "uncertain": True},
    {"k": "caller", "call": "c1", "unread": True, "reason": "no words"},
    {"k": "caller", "call": "c1", "text": "Keep the change small, one file if you can."},
    {"k": "caller", "call": "c1", "text": "That is fine for the first part, now the second part.", "more": True},
    {"k": "caller", "call": "c1", "text": "The second part is the shorter one, only the heading."},
    {"k": "caller", "call": "c1", "text": "Good.", "other": "Food.", "uncertain": True},
    {"k": "caller", "call": "c1", "unread": True, "reason": "noise"},
    {"k": "caller", "call": "c1", "text": "Summarise what you did when it is finished."},
    {"k": "caller", "call": "c1", "text": "Thanks, that is all for now."},
]


class The_recorded_call_replayed(unittest.TestCase):
    def test_every_utterance_with_words_is_delivered(self):
        caller = [r for r in CALL if r["k"] == "caller"]
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        s.feed(C.Presence(True))
        for r in caller:
            s.feed(C.CallerVoiceOn(), 1.0)
            if r.get("unread"):
                s.feed(C.HearingUncertain({"reason": r.get("reason", ""), "clarify": True}), 1.0)
            else:
                ev = {"lexical_uncertain": bool(r.get("uncertain"))}
                s.feed(C.CallerTurnEnd(r["text"], r.get("other", ""), evidence=ev, more=bool(r.get("more"))), 1.0)
            for _ in range(3):
                s.feed(C.Tick(), 1.0)
        s.receive_all()
        ends = s.endings()
        worded = [f"u{i + 1}" for i, r in enumerate(caller) if not r.get("unread")]
        undelivered = [u for u in worded if ends.get(u) != "typed"]
        self.assertEqual(undelivered, [], ends)
        self.assertEqual(len(worded), 8)
        self.assertFalse(any(t.startswith("I heard") for t in s.said))


if __name__ == "__main__":
    unittest.main()
