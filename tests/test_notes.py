"""What the copy writes that is not for the caller.
1. A note in square brackets is never spoken, whatever its length (a 461-character note was read aloud: an open bracket past
   400 characters used to count as ordinary text). An opening bracket silences the voice until its closing bracket; one that
   never closes silences the rest of the reply. The note stays in the copy's own record as written.
2. The task notices Claude Code queues into a new copy's first turn (its parent's background agent "failed", its shells
   "stopped") are about the copy's own new process: the pick-up note says so, and the line speaks no claim that work stopped.
   (A stand-in cannot prove what a real model says: the real-model behaviour is not proven by these tests.)
Run: python -m unittest discover -s tests -p 'test_notes.py'"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
import fake_fork  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402
from test_talker_step2 import row_end, row_said, row_user_typed, write  # noqa: E402

NOTE_461 = "[Not spoken. " + ("internal id xxxx0000 and the file path /x/y/z, " * 10)[:447] + "]"
assert len(NOTE_461) == 461


def speak(*chunks, final=True):
    said, tags = [], []
    sp = claude.Speech(said.append, tags.append)
    for c in chunks:
        sp.feed(c)
    sp.end(final)
    return said, tags


class Notes_never_spoken(unittest.TestCase):
    def test_a_461_character_note_is_not_spoken(self):
        self.assertEqual(speak("I'm on it. " + NOTE_461 + " It will take a minute."),
                         (["I'm on it.", "It will take a minute."], []))

    def test_a_5000_character_note_is_not_spoken(self):
        note = "[" + ("x. " * 2000)[:4998] + "]"
        self.assertEqual(len(note), 5000)
        self.assertEqual(speak("Yes. " + note + " Done."), (["Yes.", "Done."], []))

    def test_a_note_split_across_chunks_at_every_position(self):
        text = "Before. " + NOTE_461 + " After."
        for i in range(len(text) + 1):
            self.assertEqual(speak(text[:i], text[i:]), (["Before.", "After."], []), i)
        for i in range(0, len(text) + 1, 7):             # (three chunks: every cut around both brackets)
            for j in range(i, len(text) + 1, 11):
                self.assertEqual(speak(text[:i], text[i:j], text[j:])[0], ["Before.", "After."], (i, j))
        edge = [k for k in range(len(text) + 1) if abs(k - text.index("[")) <= 2 or abs(k - text.index("]")) <= 2]
        for i in edge:
            for j in edge:
                if i <= j:
                    self.assertEqual(speak(text[:i], text[i:j], text[j:])[0], ["Before.", "After."], (i, j))

    def test_a_flag_tag_split_at_every_position_is_still_a_tag(self):
        text = "Ok. [flag: do] Next."
        for i in range(len(text) + 1):
            self.assertEqual(speak(text[:i], text[i:]), (["Ok.", "Next."], ["flag: do"]), i)

    def test_nested_brackets_are_one_note(self):
        self.assertEqual(speak("Yes. [a note [with an inner part] and more] Then this."), (["Yes.", "Then this."], []))
        self.assertEqual(speak("Yes. [a [b [c] d] e] Then [x [y]] this."), (["Yes.", "Then this."], []))
        self.assertEqual(speak("[silent] [a [b] c]"), ([], []))

    def test_an_unclosed_bracket_silences_the_rest_of_the_reply(self):
        self.assertEqual(speak("First. [a note that never ends. Second sentence. ", "Third. [nested] Fourth."), (["First."], []))
        self.assertEqual(speak("First. [open", " and more", final=False), (["First."], []))

    def test_an_unclosed_bracket_does_not_carry_into_the_next_reply(self):
        said, tags = [], []
        sp = claude.Speech(said.append, tags.append)
        sp.feed("One. [never closed")
        sp.end()
        sp.feed("Two. [flag: do]")
        sp.end()
        self.assertEqual((said, tags), (["One.", "Two."], ["flag: do"]))

    def test_speech_before_and_after_a_note_is_spoken_in_order(self):
        self.assertEqual(speak("One. Two " + NOTE_461 + "three. Four. ", "[short] Five."),
                         (["One.", "Two three.", "Four.", "Five."], []))

    def test_a_flag_after_a_long_note_is_still_seen(self):
        self.assertEqual(speak("I'll do it. " + NOTE_461 + " [flag: do]"), (["I'll do it."], ["flag: do"]))


class Line(unittest.TestCase):
    """The line with the stand-in fork (its own record: FAKE_FORK_TRANSCRIPT)."""
    ENV = {}

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.d.name)
        self.log, self.own = d / "fork-in.jsonl", d / "copy-record.jsonl"
        self.env = {"FAKE_FORK_LOG": str(self.log), "FAKE_FORK_TRANSCRIPT": str(self.own), **self.ENV}
        os.environ.update(self.env)
        self.door = doors.FileDoor(d / "door")
        self.rec = pathlib.Path(self.door.record())
        write(self.rec, [row_user_typed("please build the thing", 0), row_said("Built it.", 1), row_end(2)])
        (d / "calls").mkdir()
        self.line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), self.door, records.Follower(self.door.record),
                                talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=d / "calls"))
        self.mouth = Mouth()
        self.mouth.line, self.line.mouth = self.line, self.mouth
        self.line.boot()

    def tearDown(self):
        self.line.feed(C.CallEnd("test over"))
        for k in self.env:
            os.environ.pop(k, None)
        self.d.cleanup()

    def sent(self):
        return [json.loads(x)["content"] for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def replies(self):
        return [json.loads(x)["reply"] for x in self.own.read_text().splitlines()] if self.own.exists() else []

    def record(self):
        return next(pathlib.Path(self.d.name).glob("calls/call-*.txt")).read_text()

    def said_lines(self):
        return "\n".join(ln for ln in self.record().splitlines() if f"  {runtime.SAID}: " in ln)


class Notes_on_the_line(Line):
    def test_a_long_note_is_not_voiced_and_stays_in_the_copys_own_record(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2))
        self.line.feed(C.CallerTurnEnd("script: I'm on it. " + NOTE_461 + " It will take a minute.",
                                    evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (self.line.pump(), self.mouth.said[-1:])[1] == ["It will take a minute."]), self.mouth.said)
        self.assertEqual(self.mouth.said[-2:], ["I'm on it.", "It will take a minute."])
        self.assertNotIn("internal id", " ".join(self.mouth.said))
        self.assertNotIn("internal id", self.said_lines())                  # (not written as said)
        self.assertTrue(wait(lambda: any(NOTE_461 in r for r in self.replies())), "the note as written, whole")

    def test_an_unclosed_note_silences_the_rest_and_stays_in_the_copys_own_record(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2))
        reply = "Yes. [a note that never ends. Then words."
        self.line.feed(C.CallerTurnEnd("script: " + reply, evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (self.line.pump(), any(reply in r for r in self.replies()))[1]))
        self.assertTrue(wait(lambda: (self.line.pump(), self.mouth.said[-1:])[1] == ["Yes."]), self.mouth.said)
        for _ in range(20):
            self.line.pump()
        self.assertNotIn("Then words.", " ".join(self.mouth.said))


class Start_notices(Line):
    ENV = {"FAKE_FORK_START_NOTICES": "1"}

    def test_the_pick_up_note_carries_the_fact_about_start_notices(self):
        note = runtime.pickup_note("c1", pathlib.Path(self.d.name) / "calls", "/none", None)
        self.assertIn(runtime.START_NOTICES_FACT, note)
        for s in ("background tasks, agents or shells", "is about my own new process on this call",
                  "says nothing about the work at the computer", "cannot see from here",
                  "only from my memory up to this call", "(at the computer, since the last update",
                  "I do not report such notices to the caller as events"):
            self.assertIn(s, runtime.START_NOTICES_FACT)
        self.assertLess(note.index(runtime.START_NOTICES_FACT), note.index(runtime.PICKUP_RULE))
        for word in ("copy", "fork", "talker", "orchestrator", "working session"):  # (one mind: no other party named)
            self.assertNotIn(word, runtime.START_NOTICES_FACT)

    def test_a_first_turn_carrying_start_notices_speaks_no_claim_that_work_stopped(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2), self.mouth.said)
        self.assertEqual(self.mouth.said, ["Hello.", "Here is what is new."])
        self.assertIn(runtime.START_NOTICES_FACT, self.sent()[0])
        for _ in range(20):
            self.line.pump()
        heard = " ".join(self.mouth.said) + self.said_lines()
        for s in ("stopped", "restarted", "failed", "didn't finish", "task-notification"):
            self.assertNotIn(s, heard)
        self.assertTrue(any(t == "user" for _, t, _ in self.line.fork.trace), "the notices came out as user messages")

    def test_the_stand_in_does_report_them_without_the_fact(self):
        # (the stand-in is a real test of the line only if, told nothing, it does say the work stopped)
        saved = runtime.START_NOTICES_FACT
        runtime.START_NOTICES_FACT = "(nothing about notices.)"
        try:
            self.line.feed(C.CallStart("c1"))
            self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2), self.mouth.said)
            self.assertEqual(self.mouth.said[-1], fake_fork.STOPPED)
        finally:
            runtime.START_NOTICES_FACT = saved


if __name__ == "__main__":
    unittest.main()
