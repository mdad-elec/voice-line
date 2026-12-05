"""The fork talker, step 2: F the working session's entries to the fork, G the pick-up turn, H the talker's tools.
Run: python3 -m unittest discover -s tests -p 'test_talker_step2.py'"""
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
from test_talker import FAKE, Mouth, wait  # noqa: E402

T = "2026-11-28T10:00:0{}.000Z"


def row_user_typed(text, s=0):
    return {"type": "user", "timestamp": T.format(s), "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def row_said(text, s=1, tool=None):
    content = [{"type": "text", "text": text}]
    if tool:
        content.append({"type": "tool_use", "id": tool[0], "name": tool[1], "input": tool[2]})
    return {"type": "assistant", "timestamp": T.format(s), "message": {"content": content}}


def row_result(tid, text, s=2):
    return {"type": "user", "timestamp": T.format(s), "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]}}


def row_end(s=3):
    return {"type": "system", "subtype": "turn_duration", "timestamp": T.format(s)}


def write(path, rows):
    with open(path, "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


class Record_facts(unittest.TestCase):
    def test_a_result_names_its_tool_and_carries_its_line_in_the_record(self):
        with tempfile.TemporaryDirectory() as d:
            rec = pathlib.Path(d) / "r.jsonl"
            write(rec, [row_end(0)])
            f = records.Follower(lambda: rec)
            f.poll()
            write(rec, [row_said("running", tool=("t1", "Bash", {"command": "ls"})), row_result("t1", "a\nb")])
            facts = f.poll()
            self.assertEqual([x[0] for x in facts], ["said", "step", "result"])
            self.assertEqual(facts[1][5], 2)
            self.assertEqual(facts[2][1:3], ("Bash", "a\nb"))
            self.assertEqual(facts[2][4], 3)

    def test_presence_is_callers_last_typed_message_and_the_reply_caller_saw(self):
        with tempfile.TemporaryDirectory() as d:
            rec = pathlib.Path(d) / "r.jsonl"
            write(rec, [row_user_typed("first", 0), row_said("one", 1), row_end(2), row_user_typed("second ask", 3),
                        row_said("the answer", 4), row_end(5), row_said("later work, unseen", 6), row_end(7)])
            p = records.presence_point(rec, block=64)
            self.assertEqual(p["typed"], "second ask")
            self.assertEqual(p["seen_at"], T.format(5))
            self.assertEqual(p["seen_said"], "the answer")


class Update_lines(unittest.TestCase):
    def test_labelled_and_large_results_by_reference_never_summarised(self):
        self.assertEqual(runtime.update_line(("said", "Tests pass.", T.format(1)), "/r"), "[10:00:01Z] wrote: Tests pass.")
        big = "x\n" * 1000
        u = runtime.update_line(("result", "Read", big, T.format(2), 77), "/r.jsonl")
        self.assertIn("read it at /r.jsonl line 77", u)
        self.assertNotIn("xx", u)
        self.assertTrue(runtime.UPDATE_HEAD.startswith("(at the computer, since the last update, I wrote and did the following."))
        self.assertIn("None of it has been spoken on this call", runtime.UPDATE_HEAD)


class Silence(unittest.TestCase):
    def test_the_silent_mark_is_never_spoken(self):
        said = []
        sp = claude.Speech(said.append)
        for chunk in ["[sil", "ent]"]:
            sp.feed(chunk)
        sp.end(final=True)
        self.assertEqual(said, [])
        sp.feed("[silent]. Sorry, one thing. ")
        sp.end(final=True)
        self.assertEqual(said, ["Sorry, one thing."])


class Line_with_fork(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.d.name)
        self.log = d / "fork-in.jsonl"
        os.environ["FAKE_FORK_LOG"] = str(self.log)
        os.environ["FAKE_FORK_TOOL"] = "1"
        self.door = doors.FileDoor(d / "door")
        self.rec = pathlib.Path(self.door.record())
        write(self.rec, [row_user_typed("please build the thing", 0), row_said("Built it.", 1), row_end(2)])
        (d / "calls").mkdir()
        (d / "calls" / "call-20261127T000000Z-old.txt").write_text(
            "00:00:00.000Z  call: started\n00:00:01.000Z  I heard: how is it going\n00:00:02.000Z  I said: All good.\n")
        self.line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), self.door, records.Follower(self.door.record),
                                talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=d / "calls"))
        self.mouth = Mouth()
        self.mouth.line, self.line.mouth = self.line, self.mouth
        self.line.boot()

    def tearDown(self):
        self.line.feed(C.CallEnd("test over"))
        os.environ.pop("FAKE_FORK_LOG", None)
        os.environ.pop("FAKE_FORK_TOOL", None)
        self.d.cleanup()

    def sent(self):
        return [json.loads(x)["content"] for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def settle(self, secs=0.3):
        import time
        t = time.monotonic()
        while time.monotonic() - t < secs:
            self.line.pump()
            time.sleep(0.01)

    def test_the_pick_up_turn_is_first_and_says_where_caller_left_and_what_caller_heard(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), self.mouth.said)[1] == ["Hello.", "Here is what is new."]), self.mouth.said)
        first = self.sent()[0]
        self.assertIn("the call has started", first)
        self.assertIn("please build the thing", first)
        self.assertIn("Built it.", first)
        self.assertIn("I said: All good.", first)
        text = next(pathlib.Path(self.d.name).glob("calls/call-*-c1.txt")).read_text()
        self.assertIn("my tool: Read", text)

    def test_session_entries_reach_the_fork_between_turns_coalesced_and_labelled(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2))
        write(self.rec, [row_said("Running the tests.", 3, tool=("t9", "Bash", {"command": "pytest"})), row_result("t9", "12 passed", 4),
                         row_said("The tests passed.", 5), row_end(6)])
        self.line.poll()
        self.line.update_newest -= 2            # (past the settle time)
        self.line.poll()
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.sent()))[1] == 2))
        upd = self.sent()[1]
        self.assertTrue(upd.startswith(runtime.UPDATE_HEAD))
        for s in ("wrote: Running the tests.", "step Bash:", "result of Bash: 12 passed", "wrote: The tests passed."):
            self.assertIn(s, upd)
        self.assertTrue(wait(lambda: (self.line.pump(), self.mouth.said[-1:])[1] == ["The tests passed."]))

    def test_the_working_sessions_own_answer_is_never_spoken_in_talker_mode(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2))
        self.line.feed(C.CallerTurnEnd("hello there", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 4))
        write(self.rec, [row_said("Here is my long answer from the desk.", 3), row_end(4)])
        self.line.poll()
        self.settle()
        self.assertNotIn("Here is my long answer from the desk.", " ".join(self.mouth.said))
        self.assertFalse(any(e.get("k") == "reply" for e in self.line.core.entries))

    def test_no_delivery_while_caller_speaks(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.mouth.said))[1] == 2))
        self.settle()
        self.line.feed(C.CallerVoiceOn())
        write(self.rec, [row_said("Done.", 3), row_end(4)])
        self.line.poll()
        self.line.update_newest -= 2
        self.settle()
        self.assertEqual(len(self.sent()), 1)
        self.line.feed(C.CallerVoiceOff())
        self.settle()
        self.assertEqual(len(self.sent()), 2)
        self.settle()
        self.assertEqual(len(self.mouth.said), 2, "an update with nothing to say is not spoken")

    def test_callers_words_during_the_pick_up_interrupt_it_and_go_next(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: len(self.sent()) == 1))
        self.line.feed(C.CallerTurnEnd("hello, what is going on", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (self.line.pump(), len(self.sent()))[1] == 2))
        self.assertIn("what is going on", self.sent()[1])
        self.assertTrue(wait(lambda: (self.line.pump(), self.mouth.said[-2:])[1] == ["I heard you.", "Here is my answer."]))


if __name__ == "__main__":
    unittest.main()
