"""One mind in two seats. With the stand-in fork (tests/fake_fork.py) and a stand-in working session (door.FileDoor).
  A first person at every joint: the call record, the update heading, the markers, the notes; nothing names another party
  B one answer to one ask: each update carries my own sentences on this call beside it, from the call record
  C the flag is a tag in my reply's own text, [flag: do|decided|direction], seen as it streams and never spoken
  D first words first: a look-up before my first spoken sentence is a timing fact in the turn's timing line
  E no text inside square brackets is ever spoken
Run: python -m unittest discover -s tests -p 'test_one_mind.py'"""
import json
import os
import pathlib
import re
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from voice_line.providers import codex  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402

OTHER_PARTIES = re.compile(r"\b(talker|copy|session|sessions|computer side|working record|agent|fork)\b", re.I)
SECOND_PERSON = re.compile(r"\b(you|your|yours|yourself)\b", re.I)
OLD_LABELS = ("  he: ", "  talker said: ", "  talker cut: ", "  talker not said: ", "  talker tool: ", "  talker superseded: ",
              "  talker turn: ", "  update to talker: ", "  pick-up turn: ")


def caller(text, other=""):
    return C.CallerTurnEnd(text, other, evidence={"lexical_uncertain": bool(other), "voice_ended_ago": 0.5})


class Call(unittest.TestCase):
    """One call on the line with the stand-in fork; what went to the fork is logged."""

    def setUp(self):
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
        self.line.feed(C.CallStart("c1"))
        self.settle()

    def tearDown(self):
        if self.line.call_rec is not None:
            self.line.feed(C.CallEnd("test over"))
        os.environ.pop("FAKE_FORK_LOG", None)
        self.tmp.cleanup()

    def settle(self, secs=8.0):
        """Until the fork is idle, nothing is queued and no update waits (an update goes 1 s after its last entry)."""
        t = time.monotonic()
        quiet = None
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

    def say(self, text, other=""):
        n = len(self.m.said)
        self.line.feed(caller(text, other))
        self.settle()
        return self.m.said[n:]

    def record(self):
        return self.line.call_rec.path.read_text() if self.line.call_rec else next(self.d.glob("calls/*.txt")).read_text()

    def sent(self):
        return [json.loads(x)["content"] for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def computer_wrote(self, text):
        with open(self.door.record(), "a") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-11-29T07:00:00.000Z",
                                "message": {"content": [{"type": "text", "text": text}]}}) + "\n")


# ---------------------------------------------------------------------------------------------------------------- A
class A_first_person(Call):
    def test_the_call_record_reads_as_my_own(self):
        self.say("script: Okay, I will look at that. [flag: do]", other="script: okay i will look at that")
        self.line.feed(C.CallEnd("the caller ended it"))
        text = self.record()
        self.assertIn("  I heard: script: Okay, I will look at that.", text)
        self.assertIn("  I also heard: script: okay i will look at that", text)
        self.assertIn("  I said: Okay, I will look at that.", text)
        self.assertIn("  flag raised: do", text)
        for old in OLD_LABELS:
            self.assertNotIn(old, text)
        labels = {ln.split("  ", 1)[1].split(":", 1)[0] for ln in text.splitlines()}
        self.assertFalse({x for x in labels if OTHER_PARTIES.search(x)}, labels)

    def test_markers_say_my_phone_call_and_the_kind(self):
        self.say("script: Done deal. [flag: decided]")
        self.line.feed(C.CallEnd("the caller ended it"))
        posts = self.door.posted()
        path = str(next(self.d.glob("calls/*.txt")))
        self.assertEqual(posts[0], f"[my phone call c1 · started · record {path} · from line 1]")
        self.assertTrue(any(re.fullmatch(rf"\[my phone call c1 · decided · read {re.escape(path)} lines 1-\d+\]", p) for p in posts), posts)
        self.assertRegex(posts[-1], rf"^\[my phone call c1 · ended · record {re.escape(path)} · last line \d+\]$")

    def test_nothing_the_line_writes_to_the_phone_seat_names_another_party_or_says_you(self):
        self.say("hello there")
        self.computer_wrote("Done: the backups ran.")
        self.settle()
        self.line.feed(C.CallerVoiceOn())                # (a cut note and an unanswered note, too)
        self.say("give me the slow one")
        self.say("and the other thing")
        for text in self.sent():
            own = re.sub(r"«[^»]*»", "", text)                                   # (quoted words: the caller's, or mine as said)
            own = own.replace(runtime.PHONE_RULE, "")                             # (the rule names the parties it forbids)
            lines = own.splitlines()
            own = "\n".join(ln for i, ln in enumerate(lines)
                            if "] wrote: " not in ln and not (i and lines[i - 1].startswith("[voice line")) and not ln.startswith("[voice line"))
            self.assertFalse(OTHER_PARTIES.search(own), own)
            self.assertFalse(SECOND_PERSON.search(own), own)
        self.assertTrue(any(t.startswith(runtime.UPDATE_HEAD) for t in self.sent()))

    def test_the_rule_forbids_naming_another_party(self):
        for name in ("\"session\"", "\"talker\"", "\"copy\"", "\"computer side\"", "\"agent\""):
            self.assertIn(name, runtime.PHONE_RULE)
        self.assertIn("never name another party", runtime.PHONE_RULE)

    def test_callers_words_are_not_labelled_typed_to_the_session(self):
        self.say("hello there")
        rows = [r for r in self.line.core.screen()["rows"] if r["who"] == "caller"]
        self.assertTrue(rows)
        self.assertFalse(any(r.get("typed_to_session") for r in rows))


