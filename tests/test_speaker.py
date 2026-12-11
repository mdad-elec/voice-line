"""Speaker verification (speaker.py; mdad 2026-12-11: answer only his voice, not a video playing in the room). The gate's
rules with a stand-in voice-print model: no voice enrolled -> every turn taken and the longer ones kept to enrol from;
enrolled -> a turn of an enrolled voice is taken, another voice is not, a short turn is taken unchecked, a failure takes
the turn. And the filterbank the real model reads."""
import pathlib
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import speaker as SP  # noqa: E402


def tone(hz, secs):
    t = np.arange(int(SP.RATE * secs)) / SP.RATE
    return (np.sin(2 * np.pi * hz * t) * 8000).astype(np.int16).tobytes()


class Stand:
    """Voice print = the dominant frequency band: a 'voice' is its tone."""
    def embed(self, pcm):
        x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        spec = np.abs(np.fft.rfft(x[:16000]))[:4000]
        v = np.zeros(64, np.float32)
        v[int(np.argmax(spec)) // 64] = 1.0
        return v


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.g = SP.Gate(d / "model.onnx", d / "voices", d / "collect", threshold=0.5, min_s=1.0, collect=3)
        self.g.model = Stand()

    def tearDown(self):
        self.tmp.cleanup()

    def test_until_a_voice_is_enrolled_every_turn_is_taken_and_long_ones_are_kept_newest_few(self):
        for i in range(5):
            self.assertEqual(self.g.check(tone(200, 2.0)), (True, "no voice enrolled yet"))
        self.g.check(tone(200, 0.8))                                  # (too short to keep)
        self.assertEqual(len(list(self.g.collect_dir.glob("turn-*.wav"))), 3)

    def test_enrolled_voice_taken_other_voice_not_short_turn_unchecked(self):
        self.g.voices.enroll("mdad", [Stand().embed(tone(200, 2.0))])
        self.assertTrue(self.g.check(tone(200, 2.0))[0])
        taken, why = self.g.check(tone(1800, 2.0))                    # (a video's voice)
        self.assertFalse(taken)
        self.assertIn("not an enrolled voice", why)
        self.assertTrue(self.g.check(tone(1800, 0.6))[0])             # ("stop": too short to check, taken)

    def test_a_failing_check_takes_the_turn(self):
        self.g.voices.enroll("mdad", [Stand().embed(tone(200, 2.0))])
        class Broken:
            def embed(self, pcm):
                raise RuntimeError("model gone")
        self.g.model = Broken()
        self.assertEqual(self.g.check(tone(1800, 2.0)), (True, "check failed"))

    def test_voices_load_from_their_folder_and_wavs_round_trip(self):
        self.g.voices.enroll("a", [np.ones(8)])
        self.assertEqual(list(SP.Voices(self.g.voices.folder).prints), ["a"])
        p = pathlib.Path(self.tmp.name) / "x.wav"
        SP.save_wav(p, tone(300, 1.0))
        self.assertEqual(len(SP.load_wav(p)), 2 * SP.RATE)


class Features(unittest.TestCase):
    def test_filterbank_shape_and_mean_normalised(self):
        f = SP.fbank(tone(440, 1.0))
        self.assertEqual(f.shape, (98, 80))
        self.assertLess(abs(float(f.mean())), 1e-3)
        self.assertEqual(SP.fbank(b"\0\0" * 100).shape, (0, 80))


if __name__ == "__main__":
    unittest.main()
