"""Typing into a terminal session the caller already runs in tmux (keys.py), on a private tmux server with a stand-in program for
the CLI (it writes what it reads from its terminal to a file). No real CLI, no session of the caller's, never the caller's tmux.
Run: python3 -m unittest discover -s tests -p 'test_orchestra_keys.py'"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import wait  # noqa: E402
from voice_line.orchestra import keys  # noqa: E402

READER = textwrap.dedent("""
    import sys, termios, tty
    out, paste = sys.argv[1], sys.argv[2] == "paste"
    if paste:
        sys.stdout.write("\\x1b[?2004h"); sys.stdout.flush()      # (asks for bracketed paste, as the CLIs' input boxes do)
    fd = sys.stdin.fileno()
    tty.setraw(fd)                                              # (reads keys as the CLIs' TUIs do)
    open(out + ".ready", "w").close()                           # (keys before this are flushed by setraw)
    got = b""
    while True:
        c = sys.stdin.buffer.raw.read(1)
        if not c:
            break
        if c == b"\\r":
            with open(out, "ab") as f:
                f.write(got + b"\\n")
            got = b""
        else:
            got += c
""")


class NoWay(unittest.TestCase):
    def test_a_plain_terminal_cannot_be_typed_into(self):
        self.assertIsNone(keys.find(os.getpid(), tmux="no-tmux-here"))
        self.assertIsNone(keys.find(None))


@unittest.skipUnless(shutil.which("tmux"), "tmux is not installed")
class ThroughTmux(unittest.TestCase):
    def test_typed_into_a_tmux_pane(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "reader.py").write_text(READER)
            out = d / "got.txt"
            tmux = d / "tmux"                                   # (a private tmux server: never the caller's own)
            tmux.write_text(f'#!/bin/sh\nexec tmux -L voice-line-test-{os.getpid()} "$@"\n')
            tmux.chmod(0o755)
            subprocess.run([str(tmux), "new-session", "-d", "-s", "t", sys.executable, str(d / "reader.py"), str(out),
                            "paste"], check=True)
            try:
                pane_pid = int(subprocess.run([str(tmux), "list-panes", "-a", "-F", "#{pane_pid}"], capture_output=True,
                                              text=True).stdout.split()[0])
                self.assertTrue(wait(lambda: pathlib.Path(str(out) + ".ready").exists(), 10))
                time.sleep(0.2)
                target = keys.find(pane_pid, tmux=str(tmux))
                self.assertIsInstance(target, keys.Tmux)
                self.assertEqual(target.type("run the tests"), (True, ""))
                self.assertTrue(wait(lambda: out.exists() and out.read_bytes().strip(), 10))
                self.assertIn(b"run the tests", out.read_bytes())
            finally:
                subprocess.run([str(tmux), "kill-server"], capture_output=True)

    def test_typed_as_keys_for_a_tui_that_ignores_a_paste(self):
        # Antigravity 1.5: a bracketed paste never reached its input; typed keys did (checked on a real agy in tmux).
        ran = []

        class Run:
            returncode, stderr, stdout = 0, "", ""

        with unittest.mock.patch.object(keys.subprocess, "run", lambda argv, **k: ran.append(argv) or Run()):
            self.assertEqual(keys.Tmux("%3").type("check the\nlogs", paste=False), (True, ""))
            self.assertEqual(keys.Tmux("%3").type("-f dangerous", paste=False), (True, ""))
        self.assertEqual(ran, [
            ["tmux", "send-keys", "-t", "%3", "-l", "--", "check the logs"],
            ["tmux", "send-keys", "-t", "%3", "Enter"],
            ["tmux", "send-keys", "-t", "%3", "-l", "--", "-f dangerous"],
            ["tmux", "send-keys", "-t", "%3", "Enter"],
        ])


if __name__ == "__main__":
    unittest.main()
