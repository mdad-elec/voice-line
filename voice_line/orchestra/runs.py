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
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import threading
import time

from .. import system

BG_NUDGES = 1           # a turn that ends with its own background work still running is sent on to wait for it, this often
                        # (3 before 2026-12-11: a session whose work had ended answered three nudges, burying its result)
BG_WAIT = ("Your background work ({n}) is still running, and this process ends when your turn ends, which would stop it "
           "unfinished. Wait for it to finish now (block on its output with the task-output tools, or poll its output "
           "files), then report what it found. Do not start anything new.")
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
    def __init__(self, adapter, argv, cwd, prompt, on_event, *, locks=None, session=None, quiet_s=180.0, env=None):
        self.adapter, self.argv, self.cwd, self.prompt = adapter, list(argv), cwd, prompt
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
        try:
            self.p = subprocess.Popen(self.argv, cwd=self.cwd, env=self.env, **system.HERE.child_options(),
                                      stdin=subprocess.PIPE if via in ("stream", "stdin") else subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError:
            self._release()
            raise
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
        self._err_thread = threading.Thread(target=self._read_err, daemon=True)
        self._err_thread.start()
        threading.Thread(target=self._watch, daemon=True).start()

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

    def _read(self):
        try:
            for raw in self.p.stdout:
                self.last_out = time.monotonic()
                for ev in self._parse(raw.decode("utf-8", "replace")):
                    self._event(ev)
        except Exception as x:  # noqa: BLE001
            with self._w:
                self.end = self.end or ("failed", f"reader: {type(x).__name__}")
            self._hard_stop(True)
        self._close_stdin()
        rc = self.p.wait()
        self.p.stdout.close()
        if self._err_thread is not None:
            self._err_thread.join(timeout=0.5)
        self._cancel_timers()
        with self._w:
            end = self.end
        status, detail = end or (("stopped", "") if self.cut else ("finished", "") if rc == 0
                                 else ("failed", f"exit {rc}: {self._err_tail()}"))
        if self.cut and status != "finished":
            status, detail = "stopped", ""
        self._release()
        self.done.set()
        self.on_event(self, ("done", status, detail))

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
