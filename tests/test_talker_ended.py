"""The ended marker always posts (design rule: the working session reads the rest of the call at "ended", so an
unflagged decision arrives late, never not at all): when the page just closes, when the fork dies, when the line restarts mid-call,
and again later when the door refuses it at the moment of the end."""
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402


class Refusing(doors.FileDoor):
    def __init__(self, folder):
        super().__init__(folder)
        self.refuse = False

    def post(self, text):
        if self.refuse:
            return False, "the session is away"
        return super().post(text)


class Ended_marker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.door = Refusing(self.d / "door")

    def tearDown(self):
        self.tmp.cleanup()

    def line(self):
        ln = runtime.Line(runtime.Transcript(self.d / "thread.jsonl"), self.door, records.Follower(self.door.record),
                         talker=claude.TalkerConfig(command=lambda c: FAKE, calls_dir=self.d / "calls"))
        m = Mouth(); m.line, ln.mouth = ln, m
        return ln, m

    def start(self):
        ln, m = self.line()
        ln.boot()
        ln.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (ln.pump(), len(m.said))[1] >= 2))
        return ln, m

    def ended(self):
        return [t for t in self.door.posted() if t.startswith("[my phone call c1 · ended ·")]

    def transcript(self):
        return next(self.d.glob("calls/*.txt")).read_text()

    def test_the_page_just_closes_mid_reply(self):
        ln, m = self.start()
        ln.feed(C.CallerTurnEnd("tell me something long", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (ln.pump(), ln.fork.in_turn)[1]))
        ln.feed(C.CallEnd("the call page stopped answering"))      # (what the server feeds when the page goes)
        self.assertEqual(len(self.ended()), 1)
        self.assertIn("call: ended (the call page stopped answering)", self.transcript())

    def test_the_fork_dies(self):
        ln, m = self.start()
        ln.fork.p.kill()                           # (SIGKILL on POSIX, TerminateProcess on Windows)
        self.assertTrue(wait(lambda: not ln.fork.alive))
        ln.pump()
        ln.feed(C.CallEnd("the caller ended it"))
        self.assertEqual(len(self.ended()), 1)
        self.assertIn("call: ended (the caller ended it)", self.transcript())

    def test_line_restarts_mid_call(self):
        ln, m = self.start()
        ln.fork.p.kill()                           # (the old process is gone: no CallEnd ever ran in it)
        ln2, _ = self.line()
        if ln2.core.call:                          # (what server.boot does first)
            ln2.feed(C.CallEnd("the line restarted"))
        ln2.boot()
        self.assertEqual(len(self.ended()), 1)
        self.assertEqual(self.transcript().count("  call: ended"), 1)
        ln3, _ = self.line()                       # (a second restart posts nothing twice)
        ln3.boot()
        self.assertEqual(len(self.ended()), 1)

    def test_a_refused_ended_marker_is_posted_again_when_the_session_is_there(self):
        ln, m = self.start()
        self.door.refuse = True
        ln.feed(C.CallEnd("the caller ended it"))
        self.assertEqual(self.ended(), [])
        self.assertIn("posted again when the session is there", self.transcript())
        self.door.refuse = False
        ln.poll()
        self.assertEqual(len(self.ended()), 1)


if __name__ == "__main__":
    unittest.main()
