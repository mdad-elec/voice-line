"""Bounds for any run that forks the working session (2026-11-29: the replays used up the seat's 5-hour limit,
which silenced the live line, and every fork writes a session transcript onto the disk).

  preflight()           refuse to start: the disk under MIN_FREE_GB free, or a call open on the live line
  Budget                hard caps on turns and on input tokens (input + cache read + cache write) for the whole run
  remove_fork_record()  delete one fork's own transcript when its call ends (never the working session's)"""
import json
import os
import pathlib
import re
import shutil

# Environment (nothing here names a machine):
#   REPLAY_SESSION   the id of the working session the forks are made from (never deleted)
#   REPLAY_PROJECTS  the folder where Claude Code keeps that session's records (default: the one for a run with cwd = home)
#   LIVE_THREAD      the live line's thread file, read only, to refuse a run while a call is open (default: no check)
#   REPLAY_DISK      the disk whose free space is checked (default /)
PARENT = os.environ.get("REPLAY_SESSION", "")
PROJECTS = pathlib.Path(os.environ.get("REPLAY_PROJECTS") or pathlib.Path.home() / ".claude/projects" / str(pathlib.Path.home()).replace("/", "-"))
LIVE_THREAD = pathlib.Path(os.environ["LIVE_THREAD"]) if os.environ.get("LIVE_THREAD") else None
DISK = os.environ.get("REPLAY_DISK", "/")
MIN_FREE_GB = 20
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class CapHit(Exception):
    pass


def free_gb(path=DISK):
    return shutil.disk_usage(path).free / 1e9


def live_call_open(thread=LIVE_THREAD):
    """The live line's own thread (read only): a call_start with no call_end after it is an open call. (No token is read.)"""
    if thread is None:
        return False
    try:
        data = pathlib.Path(thread).read_bytes()[-2_000_000:]
    except OSError:
        return False
    state = False
    for raw in data.splitlines():
        if b'"call_start"' in raw or b'"call_end"' in raw:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if e.get("what") == "call_start":
                state = True
            elif e.get("what") == "call_end":
                state = False
    return state


def preflight(min_free_gb=MIN_FREE_GB, disk=DISK, thread=LIVE_THREAD):
    """-> None, or the reason this run must not start."""
    gb = free_gb(disk)
    if gb < min_free_gb:
        return f"refused: {disk} has {gb:.1f} GB free (under {min_free_gb} GB)"
    if live_call_open(thread):
        return "refused: a call is open on the live line"
    return None


class Budget:
    def __init__(self, max_turns, max_tokens):
        self.max_turns, self.max_tokens = int(max_turns), int(max_tokens)
        self.turns = self.tokens = 0
        self.by_kind = {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}

    @staticmethod
    def tokens_of(usage):
        u = usage or {}
        return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))

    def add(self, usage):
        self.turns += 1
        self.tokens += self.tokens_of(usage)
        for k in self.by_kind:
            self.by_kind[k] += int((usage or {}).get(k) or 0)

    def check(self):
        """Raise CapHit before the next turn if either cap is reached."""
        if self.turns >= self.max_turns:
            raise CapHit(f"turn cap hit: {self.turns} of {self.max_turns} turns")
        if self.tokens >= self.max_tokens:
            raise CapHit(f"token cap hit: {self.tokens} of {self.max_tokens} input tokens")


def remove_fork_record(session_id, projects=PROJECTS, parent=PARENT):
    """Delete one fork's transcript. -> bytes removed. Refuses the parent, anything not a session id, anything outside."""
    if not session_id or session_id == parent or not _UUID.match(session_id):
        return 0
    path = pathlib.Path(projects) / f"{session_id}.jsonl"
    if not path.is_file() or path.parent != pathlib.Path(projects):
        return 0
    size = path.stat().st_size
    path.unlink()
    side = pathlib.Path(projects) / session_id
    if side.is_dir():
        shutil.rmtree(side)
    return size
