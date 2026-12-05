"""The second recogniser's ONNX Runtime provider (system.onnx_providers): the CPU on macOS and Windows, where onnx-asr would
pick CoreML (slower on an M-series Mac: a 6.5 s turn read in 0.30 s against 0.20 s once warm) or DirectML; on Linux
onnx-asr's own choice, as before (no providers argument). Hermetic: no model."""
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import audio  # noqa: E402
from voice_line import system  # noqa: E402


class Model:
    def with_timestamps(self):
        return self

    def recognize(self, x, sample_rate):
        return types.SimpleNamespace(text="", logprobs=None, tokens=[])


class Parakeet_provider(unittest.TestCase):
    def loaded_with(self, platform):
        seen = {}

        def load_model(name, path, **kw):
            seen.update(kw)
            return Model()
        asr = types.SimpleNamespace(load_model=load_model)
        with patch.dict(sys.modules, {"onnx_asr": asr}), patch.dict(audio._SECOND, clear=True), \
                patch.object(audio.B, "SECOND_MODEL_DIR", HERE), patch.object(system, "HERE", platform):
            try:
                audio.second_reading(b"\0\0" * 160)
            except Exception:  # noqa: BLE001   (only the load is under test)
                pass
        return seen

    def test_the_cpu_on_macos_and_windows(self):
        self.assertEqual(self.loaded_with(system.MacOS()).get("providers"), ["CPUExecutionProvider"])
        self.assertEqual(self.loaded_with(system.Windows(env={})).get("providers"), ["CPUExecutionProvider"])

    def test_linux_keeps_onnx_asrs_own_choice(self):
        seen = self.loaded_with(system.Linux())
        self.assertNotIn("providers", seen)
        self.assertIn("sess_options", seen)


if __name__ == "__main__":
    unittest.main()
