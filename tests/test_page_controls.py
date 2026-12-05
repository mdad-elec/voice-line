"""Every control of the voice the line sends to the page is acted on by the page (a call over the page's own socket has no
WebRTC leg to do it). The defect this guards: the line paused its voice the moment the caller's voice came over it ("pause_voice"),
the WebRTC leg obeyed, but the page ignored the message, so on a socket call the voice talked on over the caller until the caller's whole
turn had ended (1 to 31 s on the calls of 2026-11-30). Likewise the working sound: made by the leg only, so a socket call
never had it. The page check (tools/page/ui_check.mjs) measures the stop on the real page.
Run: python3 -m unittest tests.test_page_controls"""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import working_sound as WS  # noqa: E402

PAGE = (ROOT / "voice_line" / "web" / "page.html").read_text()
AUDIO = (ROOT / "voice_line" / "audio.py").read_text()
SERVER = (ROOT / "voice_line" / "server.py").read_text()


def handled(t):
    return re.search(r"j\.type === '" + re.escape(t) + "'", PAGE) is not None


class EveryVoiceControlIsActedOn(unittest.TestCase):
    def test_the_controls_the_audio_shell_sends(self):
        sent = set(re.findall(r'self\.post\(\{"type": "(\w+)"', AUDIO))
        controls = {"cut", "pause_voice", "resume_voice", "duck", "unduck"}
        self.assertTrue(controls & sent >= {"cut", "pause_voice", "resume_voice"}, sent)
        for t in sorted(controls & sent):
            with self.subTest(t):
                self.assertTrue(handled(t), f"the page does nothing on {t!r}")

    def test_the_working_sound_reaches_a_socket_call(self):
        self.assertIn('"type": "working_sound"', SERVER)
        self.assertTrue(handled("working_sound"))
        self.assertIn(f"pid >= 0x{WS.PID0:08X} && pid < 0x{WS.PID0:08X} + 32", PAGE)   # (every working sound's pid)
        self.assertIn('"pid": working_sound.pid(name)', SERVER)                   # (each sound under its own pid)
        self.assertIn("call.wsBufs[j.pid]", PAGE)

    def test_a_paused_voice_holds_the_chunks_that_arrive(self):
        """While paused, chunks still arriving wait (as the leg's buffer does) instead of being scheduled to play."""
        body = PAGE.split("function onChunk(", 1)[1].split("\nfunction ", 1)[0]
        self.assertIn("call.held", body)


if __name__ == "__main__":
    unittest.main()
