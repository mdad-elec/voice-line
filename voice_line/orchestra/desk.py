"""Real session windows (orchestra.show_sessions; mdad 2026-12-11: "the read-only log windows are not what I want; open the
REAL interactive session, a resume of the same one, in a Terminal window, attached so that what I type stays my typing,
and the call's messages arrive separately, marked as coming from the call").

Each session the line shows runs as its CLI's own interactive screen (`claude --resume <id>`, `agy --conversation <id>`,
`codex resume <id>`, `opencode --session <id>`) inside a tmux session of its own (named vl-<cli>-<id8>), and a Terminal
window is attached to it. The caller sees and types into the real session, exactly as when he opens it himself. The line
reaches the same screen through tmux: it types the call's messages (or, for Claude Code, posts them to the session's
inbox, marked as from the call), presses keys (Escape, arrows, Enter, Shift-Tab) and reads the screen, so every command
the caller could run there, pickers included, the line can run too. Closing the window leaves the session running in
tmux (the line can bring the window back); quitting the CLI ends it, as in any terminal.

Where a window opens: macOS, Terminal.app (osascript `do script`; macOS asks once to let the line control Terminal);
Linux with a desktop, the first of x-terminal-emulator, gnome-terminal, konsole, xterm. Without tmux there are no
session windows (the sessions run headless, as before)."""
from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import sys
import threading
import time

_SAFE = re.compile(r"[^A-Za-z0-9_-]")


def _quote_target(name):
    """Single-quote a tmux exact-match target (`=<name>`).
    Python's `shlex.quote('=vl-...')` treats '=' as safe and leaves it unquoted, which causes zsh (macOS default shell)
    to run EQUALS filename expansion (`=vl-...` -> `zsh: vl-... not found`) and fail every Terminal attach!"""
    return "'=" + str(name).replace("'", "'\"'\"'") + "'"


_OPEN_MAC = """on run argv
    set cmd to item 1 of argv
    set ttl to item 2 of argv
    tell application "Terminal"
        set t to do script cmd
        try
            set custom title of t to ttl
        end try
        activate
    end tell
end run"""


