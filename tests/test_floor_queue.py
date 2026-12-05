"""Updates hold a queue: what results from the working session reaches the copy, and anything the copy says from it starts,
only when the floor is free on both sides: nothing of mine in the mouth, the caller is not speaking, no turn of the caller's is open or
waiting for its reading, and the caller's quiet time since the caller's last voice has passed (the same quiet a sentence of mine waits for).
And a new sentence of mine never starts while a turn of the caller's is open in the hearing, even in a breath of the caller's."""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_hearing import bare_audio  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402
from test_talker_step2 import row_end, row_said, row_user_typed, write  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class Update_waits_for_callers_quiet(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.d.name)
        self.log = d / "fork-in.jsonl"
        os.environ["FAKE_FORK_LOG"] = str(self.log)
        self.door = doors.FileDoor(d / "door")
        self.rec = pathlib.Path(self.door.record())
        write(self.rec, [row_user_typed("please tidy the notes", 0), row_said("Tidied.", 1), row_end(2)])
        (d / "calls").mkdir()
        self.clock = Clock()
        self.line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), self.door, records.Follower(self.door.record),
                                clock=self.clock, talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=d / "calls"))
        self.mouth = Mouth()
        self.mouth.line, self.line.mouth = self.line, self.mouth
        self.line.boot()
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2))
        self.assertTrue(wait(lambda: (self.line.pump(), not self.line.fork.in_turn and self.line.from_fork.empty())[1]))

    def tearDown(self):
        self.line.feed(C.CallEnd("test over"))
        os.environ.pop("FAKE_FORK_LOG", None)
        self.d.cleanup()

    def sent(self):
        return [json.loads(x)["content"] for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def an_update_is_waiting(self):
        write(self.rec, [row_said("The notes are in order.", 3), row_end(4)])
        self.line.poll()
        self.line.update_newest -= 2            # (past the settle time)

    def test_an_update_is_not_delivered_within_callers_quiet_time(self):
        self.clock.t += 5
        self.line.feed(C.CallerVoiceOn())
        self.line.feed(C.CallerVoiceOff())          # (a sound of the caller's that made no turn: the floor is open again)
        self.an_update_is_waiting()
        self.clock.t += C.QUIET_AFTER_CALLER_S / 2
        self.line.poll(), self.line.pump()
        self.assertTrue(self.line.updates, "delivered inside the caller's quiet time")
        self.clock.t += C.QUIET_AFTER_CALLER_S
        self.line.poll(), self.line.pump()
        self.assertFalse(self.line.updates)
        self.assertTrue(wait(lambda: len(self.sent()) == 2))
        self.assertTrue(self.sent()[1].startswith(runtime.UPDATE_HEAD))

    def test_after_a_long_turn_of_callers_the_update_waits_the_long_quiet(self):
        self.clock.t += 5
        self.line.core.long_turn = True
        self.line.feed(C.CallerVoiceOn())
        self.line.feed(C.CallerVoiceOff())
        self.an_update_is_waiting()
        self.clock.t += (C.QUIET_AFTER_CALLER_S + C.LONG_TURN_QUIET_S) / 2
        self.line.poll(), self.line.pump()
        self.assertTrue(self.line.updates)
        self.clock.t += C.LONG_TURN_QUIET_S
        self.line.poll(), self.line.pump()
        self.assertFalse(self.line.updates)
        self.assertTrue(wait(lambda: len(self.sent()) == 2))

    def test_an_update_never_cuts_me_and_waits_behind_my_reply_shown_ahead(self):
        """Design rule: what comes from the terminal never cuts me off; it waits in the queue until I have
        finished speaking. With the reply's text shown ahead (sentences waiting in the mouth), the update still waits for
        all of them to have sounded, and none of them is cut or dropped by it."""
        self.clock.t += 5
        held = []
        self.mouth.say = lambda e: held.append(e)               # (the mouth plays nothing until told)
        for t in ("First of three.", "Second of three.", "Third of three."):
            self.line.feed(C.TalkerSays(t, 9))
        self.an_update_is_waiting()
        self.clock.t += 5
        self.line.poll(), self.line.pump()
        self.assertTrue(self.line.updates, "delivered while my reply was in the mouth")
        self.assertFalse([e for e in self.line.core.entries if e["k"] in ("cut", "unsaid")])
        while held:                                             # the reply sounds, sentence by sentence
            e = held.pop(0)
            self.line.feed(C.PiecePlaying(e.pid))
            self.line.feed(C.PiecePlayed(e.pid))
            if self.line.core.pieces:
                self.line.poll(), self.line.pump()
                self.assertTrue(self.line.updates, "delivered between two sentences of my reply")
        self.assertEqual([e["text"] for e in self.line.core.entries if e["k"] == "me"][-3:],
                         ["First of three.", "Second of three.", "Third of three."])
        self.clock.t += 1
        self.line.poll(), self.line.pump()
        self.assertFalse(self.line.updates)
        self.assertTrue(wait(lambda: len(self.sent()) == 2))

    def test_entries_that_wait_are_kept_and_go_together(self):
        self.clock.t += 5
        self.line.feed(C.CallerVoiceOn())
        self.an_update_is_waiting()
        write(self.rec, [row_said("And the list is shorter.", 5), row_end(6)])
        self.line.poll()
        self.line.update_newest -= 2
        self.line.pump()
        self.assertTrue(self.line.updates)
        self.line.feed(C.CallerVoiceOff())
        self.clock.t += 1.0
        self.line.poll(), self.line.pump()
        self.assertFalse(self.line.updates)
        self.assertTrue(wait(lambda: len(self.sent()) == 2))
        for s in ("The notes are in order.", "And the list is shorter."):
            self.assertIn(s, self.sent()[1])


class No_new_start_while_callers_turn_is_open(unittest.TestCase):
    def audio(self):
        audio, _, _ = bare_audio()
        now = time.monotonic()
        audio.near_voice_at = now - 10
        audio.last_window_at = now
        audio.raw_voice_at = now - 10            # (a breath of the caller's: no voice on the mic just now)
        audio.last_played_at = now - 10          # (a new start, not the next sentence of a reply)
        audio.det = type("D", (), {"open": False})()
        audio.reader_busy = False
        return audio

    def test_nothing_holds_a_start_on_a_free_floor(self):
        self.assertFalse(self.audio()._hold_start())

    def test_callers_open_turn_holds_a_new_start(self):
        a = self.audio()
        a.det.open = True
        self.assertTrue(a._hold_start())

    def test_callers_turn_waiting_for_its_reading_holds_a_new_start(self):
        a = self.audio()
        a.reader_busy = True
        self.assertTrue(a._hold_start())
        b = self.audio()
        b.readings.put_nowait(("pcm", None, 0.0, False))
        self.assertTrue(b._hold_start())

    def test_the_next_sentence_of_a_reply_played_back_to_back_is_not_held_by_it(self):
        a = self.audio()
        a.det.open = True
        a.last_played_at = time.monotonic()
        self.assertFalse(a._hold_start())


if __name__ == "__main__":
    unittest.main()
