"""One headless turn of one session: its process, its reader, steering, interrupt, live settings.

A run holds its session's file lock (`flock` on <locks>/<cli>-<id>.lock) for its whole life, so no second line on this
machine runs the same session at once. Events go to `on_event(run, event)` on the reader thread:

    ("session", id)              the run's session id (a new session learns it here)
    ("text", text)               a whole message the session wrote
    ("tool", name, input)        a tool it started
    ("ask", request_id, tool, input, extra)   the CLI waits on a permission prompt (or a question, a plan) for the line to
                                 answer (answer()); while one waits, the quiet watchdog does not count
    ("ask_cancel", request_id)   the CLI dropped a request it had made
    ("done", status, detail)     the run is over: finished | stopped | failed, with why; the lock is released before this

Spooled runs (orchestra.adopt_runs): the CLI writes its output to files in a spool folder instead of a pipe to the line,
so a restart of the line does not kill it (a pipe's reader gone, its next write would). The line notes each spooled run
in a registry (Orchestrator: runs.json); after a restart, Adopted(entry) follows the same files: it replays what was
written while the line was down, then reads on until the process ends. An adopted run takes no input (its stdin went with
the old line): what is sent to it waits for its turn's end, as for any session busy elsewhere.
"""
from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import threading
import time
import uuid

from .. import system

BG_NUDGES = 1           # a turn that ends with its own background work still running is sent on to wait for it, this often
                        # (3 before 2026-12-11: a session whose work had ended answered three nudges, burying its result)
BG_WAIT = ("Your background work ({n}) is still running, and this process ends when your turn ends, which would stop it "
           "unfinished. Wait for it to finish now (block on its output with the task-output tools, or poll its output "
           "files), then report what it found. Do not start anything new.")
SPOOL_POLL_S = 0.05     # a spooled run's output file is looked at this often for new lines
CLOSE_GRACE_S = 2.0     # stream-json (Claude Code): stdin stays open this long after a turn's result with nothing new, so
                        # input the CLI queued itself (a command or a message that came after the turn) starts its next turn

class Busy(Exception):
    """The session's lock is held by another process on this machine."""


