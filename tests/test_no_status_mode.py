"""There is one design: the copy of the working session answers the caller. The line has no mode of its own that speaks
fixed status sentences or reads out the working session's replies, and it does not start without its talker.
Run: python3 -m unittest discover -s tests -p 'test_no_status_mode.py'"""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import core as C  # noqa: E402

# the sentences of the removed status mode (its statuses, its step lines, its screen answers, its reply offers)
REMOVED = ("Received.", "Working on it.", "I can't be stopped from the phone", "I stopped before I read what you said",
           "It has not reached me", "That did not go through", "Still on ", "Still working,", "I'm on: ",
           "no step on the screen yet", "Nothing is running now.", "I'm here.", "The last thing I wrote:",
           "I haven't written anything since this line started.", "That was all of it.", "Say go on to hear it.",
           "The full text is on the screen.", "Now: ")
TEXT = (".py", ".md", ".html", ".js", ".mjs", ".json", ".jsonl", ".env", ".service", ".sh", ".toml", ".txt")
SKIP = {".git", ".venv", "runtime", "node_modules", "__pycache__"}


class No_status_sentences(unittest.TestCase):
    def test_no_removed_sentence_is_anywhere_in_the_tree(self):
        hits = []
        for dirpath, dirnames, files in os.walk(ROOT):
            rel_parts = pathlib.Path(dirpath).relative_to(ROOT).parts
            in_bench = bool(rel_parts and rel_parts[0] == "benchmarks")
            dirnames[:] = [
                d for d in dirnames
                if d not in SKIP and not d.startswith(".venv")
                and not (in_bench and d in ("raw", "home"))
            ]
            for name in files:
                path = pathlib.Path(dirpath) / name
                if path.is_symlink() or path.suffix not in TEXT or path == pathlib.Path(__file__).resolve():
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                hits += [f"{path.relative_to(ROOT)}: {s!r}" for s in REMOVED if s in text]
        self.assertEqual(hits, [])

    def test_the_line_has_only_its_few_fixed_lines(self):
        self.assertEqual(sorted(C.LINES), ["away", "back", "didnt_catch", "kept"])


class No_start_without_a_talker(unittest.TestCase):
    def start(self, **extra):
        with tempfile.TemporaryDirectory() as d:
            env = {k: v for k, v in os.environ.items() if not k.startswith("VOICE_LINE_")}
            env.update({"VOICE_LINE_LINE_STATE_DIR": str(pathlib.Path(d) / "state"),
                        "VOICE_LINE_LINE_KEY_FILE": str(pathlib.Path(d) / "key"), "VOICE_LINE_LINE_PORT": "1",
                        "VOICE_LINE_LINE_NO_AUDIO": "1", "VOICE_LINE_SESSION_ID": "00000000-0000-4000-8000-000000000000",
                        "VOICE_LINE_CONFIG": str(pathlib.Path(d) / "none.toml"), **extra})
            (pathlib.Path(d) / "none.toml").write_text("")
            r = subprocess.run([sys.executable, "-m", "voice_line", "serve"], env={**env, "PYTHONPATH": str(ROOT)}, cwd=d,
                               capture_output=True, text=True, timeout=60)
            return r, (pathlib.Path(d) / "state").exists()

    def test_start_without_provider_and_model_fails_with_one_message(self):
        from voice_line import server
        for extra in ({}, {"VOICE_LINE_SESSION_PROVIDER": "claude"}, {"VOICE_LINE_COPY_MODEL": "some-model"},
                      {"VOICE_LINE_SESSION_PROVIDER": "other", "VOICE_LINE_COPY_MODEL": "some-model"}):
            r, state = self.start(**extra)
            self.assertEqual(r.returncode, server.EX_CONFIG, (extra, r.stderr[-500:]))
            if extra.get("VOICE_LINE_SESSION_PROVIDER") == "other":     # (refused by the loader: not one of the choices)
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
                self.assertIn("VOICE_LINE_SESSION_PROVIDER", r.stderr)
            else:
                self.assertEqual(r.stderr.strip(), server.NO_TALKER, extra)
            self.assertFalse(state, "nothing is set up before the talker is checked")
        self.assertIn("session.provider", server.NO_TALKER)
        self.assertIn("copy.model", server.NO_TALKER)

    def test_the_test_door_alone_does_not_make_a_line(self):
        from voice_line import server
        with tempfile.TemporaryDirectory() as d:
            r, _ = self.start(VOICE_LINE_TEST_DOOR_DIR=str(pathlib.Path(d) / "door"))
        self.assertEqual(r.returncode, server.EX_CONFIG, r.stderr[-500:])
        self.assertEqual(r.stderr.strip(), server.NO_TALKER)

    def test_a_missing_session_id_is_refused_the_same_way(self):
        from voice_line import server
        for extra in ({"VOICE_LINE_SESSION_PROVIDER": "claude", "VOICE_LINE_COPY_MODEL": "m", "VOICE_LINE_SESSION_ID": ""},
                      {"VOICE_LINE_SESSION_PROVIDER": "codex", "VOICE_LINE_COPY_MODEL": "m", "VOICE_LINE_SESSION_ID": ""}):
            r, state = self.start(**extra)
            self.assertEqual(r.returncode, server.EX_CONFIG, (extra, r.stderr[-500:]))
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
            self.assertIn("session.id", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_the_settings_reader_names_nothing_to_fall_back_to(self):
        from voice_line import config, server
        with self.assertRaises(SystemExit) as e:
            server.talker_settings(config.build({}, env={}))
        self.assertEqual(e.exception.code, server.NO_TALKER)
        cfg = config.build({"session": {"provider": "codex"}, "copy": {"model": "m"}}, env={})
        self.assertEqual(server.talker_settings(cfg), ("codex", "m"))


if __name__ == "__main__":
    unittest.main()
