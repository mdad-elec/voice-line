"""Typing into a terminal session the caller already runs, without restarting or touching it (docs/orchestrator.md, "Passing the caller's
words into a running session").

    find(pid)            -> a Target for the terminal the CLI process `pid` runs in, or None
    Target.type(text)    the text goes into that terminal's input as a paste, then Enter, as if the caller typed it

Only where the terminal itself offers it to other programs of the same user: a tmux pane (when the caller already works in
tmux): `tmux load-buffer` + `paste-buffer -p` + `send-keys Enter`; on macOS also a Terminal.app tab or an iTerm2 session
found by the CLI's tty, through the app's own AppleScript (`do script … in tab`, `write text`); macOS asks once to let
the line control that app (Privacy & Security, Automation). A plain terminal emulator's PTY cannot be written to
as input from outside: TIOCSTI is off by default since Linux 6.2 (dev.tty.legacy_tiocsti=0) and, on another process's
terminal, needs CAP_SYS_ADMIN even when on; this module does not use it."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import uuid

from .. import system



def ancestors(pid, limit=12, parents=None):
    """pid and its parents, up to `limit` (through the platform layer: system.py)."""
    try:
        parents = system.HERE.parents() if parents is None else parents
    except Exception:  # noqa: BLE001
        parents = {}
    out = []
    while pid and pid > 1 and len(out) < limit:
        out.append(pid)
        pid = parents.get(pid)
    return out


class Tmux:
    how = "tmux"

    def __init__(self, pane, binary="tmux"):
        self.pane, self.binary = pane, binary

    def type(self, text, paste=True):
        """paste: a bracketed paste then Enter (multi-line text stays one message). paste=False: the text typed as keys,
        its line breaks as spaces, then Enter: for a TUI that ignores a bracketed paste (Antigravity 1.5: the paste never
        reached its input, typed keys did)."""
        buf = f"voice-line-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        if paste:
            steps = [([self.binary, "load-buffer", "-b", buf, "-"], text),
                     ([self.binary, "paste-buffer", "-p", "-d", "-b", buf, "-t", self.pane], None),
                     ([self.binary, "send-keys", "-t", self.pane, "Enter"], None)]
        else:
            steps = [([self.binary, "send-keys", "-t", self.pane, "-l", "--", " ".join(text.split())], None),
                     ([self.binary, "send-keys", "-t", self.pane, "Enter"], None)]
        for i, (argv, data) in enumerate(steps):
            # Pause briefly after bracketed paste so Ink TUIs (Claude Code) finish ingesting the paste before Enter submits
            if paste and i == len(steps) - 1 and len(steps) > 1:
                time.sleep(0.25)
            try:
                r = subprocess.run(argv, input=data, capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.TimeoutExpired) as x:
                return False, f"tmux: {type(x).__name__}"
            if r.returncode != 0:
                return False, f"tmux: {(r.stderr.strip().splitlines() or ['failed'])[-1][:160]}"
        return True, ""


    def screen(self):
        """What the pane shows now (its visible lines), or None."""
        try:
            r = subprocess.run([self.binary, "capture-pane", "-p", "-t", self.pane], capture_output=True, text=True,
                               timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 else None

    def press(self, *keys):
        """Keys as tmux names them (a digit, Enter, Escape), with no Enter added. -> (ok, why)."""
        try:
            r = subprocess.run([self.binary, "send-keys", "-t", self.pane, *keys], capture_output=True, text=True,
                               timeout=10)
        except (OSError, subprocess.TimeoutExpired) as x:
            return False, f"tmux: {type(x).__name__}"
        return (r.returncode == 0), ("" if r.returncode == 0 else f"tmux: {r.stderr.strip()[:160]}")

    def pane_pid(self):
        """PID of the root process running inside this tmux pane, or None."""
        try:
            r = subprocess.run([self.binary, "display-message", "-p", "-t", self.pane, "#{pane_pid}"],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        raw = r.stdout.strip() if r.returncode == 0 else ""
        return int(raw) if raw.isdigit() else None

    def relaunch(self, argv, folder):
        """Replace the root command in this tmux pane in-place (`respawn-pane -k`). -> (ok, why)."""
        try:
            r = subprocess.run([self.binary, "respawn-pane", "-k", "-t", self.pane, "-c", str(folder), "--",
                                *[str(a) for a in argv]], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as x:
            return False, f"tmux: {type(x).__name__}"
        return (r.returncode == 0), ("" if r.returncode == 0 else f"tmux: {r.stderr.strip()[:160]}")


def _tmux_for(chain, binary="tmux"):
    if shutil.which(binary) is None:
        return None
    try:
        r = subprocess.run([binary, "list-panes", "-a", "-F", "#{pane_pid} #{pane_id}"], capture_output=True, text=True,
                           timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    panes = {}
    for ln in r.stdout.splitlines() if r.returncode == 0 else []:
        pid, _, pane = ln.partition(" ")
        if pid.isdigit():
            panes[int(pid)] = pane.strip()
    for pid in chain:
        if pid in panes:
            return Tmux(panes[pid], binary)
    return None


# ------------------------------------------------------------------------------------------- macOS terminal apps
_TERMINAL = """on run argv
    set theTty to item 1 of argv
    set theAct to item 2 of argv
    set theText to item 3 of argv
    tell application "Terminal"
        repeat with w in windows
            repeat with t in tabs of w
                if tty of t is theTty then
                    if theAct is "type" then
                        do script theText in t
                        if theText is not "" then
                            delay 0.25
                            do script "" in t
                        end if
                        return "ok"
                    else if theAct is "press" then
                        do script theText in t
                        return "ok"
                    else
                        return "ok" & (contents of t)
                    end if
                end if
            end repeat
        end repeat
    end tell
    return "none"
