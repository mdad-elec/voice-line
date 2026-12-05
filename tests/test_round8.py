"""Round 8 design rules: echo typed into the caller's session is the worst fault.
1. A sound that began over my voice is posted as the caller's only when the canceller signal AND the gate agree (near_both), and
   its words are not mostly the text I was speaking then (own-text guard: word pairs, or for one word the word itself).
3. Stop words silence the line even if only the canceller fired, unless I was saying that word then.
Run: python3 -m unittest discover -s tests -p 'test_round8.py'"""
import pathlib
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line.hearing import AcousticEvidence, Reading  # noqa: E402
from test_hearing import bare_audio  # noqa: E402

MINE = "The failures are in the overlap rule, where two readings of one sound disagree while the line is speaking."


def over_playback():
    return AcousticEvidence("gate", True, 1, 40, 20, 40, 0, 1.0, 1.3, "smart turn: complete", clean_caller_secs=0.0)


def heard(text, both, any_, said=MINE):
    audio, _, emitted = bare_audio()
    audio.det = type("D", (), {"open": False})()
    audio.said_log = [(time.monotonic() - 2.0, said)]
    rs = (Reading("parakeet tdt int8", text, -0.2), Reading("moonshine base", text, -0.3, "ok"))
    audio._emit_hearing(over_playback(), rs, near=both, near_any=any_)
    return [type(e).__name__ for e in emitted], emitted


class Posting(unittest.TestCase):
    def test_canceller_alone_does_not_post(self):
        names, _ = heard("check the backups on box three", both=False, any_=True)
        self.assertNotIn("CallerTurnEnd", names)

    def test_both_agree_posts_callers_words(self):
        names, _ = heard("check the backups on box three", both=True, any_=True)
        self.assertEqual(names, ["CallerTurnEnd"])

    def test_my_own_words_are_not_posted_even_when_both_agree(self):
        names, _ = heard("two readings of one sound", both=True, any_=True)
        self.assertNotIn("CallerTurnEnd", names)
        names, _ = heard("two readings of sound disagree", both=True, any_=True)     # (garbled: not a run of my text)
        self.assertNotIn("CallerTurnEnd", names)


class Own_text_spelling(unittest.TestCase):
    """Round 8 echo run on d888584: 'The canceler now.' (second reading 'The cancelled now is going.') was posted: my text
    said 'The canceller now ignores ...'; the spelling differed, so no word pair matched. Words match when they differ by
    one letter or share a 5-letter start, and either reading being my text is enough."""

    def test_a_respelled_echo_is_not_posted(self):
        audio, _, emitted = bare_audio()
        audio.det = type("D", (), {"open": False})()
        audio.said_log = [(time.monotonic() - 2.0, "The canceller now ignores sound it has already removed.")]
        rs = (Reading("parakeet tdt int8", "The canceler now.", -0.2), Reading("moonshine base", "The cancelled now is going.", -0.3, "ok"))
        audio._emit_hearing(over_playback(), rs, near=True, near_any=True)
        self.assertNotIn("CallerTurnEnd", [type(e).__name__ for e in emitted])


class One_word_over_my_voice(unittest.TestCase):
    """Design rule B3 (2026-11-28): a lone word is like any other word or words. Over my voice it goes in exactly when the
    two kept echo guards admit it (canceller and gate agree; not my own text). (Round 8's lone-word drop is removed; the echo
    run's one posted echo word on the 250 ms / -45 dB path is for the echo runs to re-check.)"""

    def test_a_lone_word_the_guards_admit_goes_in(self):
        names, _ = heard("backups", both=True, any_=True)
        self.assertEqual(names, ["CallerTurnEnd"])

    def test_a_lone_word_the_guards_do_not_admit_stays_out(self):
        names, _ = heard("backups", both=False, any_=True)
        self.assertNotIn("CallerTurnEnd", names)

    def test_a_confirmation_still_goes_in(self):
        names, _ = heard("yes", both=True, any_=True)
        self.assertEqual(names, ["CallerTurnEnd"])


class Stop_words(unittest.TestCase):
    """Design rule B2 (2026-11-28): no special stop words; "stop" is ordinary speech under the same two
    guards. (The caller's voice still pauses the line like any interruption: that is the near-end pause, not a word.)"""

    def test_a_stop_word_on_the_canceller_alone_is_not_special(self):
        names, e = heard("Stop.", both=False, any_=True)
        self.assertNotIn("CallerTurnEnd", names)

    def test_a_stop_word_the_guards_admit_goes_in_like_any_words(self):
        names, e = heard("Stop.", both=True, any_=True)
        self.assertEqual(names, ["CallerTurnEnd"])

    def test_not_when_i_was_saying_that_word(self):
        names, _ = heard("stop", both=False, any_=True, said="Say stop to end the reading of the long reply.")
        self.assertNotIn("CallerTurnEnd", names)


if __name__ == "__main__":
    unittest.main()
