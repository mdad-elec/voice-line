"""Measure only: each sentence of mine the page says it played gets one log line saying how its sound was made and placed
on the page's audio clock: the silence before it, and any hole inside it (the page ran dry mid-sentence). Nothing is acted
on: the voice, the floor and the core see exactly what they saw before."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from test_hearing import bare_audio  # noqa: E402


def audio_with_log():
    audio, posted, emitted = bare_audio()
    lines = []
    audio.log = lines.append
    audio.hearing = type("H", (), {"place": lambda *a: None})()
    return audio, lines, emitted


def place(audio, pid, chunks, start):
    """Chunks of `secs` each, placed by the page at `start` + the given offsets (seconds)."""
    for seq, (secs, at) in enumerate(chunks):
        audio.chunk_secs[(pid, seq)] = secs
        audio.on_page({"type": "sched", "pid": pid, "seq": seq, "at": round((start + at) * 1000, 2)})


class Played_measure(unittest.TestCase):
    def test_a_sentence_placed_end_to_end_has_no_hole(self):
        audio, lines, emitted = audio_with_log()
        audio.made[7] = (0.24, 0.1, "new voice stream")
        place(audio, 7, [(0.08, 0.0), (0.08, 0.08), (0.08, 0.16)], 10.0)
        audio.on_page({"type": "played", "pid": 7})
        self.assertEqual(len(lines), 1)
        self.assertIn("piece 7 played", lines[0])
        self.assertIn("0 holes inside it", lines[0])
        self.assertIn("new voice stream", lines[0])
        self.assertIn("silence before it none measured", lines[0])
        self.assertEqual(emitted, [])           # (q is empty: nothing of the core's changes)

    def test_a_hole_inside_a_sentence_and_the_join_before_the_next_are_logged(self):
        audio, lines, _ = audio_with_log()
        place(audio, 7, [(0.08, 0.0), (0.08, 0.08)], 10.0)
        audio.on_page({"type": "played", "pid": 7})
        place(audio, 8, [(0.08, 0.0), (0.08, 0.08), (0.08, 0.46)], 10.56)    # 0.4 s after the last one; a 0.3 s hole
        audio.on_page({"type": "played", "pid": 8})
        self.assertIn("silence before it 0.40 s", lines[1])
        self.assertIn("1 holes inside it (0.30 s, longest 0.30 s)", lines[1])

    def test_a_chunk_placed_again_after_a_pause_is_not_a_hole(self):
        audio, lines, _ = audio_with_log()
        place(audio, 9, [(0.08, 0.0), (0.08, 0.08)], 10.0)
        audio.chunk_secs[(9, 1)] = 0.08
        audio.on_page({"type": "sched", "pid": 9, "seq": 1, "at": 12000.0})     # (resumed: same chunk, new time)
        audio.on_page({"type": "played", "pid": 9})
        self.assertIn("0 holes inside it", lines[0])

    def test_a_cut_forgets_the_measure(self):
        audio, lines, _ = audio_with_log()
        audio.by_gate = None
        place(audio, 5, [(0.08, 0.0)], 10.0)
        audio.cut()
        audio.on_page({"type": "played", "pid": 5})
        self.assertEqual(lines, [])


if __name__ == "__main__":
    unittest.main()