end run"""

_ITERM = """on run argv
    set theTty to item 1 of argv
    set theAct to item 2 of argv
    set theText to item 3 of argv
    tell application "iTerm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if tty of s is theTty then
                        if theAct is "type" then
                            tell s to write text theText
                        else if theAct is "keys" then
                            tell s to write text theText newline NO
                        else
                            return "ok" & (contents of s)
                        end if
                        return "ok"
                    end if
                end repeat
            end repeat
        end repeat
    end tell
    return "none"
end run"""


_ITERM_KEYS = {
    "Enter": "\r",
    "Escape": "\x1b",
    "Tab": "\t",
    "BTab": "\x1b[Z",
    "Up": "\x1b[A",
    "Down": "\x1b[B",
    "Right": "\x1b[C",
    "Left": "\x1b[D",
    "C-c": "\x03",
    "C-u": "\x15",
}


class MacTerminal:
    """A Terminal.app tab or an iTerm2 session, found by its tty. The text goes in as typed with Enter (its line breaks
    as spaces: a line break would send each line on its own)."""

    def __init__(self, app, tty, osascript="osascript"):
        self.app, self.tty, self.osascript = app, tty, osascript
        self.how = "Terminal.app" if app == "Terminal" else "iTerm2"

    def _run(self, act, text=""):
        script = _TERMINAL if self.app == "Terminal" else _ITERM
        try:
            r = subprocess.run([self.osascript, "-", self.tty, act, text], input=script, capture_output=True, text=True,
                               timeout=20)
        except subprocess.TimeoutExpired:
            return False, (f"{self.how} did not answer in 20 s: macOS may be asking on the Mac's screen to let the voice "
                           f"line control {self.how} (Privacy & Security, Automation)")
        except OSError as x:
            return False, f"osascript: {type(x).__name__}"
        out = r.stdout.rstrip("\n")
        if r.returncode != 0:
            err = r.stderr.strip()
            if "-1712" in err:
                return False, (f"{self.how} did not answer: macOS may be asking on the Mac's screen to let the voice "
                               f"line control {self.how} (Privacy & Security, Automation)")
            if "-1743" in err or "not allowed" in err.lower():
                return False, (f"macOS does not let the voice line control {self.how}: allow it in System Settings, "
                               f"Privacy & Security, Automation")
            return False, f"{self.how}: {(err.splitlines() or ['failed'])[-1][:160]}"
        if out == "none":
            return False, f"{self.how} has no tab on {self.tty} any more"
        return True, out[2:] if out.startswith("ok") else out

    def type(self, text, paste=True):
        ok, why = self._run("type", " ".join(str(text).split()))
        return ok, ("" if ok else why)

    def screen(self):
        ok, out = self._run("screen")
        return out if ok else None

    def press(self, *keys):
        """Keys as tmux names them. iTerm2 takes a digit or Enter without a line break; Terminal.app's `do script` always
        adds Enter, so a digit there is sent with Enter (a numbered prompt takes the digit and the Enter alike)."""
        if self.app == "Terminal":
            word = "".join(k for k in keys if k != "Enter")
            ok, why = self._run("press", word)
            return ok, ("" if ok else why)
        for k in keys:
            ok, why = self._run("keys", _ITERM_KEYS.get(k, k))
            if not ok:
                return ok, why
        return True, ""


MAC_APPS = {"Terminal": "Terminal", "iTerm2": "iTerm2", "iTerm": "iTerm2"}


def _mac_for(pid, chain):
    """-> MacTerminal for the CLI process `pid` when one of its parents is Terminal.app or iTerm2, else None."""
    if sys.platform != "darwin":
        return None
    try:
        r = subprocess.run(["ps", "-o", "pid=,tty=,comm=", "-p", ",".join(str(p) for p in chain)], capture_output=True,
                           text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    tty, app = None, None
    for ln in r.stdout.splitlines():
        parts = ln.split(None, 2)
        if len(parts) < 3:
            continue
        p, t, comm = parts
        if p.isdigit() and int(p) == pid and t not in ("??", "-"):
            tty = "/dev/" + t if not t.startswith("/dev/") else t
        name = os.path.basename(comm.strip())
        for k, v in MAC_APPS.items():
            if name == k or f"/{k}.app/" in comm:
                app = app or v
    return MacTerminal(app, tty) if tty and app else None


def find(pid, tmux="tmux"):
    """-> Tmux | MacTerminal | None for the terminal the process `pid` (a CLI's own process) runs in: a tmux pane first,
    else (macOS) the Terminal.app tab or iTerm2 session on its tty."""
    if not pid:
        return None
    chain = ancestors(pid)
    return _tmux_for(chain, tmux) or _mac_for(pid, chain)
