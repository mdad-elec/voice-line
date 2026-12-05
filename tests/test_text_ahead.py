"""My sentences on the page ahead of the voice (the view, Core.screen): each one shown as soon as it is written, in order,
before and while it sounds; marked said only once it sounded to its end; and when the caller's voice cuts in or the caller's new words
supersede a reply, a sentence shown ahead that never sounded is marked as the record words it (cut off / not said), never as
said. The row of a sentence keeps one id through all of it, so the page updates it in place.
Run: python3 -m unittest tests.test_text_ahead"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402
from test_core import Sim, asked  # noqa: E402

S1, S2, S3 = "The build has finished.", "Two tests failed.", "I am looking at them now."


def mine(s):
    return [(r["id"], r["text"], r["said"]) for r in s.core.screen()["rows"] if r["who"] == "me"]


def reply(s, turn=1, *sentences):
    s.hold_mouth = True
    for t in sentences or (S1, S2, S3):
        s.feed(C.TalkerSays(t, turn))


class Ahead(unittest.TestCase):
    def test_every_sentence_is_shown_as_soon_as_it_is_written_before_any_sound(self):
        s = Sim()
        asked(s, "how is the build")
        reply(s)
        rows = mine(s)
        self.assertEqual([r[1] for r in rows], [S1, S2, S3])            # all three, in order, nothing has sounded yet
        self.assertEqual([r[2] for r in rows], ["ahead"] * 3)
        self.assertFalse(any(e["k"] == "me" for e in s.entries))     # (the thread still says nothing was said)

    def test_a_sentence_written_while_callers_voice_is_on_is_shown_too(self):
        s = Sim()
        asked(s, "how is the build")
        s.hold_mouth = True
        s.feed(C.CallerVoiceOn())
        s.feed(C.TalkerSays(S1, 1))
        self.assertEqual(mine(s), [(mine(s)[0][0], S1, "ahead")])

    def test_ahead_then_playing_then_said_under_one_id(self):
        s = Sim()
        asked(s, "how is the build")
        reply(s)
        ids = [r[0] for r in mine(s)]
        first = s.in_mouth.pop(0)
        s.feed(C.PiecePlaying(first))
        self.assertEqual([r[2] for r in mine(s)], ["playing", "ahead", "ahead"])
        s.feed(C.PiecePlayed(first))
        self.assertEqual([r[2] for r in mine(s)], ["said", "ahead", "ahead"])
        while s.in_mouth:
            pid = s.in_mouth.pop(0)
            s.feed(C.PiecePlaying(pid))
            s.feed(C.PiecePlayed(pid))
        self.assertEqual(mine(s), [(i, t, "said") for i, t in zip(ids, (S1, S2, S3))])


class NeverSaidNeverLooksSaid(unittest.TestCase):
    def test_callers_words_over_my_voice_cut_the_sentence_in_the_air_and_the_rest(self):
        s = Sim()
        asked(s, "how is the build")
        reply(s)
        first = s.in_mouth.pop(0)
        s.feed(C.PiecePlaying(first))
        s.feed(C.PiecePlayed(first))
        second = s.in_mouth.pop(0)                # (the next sentence goes to the mouth when the first has played)
        s.feed(C.PiecePlaying(second))
        s.feed(C.CallerVoiceOn())
        s.feed(C.CallerTurnEnd("stop there please", evidence={"lexical_uncertain": False}), 0.8)
        rows = mine(s)
        self.assertEqual([(t, said) for _, t, said in rows], [(S1, "said"), (S2, "cut"), (S3, "cut")])
        # the thread holds the same truth: one sentence said, the cut one written as cut
        self.assertEqual([e["text"] for e in s.entries if e["k"] == "me"], [S1])
        self.assertEqual([e["text"] for e in s.entries if e["k"] == "cut"], [S2])

    def test_callers_new_words_supersede_a_reply_that_never_sounded(self):
        s = Sim()
        asked(s, "how is the build")
        s.hold_mouth = True
        s.feed(C.CallerVoiceOn())                        # (the caller speaks again before the reply could start)
        for t in (S1, S2):
            s.feed(C.TalkerSays(t, 1))
        self.assertEqual([r[2] for r in mine(s)], ["ahead", "ahead"])
        s.feed(C.CallerTurnEnd("and the deploy", evidence={"lexical_uncertain": False}), 0.8)
        self.assertEqual([(t, said) for _, t, said in mine(s)], [(S1, "unsaid"), (S2, "unsaid")])
        self.assertEqual([e["texts"] for e in s.entries if e["k"] == "unsaid"], [[S1, S2]])

    def test_the_call_ending_mid_reply(self):
        s = Sim()
        asked(s, "how is the build")
        reply(s)
        s.feed(C.PiecePlaying(s.in_mouth[0]))
        s.in_mouth.clear()
        s.feed(C.CallEnd("the caller hung up"))
        self.assertEqual([said for _, _, said in mine(s)], ["cut", "unsaid", "unsaid"])

    def test_a_cut_that_proved_not_callers_is_not_left_as_cut(self):
        s = Sim()
        asked(s, "how is the build")
        reply(s, 1, S1)
        s.feed(C.PiecePlaying(s.in_mouth.pop(0)))
        s.hold_mouth = False
        s.feed(C.CallerVoiceOn())
        s.feed(C.NearVoice())
        s.feed(C.HearingUncertain({"reason": "acoustic gate never confirmed the caller", "clarify": False}))
        s.feed(C.Tick())
        rows = mine(s)
        self.assertNotIn("cut", [said for _, _, said in rows], rows)



class LegReading(unittest.IsolatedAsyncioTestCase):
    """The WebRTC leg tells the page how much of each sentence has really gone out on the track, and how much of it is made
    so far (the voice gives no word timing: the page's highlight is proportional to this)."""

    async def test_played_and_known_seconds_per_sentence(self):
        import json
        from types import SimpleNamespace
        import numpy as np
        from voice_line import rtc
        sent, page = [], []
        v = rtc.Voice(SimpleNamespace(send=sent.append, to_page=lambda t: page.append(json.loads(t))))
        chunk = np.full(4800, 100, dtype="<i2").tobytes()           # 0.1 s at 48 kHz
        v.push(7, 0, False, 48000, chunk)
        v.push(7, 1, False, 48000, chunk)
        await v.recv()                                              # its first frame: told at once
        self.assertEqual(page[-1], {"type": "reading", "pid": 7, "played_s": 0.02, "known_s": 0.2, "last": False})
        v.push(7, 2, True, 48000, chunk)                            # (its last chunk: now its length is known)
        for _ in range(14):
            await v.recv()
        last = page[-1]
        self.assertEqual((last["pid"], last["played_s"], last["known_s"], last["last"]), (7, 0.3, 0.3, True))
        played = [m["played_s"] for m in page]
        self.assertEqual(played, sorted(played))                    # never backwards
        self.assertLessEqual(len(page), 6)                          # (about every 0.1 s, not every frame)

    async def test_a_paused_voice_does_not_advance(self):
        import json
        from types import SimpleNamespace
        import numpy as np
        from voice_line import rtc
        page = []
        v = rtc.Voice(SimpleNamespace(send=lambda m: None, to_page=lambda t: page.append(json.loads(t))))
        v.push(3, 0, True, 48000, np.full(48000, 100, dtype="<i2").tobytes())
        await v.recv()
        v.paused = True
        n = len(page)
        for _ in range(10):
            await v.recv()
        self.assertEqual(len(page), n)


if __name__ == "__main__":
    unittest.main()