class A_prompt(unittest.TestCase):
    def test_the_prompt_describes_the_two_seats_in_the_first_person(self):
        text = (HERE.parent / "voice_line" / "prompts" / "phone.md").read_text()
        self.assertTrue(text.startswith("# I am on a phone call now"))
        body = re.sub(r"\"[^\"]*\"|`[^`]*`|«[^»]*»", "", text)       # (quoted examples and forbidden names are not addresses)
        self.assertFalse(SECOND_PERSON.search(body), SECOND_PERSON.findall(body)[:5])
        self.assertIn("flag: direction from", text)
        self.assertIn("noted for the design", text)


# ---------------------------------------------------------------------------------------------------------------- B
class B_one_answer(Call):
    def test_the_update_carries_my_own_sentences_since_the_flag_with_their_marks(self):
        self.say("hello there")                                       # (before the flag: not placed beside)
        self.say("script: Water the ferns first, then the herbs. [flag: do]")
        self.computer_wrote("Done: water the ferns first, then the herbs.")
        self.settle()
        upd = [t for t in self.sent() if t.startswith(runtime.UPDATE_HEAD)][-1]
        self.assertIn(runtime.BESIDE_HEAD, upd)
        self.assertIn("- heard: «Water the ferns first, then the herbs.»", upd)
        self.assertNotIn("«I heard you.»", upd, "only since the turn that raised the flag")
        self.assertTrue(upd.endswith(runtime.UPDATE_RULE))

    def test_an_update_repeating_my_answer_adds_only_the_new_fact(self):
        # (the shape of one turn: I answered at once and raised the flag; the computer's note repeated my answer
        #  and added one new fact; then a second note only repeated it)
        said = self.say("script: Water the ferns first, then the herbs. [flag: do]")
        self.assertEqual(said, ["Water the ferns first, then the herbs."])
        n = len(self.m.said)
        self.computer_wrote("Done: water the ferns first, then the herbs.")
        self.computer_wrote("Done: the herbs are on the windowsill now.")
        self.settle()
        self.assertEqual(self.m.said[n:], ["The herbs are on the windowsill now."])
        n = len(self.m.said)
        self.computer_wrote("Done: the herbs are on the windowsill now.")
        self.settle()
        self.assertEqual(self.m.said[n:], [], "a note that only repeats what I said is silent")
        self.assertIn("2 of my sentences beside them", self.record())

    def test_with_no_flag_the_last_few_sentences_go_beside(self):
        for i in range(3):
            self.say(f"script: Answer {i} one. Answer {i} two.")
        self.computer_wrote("Done: something new.")
        self.settle()
        upd = [t for t in self.sent() if t.startswith(runtime.UPDATE_HEAD)][-1]
        beside = [ln for ln in upd.splitlines() if ln.startswith("- ")]
        self.assertEqual(len(beside), runtime.BESIDE_LAST)
        self.assertEqual(beside[-1], "- heard: «Answer 2 two.»")