class Desk:
    """tmux sessions with a Terminal window each. Every method is safe from any thread."""

    def __init__(self, *, log=lambda *a: None, tmux=None, osascript="osascript", platform=None, run=subprocess.run,
                 opener=None):
        self.log = log
        self.tmux = tmux or shutil.which("tmux") or ""
        self.osascript = osascript
        self.platform = platform or sys.platform
        self._run = run
        self.opener = opener or self._open_window
        self.mu = threading.Lock()

    def ready(self):
        return bool(self.tmux)

    @staticmethod
    def name(cli, sid):
        return f"vl-{_SAFE.sub('_', cli)}-{_SAFE.sub('_', sid)[:8]}"

    def _tm(self, *args, timeout=10):
        try:
            r = self._run([self.tmux, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as x:
            return False, f"tmux: {type(x).__name__}"
        return r.returncode == 0, (r.stdout if r.returncode == 0 else (r.stderr.strip() or "failed"))

    def has_name(self, session_name):
        return bool(self.tmux) and self._tm("has-session", "-t", "=" + session_name)[0]

    def has(self, cli, sid):
        return self.has_name(self.name(cli, sid))

    def attached_name(self, session_name):
        ok, out = self._tm("list-clients", "-t", "=" + session_name)
        return ok and bool(out.strip())

    def attached(self, cli, sid):
        return self.attached_name(self.name(cli, sid))

    def pane_pid_name(self, session_name):
        ok, out = self._tm("list-panes", "-t", "=" + session_name, "-F", "#{pane_pid}")
        first = out.strip().splitlines()[0] if ok and out.strip() else ""
        return int(first) if first.isdigit() else None

    def pane_pid(self, cli, sid):
        return self.pane_pid_name(self.name(cli, sid))

    def rename(self, old_name, cli, sid):
        """Rename a temporary tmux session (e.g. vl-agy-new-abc123) to its permanent vl-<cli>-<sid8> name."""
        new_name = self.name(cli, sid)
        if old_name == new_name:
            return True
        return self._tm("rename-session", "-t", "=" + old_name, new_name)[0]

    def open_named(self, session_name, argv, folder, title):
        """Start `argv` inside tmux session `session_name` (if not already running) and attach a Terminal window to it."""
        if not self.tmux:
            raise LookupError("tmux is not installed, so I cannot open session windows (brew install tmux)")
        n = session_name
        with self.mu:
            started = False
            if not self.has_name(n):
                ok, why = self._tm("new-session", "-d", "-s", n, "-x", "200", "-y", "50", "-c", str(folder), "--",
                                   *[str(a) for a in argv])
                if not ok:
                    raise LookupError(f"the session's screen did not start: {why}")
                for opt in (("mouse", "on"), ("status-left", f"[{title[:40]}] "), ("status-left-length", "48"),
                            ("history-limit", "50000"), ("window-size", "latest")):
                    self._tm("set-option", "-t", "=" + n, *opt)
                self._tm("set-window-option", "-t", "=" + n, "aggressive-resize", "on")
                # Confirm the command did not exit immediately before opening a Terminal window to attach to it
                time.sleep(0.15)
                if not self.has_name(n):
                    raise LookupError(f"the session's screen exited immediately after starting ({argv[0]})")
                started = True
            if self.attached_name(n):
                return "its window is already open" if not started else "started it in its window"
            self.opener(f"exec {shlex.quote(self.tmux)} attach -t {_quote_target(n)}", title)
        return "opened it in a Terminal window" if started else "brought its window back"

    def open(self, cli, sid, argv, folder, title):
        """Run argv (the CLI's interactive screen for the session) in its tmux session, unless one runs already, and put a
        window on the screen attached to it, unless one is attached already. -> what happened, in words. Raises
        LookupError when it cannot."""
        return self.open_named(self.name(cli, sid), argv, folder, title)

    def close(self, cli, sid):
        """End the session's tmux session (the CLI in it quits with it)."""
        return self._tm("kill-session", "-t", "=" + self.name(cli, sid))[0]

    def relaunch(self, cli, sid, argv, folder):
        """Replace the running process inside the session's existing tmux pane with `argv` (keeping the tmux session
        and its attached Terminal window open). -> (ok, why)."""
        if not self.tmux:
            return False, "tmux is not installed"
        n = self.name(cli, sid)
        with self.mu:
            if not self.has_name(n):
                return False, "no managed window for this session"
            ok_p, out_p = self._tm("list-panes", "-t", "=" + n, "-F", "#{pane_id}")
            pane = out_p.strip().splitlines()[0] if ok_p and out_p.strip() else ("=" + n + ":")
            ok, why = self._tm("respawn-pane", "-k", "-t", pane, "-c", str(folder), "--",
                               *[str(a) for a in argv])
            if not ok:
                return False, why
            time.sleep(0.2)
            if not self.has_name(n):
                return False, f"the relaunched session exited immediately ({argv[0]})"
        return True, ""

    def _open_window(self, cmd, title):
        if self.platform == "darwin":
            r = self._run([self.osascript, "-", cmd, title], input=_OPEN_MAC, capture_output=True, text=True, timeout=20)
            if r.returncode != 0:
                raise LookupError(f"Terminal did not open a window: {(r.stderr.strip().splitlines() or ['failed'])[-1][:160]}")
            return
        for term in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm"):
            exe = shutil.which(term)
            if exe:
                args = [exe, "--", "sh", "-c", cmd] if term == "gnome-terminal" else [exe, "-e", "sh", "-c", cmd]
                subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                return
        raise LookupError(f"no terminal program to open a window in (the session runs in tmux; to see it: {cmd[5:]})")
