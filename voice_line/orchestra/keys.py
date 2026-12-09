"""Typing into a terminal session the caller already runs, without restarting or touching it (docs/orchestrator.md, "Passing the caller's
words into a running session").

    find(pid)            -> a Target for the terminal the CLI process `pid` runs in, or None
    Target.type(text)    the text goes into that terminal's input as a paste, then Enter, as if the caller typed it

Only where the terminal itself offers it to other programs of the same user: a tmux pane (when the caller already works in
tmux): `tmux load-buffer` + `paste-buffer -p` + `send-keys Enter`. A plain terminal emulator's PTY cannot be written to
as input from outside: TIOCSTI is off by default since Linux 6.2 (dev.tty.legacy_tiocsti=0) and, on another process's
terminal, needs CAP_SYS_ADMIN even when on; this module does not use it."""
from __future__ import annotations

import os
import shutil
import subprocess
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
        for argv, data in steps:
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


def find(pid, tmux="tmux"):
    """-> Tmux | None for the terminal the process `pid` (a CLI's own process) runs in."""
    if not pid:
        return None
    return _tmux_for(ancestors(pid), tmux)