# ---------------------------------------------------------------------------------------------------------------- C
class C_flag_tag(Call):
    def markers(self, kind=None):
        return [p for p in self.door.posted() if re.search(r"· (do|decided|direction) · read ", p) and (kind is None or f"· {kind} ·" in p)]

    def test_tag_at_the_end_is_not_spoken_and_posts_its_marker(self):
        said = self.say("script: Okay, I will change that. [flag: do]")
        self.assertEqual(said, ["Okay, I will change that."])
        self.assertEqual(len(self.markers("do")), 1)

    def test_tag_at_the_start_and_speech_follows(self):
        said = self.say("script: [flag: decided] Noted, that is settled.")
        self.assertEqual(said, ["Noted, that is settled."])
        self.assertEqual(len(self.markers("decided")), 1)

    def test_direction_from_a_cited_line_covers_the_whole_stretch(self):
        self.say("script: Let us walk through it.")
        self.say("script: Agreed so far.")
        self.say("script: Then that is the shape. [flag: direction from 2]")
        m = self.markers("direction")
        self.assertEqual(len(m), 1)
        self.assertRegex(m[0], r"lines 2-\d+\]$")

    def test_a_malformed_tag_is_a_fault_line_and_no_marker(self):
        said = self.say("script: Sure. [flag: maybe]")
        self.assertEqual(said, ["Sure."])
        self.assertEqual(self.markers(), [])
        self.assertIn("  fault: a flag tag that is not one of do, decided, direction: [flag: maybe]; no marker", self.record())

    def test_two_tags_in_one_reply_give_one_marker_the_last_kind_and_a_fault_line(self):
        said = self.say("script: [flag: do] Yes, and that is my decision too. [flag: decided]")
        self.assertEqual(said, ["Yes, and that is my decision too."])
        self.assertEqual(len(self.markers()), 1)
        self.assertEqual(len(self.markers("decided")), 1)
        self.assertIn("  fault: two flags in one reply; the last kind counts (do -> decided)", self.record())

    def test_a_tag_in_a_sentence_cut_by_callers_voice_still_posts(self):
        # (the tag streamed, then the caller's voice cut the reply before the sentence ended: the order was given before the cut)
        self.line.fork_turn += 1
        self.line.from_fork.put(("tag", "flag: do"))
        self.line.from_fork.put(("end", "interrupted"))
        self.line.pump()
        self.assertEqual(len(self.markers("do")), 1)
        self.assertIn("  flag raised: do", self.record())

    def test_the_tag_in_an_unfinished_sentence_is_seen_and_nothing_of_it_spoken(self):
        said, tags = [], []
        sp = claude.Speech(said.append, tags.append)
        for chunk in ("I will start on it now and ", "[fl", "ag: d", "o] then I", " will tell"):
            sp.feed(chunk)
        sp.end(final=False)                         # (cut)
        self.assertEqual((said, tags), ([], ["flag: do"]))

    def test_tags_split_across_chunks(self):
        said, tags = [], []
        sp = claude.Speech(said.append, tags.append)
        for chunk in ("Ok. [fl", "ag: dir", "ection from 3", "] Next one.", " Done"):
            sp.feed(chunk)
        sp.end()
        self.assertEqual(said, ["Ok.", "Next one.", "Done"])
        self.assertEqual(tags, ["flag: direction from 3"])
        self.assertEqual(runtime.parse_flag(tags[0]), ("direction", 3))
        self.assertIsNone(runtime.parse_flag("flag: later"))

    def test_the_codex_seat_sees_the_same_tags(self):
        said, tags = [], []
        t = codex.CodexForkTalker("P", "m", "", said.append, lambda s: None, on_tag=tags.append)
        t._say("I will do it. [flag: do]")
        self.assertEqual((said, tags), (["I will do it."], ["flag: do"]))

    def test_no_flag_tool_anywhere(self):
        self.assertFalse((HERE.parent / "l_flag_mcp.py").exists())
        self.assertNotIn("flag_session", " ".join(claude.fork_command("s", "m")))
        self.assertNotIn("lflag", " ".join(codex.turn_config("m", "p")))


# ---------------------------------------------------------------------------------------------------------------- D
class D_first_words(Call):
    def timing(self):
        return [ln for ln in self.record().splitlines() if "  timing: heard" in ln]

    def test_a_look_up_before_my_first_word_is_a_timing_fact_not_a_fault(self):
        self.say("toolfirst please check")
        self.say("hello there")
        t = self.timing()
        self.assertIn("first tool before first word: yes", t[-2])
        self.assertIn("first tool before first word: no", t[-1])
        self.assertNotIn("  fault: ", self.record())
        self.assertIn("  my tool: Read", self.record())


# ---------------------------------------------------------------------------------------------------------------- E
class E_never_spoken(unittest.TestCase):
    def speak(self, *chunks, final=True):
        said, tags = [], []
        sp = claude.Speech(said.append, tags.append)
        for c in chunks:
            sp.feed(c)
        sp.end(final)
        return said, tags

    def test_a_note_before_a_tool_call_is_not_spoken(self):
        self.assertEqual(self.speak("[decision: pass it on.] ", "Clear: a chat is yours or shared."),
                         (["Clear: a chat is yours or shared."], []))

    def test_silent_anywhere_leaves_nothing(self):
        self.assertEqual(self.speak("[silent]."), ([], []))
        self.assertEqual(self.speak("[sil", "ent]"), ([], []))

    def test_an_unclosed_span_at_the_end_is_dropped(self):
        self.assertEqual(self.speak("Yes. [thinking about"), (["Yes."], []))

    def test_a_long_bracket_that_never_closes_silences_the_rest_of_the_reply(self):
        # (it was: past 400 characters an open bracket "was not a span" and its text was spoken; now no length speaks it)
        long = "a" * 405
        said, _ = self.speak("Here. [" + long + " end.")
        self.assertEqual(said, ["Here."])

    def test_a_tag_inside_a_sentence_is_cut_out_and_the_sentence_spoken(self):
        self.assertEqual(self.speak("I will [flag: do] change it now."), (["I will change it now."], ["flag: do"]))


if __name__ == "__main__":
    unittest.main()