def _lock(path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        system.HERE.lock(fd)                # (flock; msvcrt on Windows)
    except OSError:
        os.close(fd)
        raise Busy(str(path)) from None
    return fd


class Run:
    def __init__(self, adapter, argv, cwd, prompt, on_event, *, locks=None, session=None, quiet_s=180.0, env=None,
                 spool=None):
        self.adapter, self.argv, self.cwd, self.prompt = adapter, list(argv), cwd, prompt
        self.spool = pathlib.Path(spool) if spool else None     # (output to files here: the run outlives the line)
        self.out_path = self.err_path = None
        self.on_event, self.locks, self.quiet_s, self.env = on_event, locks, quiet_s, env
        self.session_id = session
        self.p, self.lock_fd = None, None
        self.cut = False                    # interrupted on purpose: its end is "stopped"
        self.end = None                     # (status, detail) from the CLI's own end event
        self.done = threading.Event()
        self.tools, self.texts = 0, []
        self.bg_open, self.bg_nudges = 0, 0      # background work it started and not yet told ended; times sent on to wait
        self.asks = {}                      # request_id -> (tool, input, extra): the CLI waits for each answer
        self.replies = {}                   # request_id -> [Event, ok, why]: a control request of mine awaiting its reply
        self.started = time.time()
        self.last_out = time.monotonic()
        self._w = threading.Lock()          # (one writer of the run's stdin)
        self._stdin_open = False
        self._last_write = time.monotonic()
        self.close_grace_s = CLOSE_GRACE_S
        self._err = b""
        self._timers = []
        self._err_thread = None
        self._parse = adapter.new_parser() if hasattr(adapter, "new_parser") else adapter.parse

    @property
    def pid(self):
        return self.p.pid if self.p is not None else None

    @property
    def alive(self):
        return self.p is not None and self.p.poll() is None

    def _take_lock(self, sid):
        if self.locks is None or self.lock_fd is not None or not sid:
            return
        self.lock_fd = _lock(pathlib.Path(self.locks) / f"{self.adapter.name}-{sid}.lock")

    def _release(self):
        if self.lock_fd is not None:
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def start(self):
        """Raises Busy (another process holds the session) or OSError (the CLI did not start)."""
        self._take_lock(self.session_id)
        via = self.adapter.prompt_via
        out = err = None
        if self.spool is not None:
            self.spool.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.spool, 0o700)
            except OSError:
                pass
            tag = f"{self.adapter.name}-{uuid.uuid4().hex[:12]}"
            self.out_path, self.err_path = self.spool / f"{tag}.out", self.spool / f"{tag}.err"
            out = open(os.open(self.out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")
            err = open(os.open(self.err_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb")
        try:
            self.p = subprocess.Popen(self.argv, cwd=self.cwd, env=self.env, **system.HERE.child_options(),
                                      stdin=subprocess.PIPE if via in ("stream", "stdin") else subprocess.DEVNULL,
                                      stdout=out or subprocess.PIPE, stderr=err or subprocess.PIPE)
        except OSError:
            self._release()
            self.drop_spool()
            raise
        finally:
            for f in (out, err):
                if f is not None:
                    f.close()
        if via == "stream":
            self._stdin_open = True
            self._write(self.adapter.user_line(self.prompt))
        elif via == "stdin":
            try:
                self.p.stdin.write(self.prompt.encode())
                self.p.stdin.close()
            except OSError:
                pass
        threading.Thread(target=self._read, daemon=True).start()
        if self.spool is None:
            self._err_thread = threading.Thread(target=self._read_err, daemon=True)
            self._err_thread.start()
        threading.Thread(target=self._watch, daemon=True).start()

    def drop_spool(self):
        """The run is over and told: its output files go."""
        for p in (self.out_path, self.err_path):
            if p is not None:
                try:
                    p.unlink()
                except OSError:
                    pass

    def entry(self):
        """What the registry keeps of a spooled run (Adopted reads it back after a restart)."""
        return {"cli": self.adapter.name, "sid": self.session_id, "pid": self.pid, "exe": os.path.basename(self.argv[0]),
                "out": str(self.out_path) if self.out_path else "", "err": str(self.err_path) if self.err_path else "",
                "cwd": str(self.cwd or ""), "prompt": (self.prompt or "")[:2000], "started": self.started,
                "tools": self.tools}

    def _write(self, line):
        with self._w:
            if not self._stdin_open or line is None:
                return False
            try:
                self.p.stdin.write((line + "\n").encode())
                self.p.stdin.flush()
                self._last_write = time.monotonic()
                return True
            except OSError:
                self._stdin_open = False
                return False

    def _close_later(self):
        """After a turn's result: stdin closes once nothing has come or gone for close_grace_s and no new turn started (a
        new turn clears self.end; its own result schedules this again)."""
        def go():
            while True:
                time.sleep(0.1)
                with self._w:
                    if not self._stdin_open or self.end is None:
                        return
                    if time.monotonic() - max(self.last_out, self._last_write) < self.close_grace_s:
                        continue
                    self._stdin_open = False
                    try:
                        self.p.stdin.close()
                    except OSError:
                        pass
                    return
        threading.Thread(target=go, daemon=True).start()

    def _close_stdin(self):
        with self._w:
            if self._stdin_open:
                self._stdin_open = False
                try:
                    self.p.stdin.close()
                except OSError:
                    pass

    # ----------------------------------------------------------------------------------------- acts on the running turn
    def steer(self, text, priority=None):
        """A message into the running process's input (only where the CLI takes input while it runs: Claude Code), with
        the CLI's own priority (None: its default, the running turn's next step; "now": it interrupts the turn and takes
        the message). The CLI queues it itself. -> True when written."""
        if not self.adapter.live_input:
            return False
        return self._write(self.adapter.user_line(text, priority))

    def answer(self, request_id, behavior, tool_input=None, message="", permissions=None):
        """Answer a request the CLI is waiting on (Claude Code's can_use_tool). -> True when written."""
        if request_id not in self.asks or not hasattr(self.adapter, "answer_line"):
            return False
        ok = self._write(self.adapter.answer_line(request_id, behavior, tool_input, message, permissions))
        if ok:
            self.asks.pop(request_id, None)
            self.last_out = time.monotonic()
        return ok

    def control(self, kind, value, wait_s=4.0):
        """A setting changed on the running turn (Claude Code: model, permission) -> (ok, why): ok True when the CLI
        confirmed it, False when it refused (why: its own words) or the line could not write it, None when it wrote it
        but no reply came within wait_s. Before 2026-12-10 a refusal (bypassPermissions on a session not launched to
        allow it) was reported to the caller as done, and the permission prompts kept coming."""
        line = self.adapter.control_line(kind, value)
        if line is None or self.end is not None:
            return False, "no running turn takes it"
        rid = json.loads(line)["request_id"]
        slot = self.replies[rid] = [threading.Event(), None, ""]
        try:
            if not self._write(line):
                return False, "the running turn's input is closed"
            if not slot[0].wait(wait_s):
                return None, f"no reply in {wait_s:.0f} s"
            return slot[1], slot[2]
        finally:
            self.replies.pop(rid, None)

    def _schedule_timer(self, delay, fn, args=()):
        t = threading.Timer(delay, fn, args=args)
        t.daemon = True
        with self._w:
            if self.done.is_set():
                return
            self._timers.append(t)
        t.start()

    def _cancel_timers(self):
        with self._w:
            timers, self._timers = self._timers, []
        for t in timers:
            t.cancel()

    def interrupt(self):
        if not self.alive:
            return
        self.cut = True
        if self.adapter.live_input and self._write(self.adapter.control_line("interrupt")):
            self._schedule_timer(5.0, self._hard_stop, args=(False,))      # (no end within 5 s: the signal)
            return
        self._hard_stop(False)

    def _hard_stop(self, force):
        """force False: SIGINT to the run's process group (then a kill after 10 s); True: SIGKILL (system.signal_group)."""
        if self.alive:
            system.HERE.signal_group(self.p, force=force)
            if not force:
                self._schedule_timer(10.0, self._hard_stop, args=(True,))

    def stop(self):
        """The line is stopping: interrupt, then kill."""
        self.interrupt()
        if self.p is not None:
            try:
                self.p.wait(8)
            except subprocess.TimeoutExpired:
                self._hard_stop(True)

    # ----------------------------------------------------------------------------------------- reading
    def _watch(self):
        while not self.done.is_set() and self.alive:
            time.sleep(min(1.0, self.quiet_s / 4))
            if self.asks:                   # (waiting on the caller, not hung)
                self.last_out = time.monotonic()
                continue
            if self.alive and time.monotonic() - self.last_out > self.quiet_s:
                with self._w:
                    self.end = self.end or ("failed", f"no output for {self.quiet_s:.0f} s")
                self._hard_stop(True)
                return

    def _read_err(self):
        for chunk in iter(lambda: self.p.stderr.read1(4096), b""):
            self._err = (self._err + chunk)[-4096:]
        self.p.stderr.close()

    def _lines(self):
        """The CLI's output, line by line, as it comes (a pipe, or the spool file followed until the process ends)."""
        if self.out_path is None:
            yield from self.p.stdout
            return
        yield from tail(self.out_path, lambda: self.alive)

    def _read(self):
        try:
            for raw in self._lines():
                self.last_out = time.monotonic()
                for ev in self._parse(raw.decode("utf-8", "replace")):
                    self._event(ev)
        except Exception as x:  # noqa: BLE001
            with self._w:
                self.end = self.end or ("failed", f"reader: {type(x).__name__}")
            self._hard_stop(True)
        self._close_stdin()
        rc = self._exit_code()
        if self.err_path is not None:
            self._err = _tail_bytes(self.err_path)
        if self._err_thread is not None:
            self._err_thread.join(timeout=0.5)
        self._cancel_timers()
        with self._w:
            end = self.end
        status, detail = end or (("stopped", "") if self.cut else ("finished", "") if rc == 0
                                 else ("failed", "it ended without a result while the line was restarting or after")
                                 if rc is None else ("failed", f"exit {rc}: {self._err_tail()}"))
        if self.cut and status != "finished":
            status, detail = "stopped", ""
        self._release()
        self.done.set()
        self.on_event(self, ("done", status, detail))

    def _exit_code(self):
        rc = self.p.wait()
        if self.p.stdout is not None:
            self.p.stdout.close()
        return rc

    def _err_tail(self):
        lines = [ln for ln in self._err.decode("utf-8", "replace").splitlines() if ln.strip()]
        return (lines[-1] if lines else "no error text")[:200]

    def _event(self, ev):
        kind = ev[0]
        if kind == "session":
            with self._w:
                if self.end is not None and self.adapter.prompt_via == "stream":
                    self.end = None         # (a new turn in the same process: input the CLI had queued)
            if self.session_id is None:
                self.session_id = ev[1]
                try:
                    self._take_lock(ev[1])
                except Busy:
                    pass                    # (a new session: nobody else can hold it)
            self.on_event(self, ev)
        elif kind == "text":
            self.texts.append(ev[1])
            self.on_event(self, ev)
        elif kind == "tool":
            self.tools += 1
            inp = ev[2] if len(ev) > 2 and isinstance(ev[2], dict) else {}
            if str(inp.get("run_in_background", "")).lower() in ("true", "1"):
                self.bg_open += 1           # (background work it started: its process must outlive the turn)
            elif ev[1] in ("TaskStop", "KillShell", "KillBash"):
                self.bg_open = max(0, self.bg_open - 1)     # (it stopped its own: no notice of that one comes)
            self.on_event(self, ev)
        elif kind == "ask":
            self.asks[ev[1]] = (ev[2], ev[3], ev[4], time.time())
            self.on_event(self, ev)
        elif kind == "bg_note":
            if ev[1] in ("completed", "failed", "stopped", "killed", "error", "cancelled", ""):
                self.bg_open = max(0, self.bg_open - 1)
        elif kind == "control_reply":
            slot = self.replies.get(ev[1])
            if slot is not None:
                slot[1], slot[2] = ev[2], ev[3]
                slot[0].set()
        elif kind == "ask_cancel":
            if self.asks.pop(ev[1], None) is not None:
                self.on_event(self, ev)
        elif kind == "end":
            # (mdad 2026-12-11: sessions "keep stopping unfinished". A turn that launched background work (an agent or a shell
            # run in the background) and then ended had its process closed 2 s later, which killed that work; Claude Code
            # recorded "didn't finish before the previous session ended". The run is sent on, in the same process, to wait
            # for it and report.)
            if (ev[1] == "finished" and self.bg_open > 0 and self.bg_nudges < BG_NUDGES and self.adapter.live_input
                    and self.steer(BG_WAIT.format(n=f"{self.bg_open} task{'s' if self.bg_open != 1 else ''}"))):
                self.bg_nudges += 1
                return
            with self._w:
                self.end = (ev[1], ev[2])
            if self.adapter.prompt_via == "stream":
                self._close_later()         # (the turn is over: the process ends, unless the CLI starts what it queued)
        elif kind == "error" and self.end is None:
            self._err = (self._err + ev[1].encode())[-4096:]


def tail(path, alive, poll_s=None):
    """A growing file's complete lines (bytes) as they are written, until alive() is False; then what is left."""
    poll_s = SPOOL_POLL_S if poll_s is None else poll_s
    buf = b""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if chunk:
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    yield ln + b"\n"
                continue
            if not alive():
                rest = f.read()
                buf += rest
                if rest:
                    continue
                if buf.strip():
                    yield buf
                return
            time.sleep(poll_s)


def _tail_bytes(path, n=4096):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - n))
            return f.read()
    except OSError:
        return b""


def pid_alive(pid, exe=""):
    """Is `pid` running, and (when `exe` is given) is it still that program (not a reused pid)?"""
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    if not exe:
        return True
    try:
        r = subprocess.run(["ps", "-p", str(int(pid)), "-o", "command="], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return True                         # (cannot tell: taken as alive; the output file still ends it)
    cmd = r.stdout.strip()
    return bool(cmd) and exe.lower() in cmd.lower()       # (a framework Python shows as "Python")


class Adopted(Run):
    """A spooled run started by an earlier life of the line, followed again from its registry entry. Its output so far is
    replayed silently (its texts, tool count, asks, end), then followed live. It takes no input."""

    def __init__(self, adapter, entry, on_event, *, locks=None, quiet_s=180.0):
        super().__init__(adapter, [entry.get("exe") or adapter.name], entry.get("cwd") or None, entry.get("prompt") or "",
                         on_event, locks=locks, session=entry.get("sid") or None, quiet_s=quiet_s)
        self.entry_ = dict(entry)
        self._pid = int(entry.get("pid") or 0)
        self.exe = entry.get("exe") or ""
        self.out_path = pathlib.Path(entry["out"]) if entry.get("out") else None
        self.err_path = pathlib.Path(entry["err"]) if entry.get("err") else None
        self.spool = self.out_path.parent if self.out_path else None
        self.started = float(entry.get("started") or time.time())
        self.adopted = True
        self._alive_cache = (0.0, True)

    @property
    def pid(self):
        return self._pid or None

    @property
    def alive(self):
        at, ok = self._alive_cache
        if ok and time.monotonic() - at > 0.5:      # (ps at most twice a second)
            ok = pid_alive(self._pid, self.exe)
            self._alive_cache = (time.monotonic(), ok)
        return ok

    def replay(self):
        """What it wrote while the line was down, read without telling anyone -> how many bytes were read."""
        if self.out_path is None or not self.out_path.exists():
            return 0
        tell, self.on_event = self.on_event, (lambda run, ev: None)
        try:
            data = self.out_path.read_bytes()
            done = data.rfind(b"\n") + 1
            for raw in data[:done].split(b"\n")[:-1]:
                for ev in self._parse(raw.decode("utf-8", "replace") + "\n"):
                    self._event(ev)
        finally:
            self.on_event = tell
        return done

    def start(self):
        """Raises Busy when another process holds the session's lock."""
        if getattr(self, "_offset", None) is None:
            self._offset = self.replay()
        self._take_lock(self.session_id)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()

    def _lines(self):
        if self.out_path is None or not self.out_path.exists():
            return
        gen = tail(self.out_path, lambda: self.alive)
        skipped = 0
        for raw in gen:                     # (the replayed part is skipped: its events are counted already)
            if skipped < getattr(self, "_offset", 0):
                skipped += len(raw)
                continue
            yield raw

    def _exit_code(self):
        return None                         # (not this line's child: its exit code is not known; its end event says)

    def _read(self):
        super()._read()

    def _write(self, line):
        return False                        # (its input went with the line that started it)

    def _hard_stop(self, force):
        if self.alive:
            try:
                os.killpg(self._pid, signal.SIGKILL if force else signal.SIGINT)
            except OSError:
                try:
                    os.kill(self._pid, signal.SIGKILL if force else signal.SIGINT)
                except OSError:
                    pass
            if not force:
                self._schedule_timer(10.0, self._hard_stop, args=(True,))

    def stop(self):
        self.interrupt()
