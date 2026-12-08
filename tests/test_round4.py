"""Round 4: the caller's words on the call page WHILE the caller speaks (partial readings about twice a second, replaced by the final one).
Run: python3 -m unittest discover -s tests -p 'test_round4.py'"""
import asyncio
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from test_hearing import bare_audio  # noqa: E402
from test_core import DISAGREE, Sim  # noqa: E402


class OpenTurn:
    def __init__(self, secs):
        self.open, self.turn, self.speech_wins = True, b"\0\0" * int(16000 * secs), int(secs / A.E.WIN_SECS)
        self.silence = 0.0


class Partials(unittest.IsolatedAsyncioTestCase):
    async def test_callers_open_turn_is_read_and_shown_about_twice_a_second(self):
        audio, posted, _ = bare_audio()
        audio.by_gate = None
        audio.det = OpenTurn(1.2)
        with patch.object(A, "partial_reading", lambda pcm: "check the back"):
            audio._maybe_partial()
            await asyncio.sleep(0.05)
            audio._maybe_partial()                    # no new half second of the caller's voice: nothing new is read
            await asyncio.sleep(0.05)
            audio.det.turn += b"\0\0" * 8000
            audio._maybe_partial()
            await asyncio.sleep(0.05)
        self.assertEqual([p for p in posted if isinstance(p, dict) and p.get("type") == "partial"],
                         [{"type": "partial", "text": "check the back"}] * 2)

    async def test_an_unconfirmed_sound_over_my_voice_is_not_shown(self):
        audio, posted, _ = bare_audio()
        audio.by_gate = {"confirmed": False, "cut": False}
        audio.candidate = {"origin": "gate"}            # (round 6: over my voice with no near-end voice: my echo)
        audio.near_fired_at = -1e9
        audio.det = OpenTurn(1.2)
        with patch.object(A, "partial_reading", lambda pcm: "the overlap rule"):
            audio._maybe_partial()
            await asyncio.sleep(0.05)
        self.assertEqual([p for p in posted if isinstance(p, dict) and p.get("type") == "partial"], [])


    async def test_a_running_early_reading_holds_the_partial_and_never_raises(self):
        # The early reader keeps a Job record whose reading is its task. Asking the record itself if it was done raised
        # AttributeError in the page socket and dropped live calls (PR #25).
        from voice_line import early_read as ER
        audio, posted, _ = bare_audio()
        audio.by_gate = None
        audio.det = OpenTurn(1.2)
        running = asyncio.get_running_loop().create_future()
        audio.early = type("Early", (), {"job": ER.Job(0, 1, 0, 0.5, 0, task=running)})()
        with patch.object(A, "partial_reading", lambda pcm: "check the back"):
            audio._maybe_partial()                    # the early reading still runs: no partial now
            await asyncio.sleep(0.05)
            running.set_result(([], ()))
            audio._maybe_partial()                    # it finished: the partial is read
            await asyncio.sleep(0.05)
        self.assertEqual([p for p in posted if isinstance(p, dict) and p.get("type") == "partial"],
                         [{"type": "partial", "text": "check the back"}])


class Unsure_on_the_page(unittest.TestCase):
    def test_the_page_row_of_an_unsure_post_carries_the_mark(self):
        s = Sim()
        s.caller("check the backups on box three", "check the back ups on box tree", DISAGREE)
        rows = [r for r in s.core.screen()["rows"] if r["who"] == "caller"]
        self.assertTrue(rows[-1].get("unsure"), rows)


if __name__ == "__main__":
    unittest.main()
