"""Windows to follow the sessions the line runs (orchestra.show_sessions; mdad 2026-12-11: "the sessions the line steers
run in the background with no window, so I can't see them; open them on my screen so I can follow along").

The line runs a session's turns as a headless process (`claude -p`, `codex exec`, `agy -p`), so nothing of it is on the
screen. For each such session this keeps a plain log of what it does, as it does it (what it was asked, its tool calls,
what it wrote, a prompt waiting on the caller, its turn's end), and opens one terminal window per session that shows the
log live (`tail -F`). The line still drives the session exactly as before: the window only shows it, and closing the
window changes nothing. Sessions already open in a terminal of their own are not given another.

Where a window opens: macOS, Terminal.app (osascript `do script`; macOS asks once to let the line control Terminal);
Linux with a desktop, the first of x-terminal-emulator, gnome-terminal, konsole, xterm. Elsewhere the log is still kept
and its path is said in the log of the line."""
from __future__ import annotations

import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time

LINE_CUT = 600              # a written text or a prompt is shown up to this many characters per entry
_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def _now():
    return time.strftime("%H:%M:%S")


class Follow:
    """One log file and (once) one window per session. Every method is safe from any thread and never raises."""

    def __init__(self, folder, *, log=lambda *a: None, opener=None, platform=None):
        self.folder = pathlib.Path(folder)
        self.log = log
        self.platform = platform or sys.platform
        self.opener = opener or self._open_window
        self.opened = set()
        self.mu = threading.Lock()

    def path(self, cli, sid):
        return self.folder / f"{_SAFE.sub('_', cli)}-{_SAFE.sub('_', sid)}.log"

    def _write(self, cli, sid, line):
        try:
            p = self.path(cli, sid)
            p.parent.mkdir(parents=True, exist_ok=True)
            with self.mu, p.open("a", encoding="utf-8") as f:
                f.write(line.rstrip() + "\n")
        except OSError as x:
            self.log(f"follow log: {type(x).__name__}")

    def turn(self, cli, sid, handle, title, prompt):
        """A turn of the session starts (the session's id is known): its window opens the first time, and the request goes in
        the log."""
        first = (cli, sid) not in self.opened
        if first:
            self._write(cli, sid, f"\n=== {handle} · {title} · {cli} session {sid} ===\n"
                                  f"(the voice line runs this session; this window shows what it does, live)")
        text = " ".join((prompt or "").split())
        self._write(cli, sid, f"\n[{_now()}] ▶ asked: {text[:LINE_CUT]}{' …' if len(text) > LINE_CUT else ''}")
        if first:
            with self.mu:
                self.opened.add((cli, sid))
            try:
                self.opener(self.path(cli, sid), f"{handle} · {title}")
            except Exception as x:  # noqa: BLE001 (a window that cannot open never stops the work)
                self.log(f"follow window: {type(x).__name__}: {x}")

    def show(self, cli, sid, handle, title, recent=""):
        """Open the window for any session on request (one I did not start too): its recent exchanges first, then what
        it does from now on when I run it. -> True when a window was opened now, False when it already had one."""
        if (cli, sid) in self.opened:
            return False
        self._write(cli, sid, f"\n=== {handle} · {title} · {cli} session {sid} ===\n"
                              f"(opened on request; what I run in it from now on shows here, live)")
        if recent:
            self._write(cli, sid, "--- recent ---\n" + recent.strip() + "\n--- now ---")
        with self.mu:
            self.opened.add((cli, sid))
        try:
            self.opener(self.path(cli, sid), f"{handle} · {title}")
        except Exception as x:  # noqa: BLE001
            self.log(f"follow window: {type(x).__name__}: {x}")
        return True

    def tool(self, cli, sid, line):
        self._write(cli, sid, f"[{_now()}]   · {line}")

    def text(self, cli, sid, text):
        text = " ".join(text.split())
        self._write(cli, sid, f"[{_now()}]   {text[:LINE_CUT]}{' …' if len(text) > LINE_CUT else ''}")

    def ask(self, cli, sid, what):
        self._write(cli, sid, f"[{_now()}]   ⏸ waits for an OK: {what}")

    def done(self, cli, sid, status, detail=""):
        self._write(cli, sid, f"[{_now()}] ■ turn {status}{': ' + detail if detail else ''}")

    # ------------------------------------------------------------------------------------------- the window
    def _open_window(self, path, title):
        cmd = f"printf '\\033]0;%s\\007' {shlex.quote(title)}; clear; tail -n +1 -F {shlex.quote(str(path))}"
        if self.platform == "darwin":
            script = f'tell application "Terminal" to do script {_applescript(cmd)}'
            r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                self.log(f"follow window: Terminal refused ({(r.stderr.strip().splitlines() or [''])[-1][:160]}); "
                         f"the log is {path}")
            return
        if self.platform.startswith("linux"):          # (a desktop's terminal; with none installed, the log is kept)
            for term, args in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
                               ("xterm", ["-e"])):
                exe = shutil.which(term)
                if exe:
                    subprocess.Popen([exe, *args, "sh", "-c", cmd], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    return
        self.log(f"follow window: no terminal to open here; the log is {path}")


def _applescript(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
