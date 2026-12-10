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
        with unittest.mock.patch.object(keys.sys, "platform", "linux"):
            self.assertIsNone(keys.find(os.getpid(), tmux="no-tmux-here"))
        self.assertIsNone(keys.find(None))


class Run:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class ThroughMacTerminals(unittest.TestCase):
    """2026-12-10: an Antigravity session open in a plain Terminal.app tab could not be written into. On macOS the line
    finds the tab by the CLI's tty and types through the app's own AppleScript."""

    def test_found_by_tty_under_terminal_app(self):
        ps = "  501 ttys002  /opt/x/antigravity\n  500 ttys002  -zsh\n  400 ??  login\n" \
             "  300 ??  /System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal\n"
        with unittest.mock.patch.object(keys.sys, "platform", "darwin"), \
             unittest.mock.patch.object(keys.subprocess, "run", lambda argv, **k: Run(ps)):
            t = keys._mac_for(501, [501, 500, 400, 300])
        self.assertIsInstance(t, keys.MacTerminal)
        self.assertEqual((t.how, t.tty), ("Terminal.app", "/dev/ttys002"))
        with unittest.mock.patch.object(keys.sys, "platform", "darwin"), \
             unittest.mock.patch.object(keys.subprocess, "run", lambda argv, **k: Run("  501 ttys002  agy\n  1 ?? launchd\n")):
            self.assertIsNone(keys._mac_for(501, [501, 1]))

    def test_typed_as_one_line_with_enter_and_errors_said_plainly(self):
        ran = []
        with unittest.mock.patch.object(keys.subprocess, "run",
                                        lambda argv, **k: ran.append((argv, k.get("input"))) or Run("ok")):
            self.assertEqual(keys.MacTerminal("Terminal", "/dev/ttys002").type("check the\nlogs"), (True, ""))
        argv, script = ran[0]
        self.assertEqual(argv[1:], ["-", "/dev/ttys002", "type", "check the logs"])    # (text as an argument, never code)
        self.assertIn('do script theText in t', script)
        denied = Run("", 1, "execution error: Not authorized to send Apple events to Terminal. (-1743)")
        with unittest.mock.patch.object(keys.subprocess, "run", lambda argv, **k: denied):
            ok, why = keys.MacTerminal("Terminal", "/dev/ttys002").type("x")
        self.assertFalse(ok)
        self.assertIn("Privacy & Security, Automation", why)
        with unittest.mock.patch.object(keys.subprocess, "run", lambda argv, **k: Run("none")):
            self.assertEqual(keys.MacTerminal("iTerm2", "/dev/ttys009").type("x"),
                             (False, "iTerm2 has no tab on /dev/ttys009 any more"))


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
