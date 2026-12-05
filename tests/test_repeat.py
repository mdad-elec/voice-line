"""Rule 4: a sentence I have already said on this call is not said again because a turn was superseded or an update
arrived. A replay shaped like a call's first 20 record lines (made-up sentences) on the stand-in fork, as the harshest re-sayer
(FAKE_FORK_RESAY: whatever a note or the list beside an update says the caller did not hear, it says again):
  the pick-up is interrupted by typed words before its first word; my answer to them is in the air, paused by the caller's sound, and
  cut when no words are made out ("I didn't catch that."); an update comes and I say the cut sentence; then the caller's words
  (no repeat of it, whatever kind of turn came between); an update's sentences held while the caller speaks and dropped by the caller's words
  are told to me once with my next turn and said then (nothing lost); nothing I said is said twice.
Run: python -m unittest discover -s tests -p 'test_repeat.py'"""
import collections
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, wait  # noqa: E402

ENV = {"FAKE_FORK_RESAY": "1", "FAKE_FORK_PICKUP_WAIT": "3", "FAKE_FORK_UPDATE_WAIT": "0.4"}
GREETING = "The weather report says light rain today."
ANSWER = "The library opens at nine on Saturdays."
HELD = "The garden has four rows of green beans."


class Mouth:
    """Plays a sentence at once, or (hold) keeps it in the air until released or cut."""

    def __init__(self):
        self.line, self.said, self.hold, self.air = None, [], False, []

    def say(self, e):
        self.said.append(e.text)
        self.line.feed(C.PiecePlaying(e.pid))
        if self.hold:
            self.air.append(e.pid)
        else:
            self.line.feed(C.PiecePlayed(e.pid))

    def release(self):
        self.hold, air, self.air = False, self.air, []
        for pid in air:
            self.line.feed(C.PiecePlayed(pid))

    def close(self, turn): pass
    def cut(self): self.air = []
    def pause(self): pass
    def resume(self): pass
    def duck(self, on): pass


def caller(text):
    return C.CallerTurnEnd(text, "", evidence={"lexical_uncertain": False, "voice_ended_ago": 0.5})


class Line(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.log = self.d / "fork-in.jsonl"
        os.environ["FAKE_FORK_LOG"] = str(self.log)
        self.door = doors.FileDoor(self.d / "door")
        self.line = runtime.Line(runtime.Transcript(self.d / "thread.jsonl"), self.door, records.Follower(self.door.record),
                                talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=self.d / "calls"))
        self.m = Mouth()
        self.m.line, self.line.mouth = self.line, self.m
        self.line.boot()

    def tearDown(self):
        if self.line.call_rec is not None:
            self.line.feed(C.CallEnd("test over"))
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        os.environ.pop("FAKE_FORK_LOG", None)
        self.tmp.cleanup()

    def pump_until(self, cond, secs=6.0):
        t = time.monotonic()
        while not cond() and time.monotonic() - t < secs:
            self.line.pump()
            self.line.poll()
            time.sleep(0.01)
        return cond()

    def settle(self, secs=8.0):
        t, quiet = time.monotonic(), None
        while time.monotonic() - t < secs:
            self.line.pump()
            self.line.poll()
            busy = self.line.fork is not None and (self.line.fork.in_turn or not self.line.from_fork.empty()) or self.line.updates
            if busy:
                quiet = None
            elif quiet is None:
                quiet = time.monotonic()
            elif time.monotonic() - quiet > 0.4:
                return
            time.sleep(0.02)

    def computer_wrote(self, text):
        with open(self.door.record(), "a") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-01-01T10:01:06.000Z",
                                "message": {"content": [{"type": "text", "text": text}]}}) + "\n")

    def lines(self):
        path = self.line.call_rec.path if self.line.call_rec else next(self.d.glob("calls/*.txt"))
        return [ln.split("  ", 1)[1] for ln in path.read_text().splitlines()]

    def said(self):
        return [ln[len("I said: "):] for ln in self.lines() if ln.startswith("I said: ")]

    def sent(self):
        return [json.loads(x)["content"] for x in self.log.read_text().splitlines()] if self.log.exists() else []



