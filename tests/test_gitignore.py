"""What must never be committed is ignored: build artefacts, environments, models, state, keys and the real config."""
import pathlib
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class Ignored(unittest.TestCase):
    def test_build_artefacts_state_models_and_the_real_config_are_ignored(self):
        paths = ["voice_line.egg-info/PKG-INFO", "build/lib/x.py", "dist/voice_line-0.1.0.whl", ".venv/bin/python",
                 "venv/bin/python", "models/hf/x", "runtime/state/thread.jsonl", "state/thread.jsonl",
                 "voice-line.toml", "key", "node_modules/x/index.js"]
        try:
            r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "--no-index", *paths], capture_output=True, text=True)
        except FileNotFoundError:
            self.skipTest("git")
        if r.returncode == 128:
            self.skipTest("not a git checkout")
        self.assertEqual(sorted(r.stdout.split()), sorted(paths))

    def test_the_example_config_is_not_ignored(self):
        r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "--no-index", "voice-line.example.toml"],
                           capture_output=True, text=True)
        if r.returncode == 128:
            self.skipTest("not a git checkout")
        self.assertEqual(r.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
