"""The synthetic test voices are made by a tool in the repository (tools/make_test_voices.py): it has a sentence for
every clip the page check and the audio benches play, and no sentence names a person, a place or a machine."""
import ast
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import make_test_voices  # noqa: E402


def asked_for():
    names = set()
    page = (ROOT / "tools" / "page" / "page_check.mjs").read_text()
    for script in re.findall(r"\[\['[^;]*?\]\]", page):
        names |= set(re.findall(r"\['([a-z0-9_]+)'", script))
    wav = ast.parse((ROOT / "tools" / "page" / "make_wav.py").read_text())
    bench = ast.parse((ROOT / "tools" / "audio" / "line_bench.py").read_text())
    for tree, wanted in ((wav, {"SCRIPT"}), (bench, {"BARGE_CLIPS", "REPLY_CLIPS", "HEAR_SHORT", "HEAR_LONG"})):
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") in wanted for t in node.targets):
                names |= {c.value for c in ast.walk(node.value) if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    return names


class TestVoices(unittest.TestCase):
    def test_every_clip_the_tools_play_has_a_sentence(self):
        names = asked_for()
        self.assertGreater(len(names), 15)
        self.assertEqual(sorted(names - set(make_test_voices.CLIPS)), [])

    def test_the_sentences_are_plain(self):
        for name, text in make_test_voices.CLIPS.items():
            self.assertTrue(text.strip(), name)
            self.assertRegex(text, r"^[A-Za-z0-9 ,.'?]+$", name)


if __name__ == "__main__":
    unittest.main()
