"""Work that happens outside the sessions' transcripts: reply and report files that land in watched folders
(orchestra.watch_folders, e.g. a folder where review replies are written), and `codex exec` runs no session of the line
started (a session launched them with nohup and went on). (mdad 2026-12-11: a Codex review of the fast trader finished
with a NO-GO, its reply file written to the review folder, and the line never told him; it told him about other work, and
he had to ask.)

poll() -> update lines for what is new since the last look (a file written or changed and done being written, a run that
ended, a run that started); news(since) -> lines for the head of the seed at a pick-up: files written since then, newest
first, with their opening words, and the runs still going."""
from __future__ import annotations

import os
import pathlib
import re
import subprocess
import time

KINDS = (".md", ".txt", ".json", ".html")   # (not .log: a run's running log is its progress, not its answer)
SETTLE_S = 5.0          # a file is told once it has not changed for this long (written in pieces, it is told whole)
SHOW = 6                # at a pick-up, at most this many files
FIRST_CUT = 260
_CODEX = re.compile(r"(?:^|/)codex\s+(?:.*\s)?exec(?:\s|$)")
_OUT = re.compile(r"(?:-o|--output-last-message)[= ]\s*(\S+)")
_MD = re.compile(r"[*_`#>|\[\]]+|\(</?[^)]*\)")


def _clock(at):
    return time.strftime("%H:%M", time.localtime(at))


def opening(path, cut=FIRST_CUT):
    """The file's first words that say something (headings and table rules skipped, markdown marks dropped)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(6000)
    except OSError:
        return ""
    for ln in head.splitlines():
        s = ln.strip()
        if not s or s.startswith(("#", "|", "---", "```")):
            continue
        s = " ".join(_MD.sub("", s).split())
        if len(s) > 12:
            return s if len(s) <= cut else s[:cut].rsplit(" ", 1)[0] + " …"
    return ""


class Outside:
    def __init__(self, folders, *, own_pids=lambda: set(), clock=time.time, ps=None):
        self.folders = [pathlib.Path(os.path.expanduser(str(f))) for f in folders or ()]
        self.own_pids, self.clock = own_pids, clock
        self._ps = ps or self._ps_lines
        self.seen = None            # path -> mtime told (None: no look yet; the first look only takes the state)
        self.runs = {}              # pid -> (cmd, first seen, its -o file)

    # ------------------------------------------------------------------------------------------- files
    def _files(self):
        out = {}
        for d in self.folders:
            try:
                for p in d.iterdir():
                    if p.suffix.lower() in KINDS and p.is_file():
                        out[str(p)] = p.stat().st_mtime
            except OSError:
                continue
        return out

    def _poll_files(self, now):
        cur = self._files()
        if self.seen is None:
            self.seen = cur
            return []
        lines = []
        for p, m in cur.items():
            if self.seen.get(p) == m or now - m < SETTLE_S:
                continue                     # (unchanged, or still being written: the next look tells it whole)
            new = p not in self.seen
            self.seen[p] = m
            lines.append(self._file_line(p, m, new))
        return lines

    def _file_line(self, p, m, new=True):
        path = pathlib.Path(p)
        said = opening(p)
        return (f"{'New' if new else 'Updated'} file in {path.parent.name}/ at {_clock(m)}: {path.name}"
                + (f": «{said}»" if said else "") + f" (read it: {p})")

    # ------------------------------------------------------------------------------------------- runs
    @staticmethod
    def _ps_lines():
        try:
            r = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return r.stdout.splitlines()

    def _codex_runs(self):
        own = self.own_pids()
        out = {}
        for ln in self._ps():
            parts = ln.strip().split(None, 1)
            if len(parts) < 2 or not parts[0].isdigit():
                continue
            pid, cmd = int(parts[0]), parts[1]
            if pid in own or pid == os.getpid() or not _CODEX.search(cmd):
                continue
            if cmd.lstrip().startswith(("node ", "/bin/sh", "sh ", "bash ", "zsh ")) and "codex" not in cmd.split()[0]:
                continue                     # (a shell line that only mentions it)
            o = _OUT.search(cmd)
            out[pid] = (cmd, o.group(1).strip("'\"") if o else "")
        return out

    def _poll_runs(self, now):
        cur = self._codex_runs()
        lines = []
        for pid, (cmd, out) in cur.items():
            if pid not in self.runs:
                self.runs[pid] = (cmd, now, out)
        for pid in [p for p in self.runs if p not in cur]:
            cmd, since, out = self.runs.pop(pid)
            done = f"A Codex run started outside the sessions (seen running since {_clock(since)}) ended"
            if out and os.path.isfile(os.path.expanduser(out)):
                said = opening(os.path.expanduser(out))
                done += f"; its answer is the file {out}" + (f": «{said}»" if said else "")
            lines.append(done + ".")
        return lines

    # ------------------------------------------------------------------------------------------- the line's side
    def poll(self):
        """-> update lines for what is new since the last look. Never raises."""
        now = self.clock()
        out = []
        try:
            out += self._poll_files(now)
        except Exception:  # noqa: BLE001
            pass
        try:
            out += self._poll_runs(now)
        except Exception:  # noqa: BLE001
            pass
        return out

    def news(self, since, now=None):
        """-> lines for the head of the seed: files written since `since`, newest first, and Codex runs going now."""
        now = self.clock() if now is None else now
        try:
            files = sorted(((m, p) for p, m in self._files().items() if m >= since), reverse=True)
        except Exception:  # noqa: BLE001
            files = []
        try:
            runs = self._codex_runs()
        except Exception:  # noqa: BLE001
            runs = {}
        out = []
        if files:
            out.append("Replies and reports written to the watched folders since then (newest first; tell these first, "
                       "they are usually what the caller is waiting on):")
            out += ["- " + self._file_line(p, m) for m, p in files[:SHOW]]
            if len(files) > SHOW:
                out.append(f"- … {len(files) - SHOW} more")
        if runs:
            out.append("Codex runs going now, started outside the sessions: " + "; ".join(
                f"pid {pid}" + (f" (its answer goes to {o})" if o else "") for pid, (_c, o) in list(runs.items())[:4]))
        return out