class ReplayOfACall(Line):
    def replay(self):
        """The call's first 20 record lines, then the held update of its line 21."""
        self.line.feed(C.CallStart("c000000000000000a"))                         # 1-2: started, pick-up begun
        self.assertTrue(wait(lambda: self.log.exists() and len(self.sent()) >= 1))
        time.sleep(0.2)
        self.m.hold = True                                                      # 3: typed words, during the pick-up
        self.line.feed(C.Typed(f"script: {GREETING}"))
        self.assertTrue(self.pump_until(lambda: GREETING in self.m.said or any(p.text == GREETING for p in self.line.core.pieces)),
                        self.lines())                                           # 4: the pick-up ends unspoken
        self.line.feed(C.NearVoice())                                           # the caller's sound pauses my voice in the air
        self.line.feed(C.HearingUncertain({"reason": "no recognizer produced words for confirmed sound", "clarify": True}))
        self.m.release()                                                        # 5-6: cut before saying; no words made out
        self.settle()
        self.computer_wrote("Reading the notes on the bird count.")           # 7, 9: an update; I say the cut sentence
        self.settle()
        self.line.feed(caller(f"script: {ANSWER} [flag: do]"))                      # 10-18: the caller's words (the repeat in M)
        self.settle()
        self.computer_wrote("Done: the bird count notes are read.")           # 19-20: updates
        self.settle()
        self.computer_wrote(f"Done: {HELD[0].lower() + HELD[1:]}")              # 21: an update held while the caller speaks ...
        self.assertTrue(self.pump_until(lambda: self.line.fork_kind == "update" and self.line.fork.in_turn))
        self.line.feed(C.CallerVoiceOn())
        self.assertTrue(self.pump_until(lambda: any(p.kind == "talk" and p.state == "held" for p in self.line.core.pieces)))
        self.line.feed(caller("script: The kettle is on the stove now."))         # ... and dropped by the caller's next words
        self.settle()
        self.line.feed(C.CallEnd("the caller ended it"))

    def test_the_first_twenty_lines_say_nothing_twice(self):
        self.replay()
        lines = self.lines()
        ended = [i for i, ln in enumerate(lines) if ln.startswith("my turn ended")]
        self.assertLess(lines.index("I did not say: Hello."), ended[0] if ended else len(lines),
                        "the pick-up is let to end (its uncached read is kept); only my cut reply is interrupted")
        self.assertIn("I did not say: Hello.", lines, "nothing of the pick-up is spoken after the caller's words")
        self.assertTrue(any(ln.startswith("I was cut before saying: ") and GREETING in ln for ln in lines), lines)
        self.assertIn("I heard: (sound, no words made out)", lines)
        said = self.said()
        self.assertEqual(said.count(GREETING), 1, lines)
        self.assertIn(ANSWER, said)
        twice = [s for s, n in collections.Counter(said).items() if n > 1]
        self.assertEqual(twice, [], lines)

    def test_a_held_update_dropped_by_callers_words_is_told_once_and_not_lost(self):
        self.replay()
        lines = self.lines()
        self.assertIn(f"I did not say: {HELD}", lines)
        self.assertEqual(self.said().count(HELD), 1, lines)
        told = [t for t in self.sent() if f"never said: «{HELD}»" in t]
        self.assertEqual(len(told), 1, "told once, with my next turn")
        self.assertIn("The kettle is on the stove now.", told[0])

    def test_notes_about_what_caller_did_not_hear_go_with_my_very_next_turn_of_any_kind(self):
        self.replay()
        sent = self.sent()
        cut = [i for i, t in enumerate(sent) if "(call note: the caller cut me off." in t]
        self.assertEqual(len(cut), 1, sent)
        self.assertIn(runtime.UPDATE_HEAD, sent[cut[0]], "the cut note went with the update, the next turn")
        self.assertFalse(any("my answer to it never sounded" in t for t in sent),
                         "my sentence sounded after the caller's typed words: they were answered")


class Pickup_not_interrupted(Line):
    def test_callers_words_during_the_pick_up_wait_for_it_and_are_answered_after_it(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: self.log.exists() and len(self.sent()) >= 1))
        time.sleep(0.2)
        self.line.feed(caller("script: The weather report says light rain on Tuesday."))
        self.assertTrue(self.line.dropping and self.line.caller_waiting, "the caller's words wait for the pick-up")
        self.settle()
        lines = self.lines()
        self.assertNotIn("my turn ended: interrupted", lines)
        self.assertIn("I did not say: Hello.", lines)
        sent = self.sent()
        self.assertIn("never said: «Hello. Here is what is new.»", sent[1])
        self.assertIn("The weather report says light rain on Tuesday.", sent[1])
        self.assertIn("The weather report says light rain on Tuesday.", self.said())
