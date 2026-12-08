"""The hand-off. How what the line passes on to the working session (the copy's flag markers, a call's started and ended
markers; in orchestra mode, the talker's messages to that session while it is open elsewhere) reaches it, and the watch that
confirms each one started a turn there, or says why not. Settings: the [handoff] section (config.py, docs/handoff.md).

    handoffs.send(text) -> (ok, why, hid)     ok False: refused at once (the line keeps an ended marker, as the door's refusal)
    handoffs.poll(facts) -> [Event]           started | failed | waiting | late | done, per hand-off (hid)
    handoffs.presence(p) -> the presence the core is given (a command or a headless resume needs no live process)

Drivers (handoff.driver; empty: the platform's own, inbox on Linux and macOS, headless on Windows, which has no inbox):

  inbox     the session's own inbox socket (door.ClaudeCodeDoor; for Codex, `codex queue`): what the line did before this
            module. The live process takes the text in with whatever permissions THAT process has. A session wrapped by
            another program can refuse every tool in a turn it did not start itself ("PreToolUse:… hook error: The … run is no
            longer active"): the watch sees the refusal and says so.
  headless  the session's own CLI, one process per turn, against the session itself: `claude -p --resume <id>` (never
            --fork-session: the turn belongs in the session's own record), run in the session's own folder, the text on
            stdin; `codex exec resume <id> --json <text>`. One turn at a time: what comes while one runs waits, then goes in
            with the others waiting, in order. A session held by another live process is never resumed beside it (two writers
            split one record): the text goes in through that process (Claude Code: its inbox) at once; only when that
            process takes nothing from outside does it wait up to handoff.hold_s for the process to let go.
  command   any command (handoff.command), the text on its stdin and the session id in $HANDOFF_SESSION_ID, one at a time:
            the plug for a program that wraps the session (a gateway, say). Its exit status is its word.
  auto      handoff.command set: command; a live process holds the session: inbox (Claude Code only); else headless when the
            CLI and the session's record are there; else inbox (whose refusal is held, as before).

The watch (handoff.watch_s > 0): a hand-off is confirmed when a turn starts on it: the headless CLI's own start message, the
session's record showing the text taken in (read / prompt / typed), or for a command any turn in the record after it ran (its
exit 0 when there is no record to follow). No start within watch_s is a failure; a start after that is told as late. A tool
call refused in the turn it started (record.py's "refused") is a failure, told once, with the refusal's own words. Nothing
here speaks: the line turns events into update lines for the talker (line.py)."""
from __future__ import annotations

import dataclasses as dc
import json
import os
import pathlib
import queue
import shutil
import subprocess
import threading
import time

from . import config
from . import door as doors
from . import system

DRIVERS = ("auto", "inbox", "headless", "command")
REFUSE_WINDOW_S = 900.0     # a refused tool this long after the start, with no turn end seen, still counts against it
HELD_KEEP = 64              # the last hand-offs remembered for the session's held notices (door.ClaudeCodeDoor.held)
DONE_GRACE_S = 5.0          # after the CLI says its turn is done, the record (read behind it) may still show a refusal
SESSION_VARIABLE = "HANDOFF_SESSION_ID"     # (the command driver's child: the session id)
_FORBIDDEN = ("--fork-session", "--continue", "-c", "--session-id", "--resume", "-r", "--resume-session-at")
_INBOX_HINT = ("; whatever runs that session refuses tools in a turn its inbox started, so the work cannot be done that way: "
               "set handoff.driver = \"command\" with handoff.command, or give the line a session nothing wraps "
               "(docs/handoff.md)")


@dc.dataclass(frozen=True)
class Event:
    kind: str               # launched | started | failed | waiting | late | done
    hid: int
    why: str = ""
    driver: str = ""


def default_driver(platform=None):
    """The driver an empty handoff.driver means: the inbox where the line can reach one, else headless."""
    return "inbox" if (platform or system.HERE).has_inbox else "headless"


def session_cwd(record, tail=1 << 18):
    """The folder the session works in: the last "cwd" in its record (read from the end; records are hundreds of MB)."""
    try:
        with pathlib.Path(record).open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail))
            lines = f.read().split(b"\n")
    except (OSError, TypeError):
        return None
    for raw in reversed(lines):
        if b'"cwd"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("cwd"), str) and row["cwd"]:
            return row["cwd"]
    return None


def _tail(lines, n=2):
    return " / ".join(x.strip() for x in lines[-n:] if x.strip())[:300]


class Direct:
    """The door itself and no watch: the line's hand-off when it is given none (tests, the replay)."""
    mode = "inbox"

    def __init__(self, door):
        self.door, self.seq = door, 0

    def chosen(self):
        return "inbox"

    def send(self, text, priority=None):
        self.seq += 1
        ok, why = self.door.post(text, priority) if priority else self.door.post(text)
        return ok, why, self.seq

    def presence(self, p):
        return p

    def poll(self, facts=()):
        return []


class InboxDriver:
    name = "inbox"
    busy = False

    def __init__(self, door):
        self.door = door

    def submit(self, hid, text, priority=None):
        # (priority: Claude Code's own field on an inbox message; "now" cuts the running step short: docs/cli-commands.md)
        return self.door.post(text, priority) if priority else self.door.post(text)

    def events(self):
        return []


class _Runner:
    """One child process at a time, in order; what arrives while one runs waits and then goes in together."""
    name = ""
    together = True                 # (texts waiting when the runner frees go in as one, in order)

    def __init__(self, platform=None, env=None, log=None):
        self.platform = platform or system.HERE
        self.env, self.log = env, log or (lambda *a: None)
        self.waiting, self.cv, self.out = [], threading.Condition(), queue.Queue()
        self.current, self.thread = None, None

    @property
    def busy(self):
        return self.current is not None or bool(self.waiting)

    def submit(self, hid, text, priority=None):
        # (priority: an inbox's own; a turn this runner starts has none, so it is the next turn either way)
        with self.cv:
            ahead = self.busy
            self.waiting.append((hid, text))
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, daemon=True)
                self.thread.start()
            self.cv.notify()
        if ahead:
            self._emit("waiting", [hid], "it goes in as the session's next turn, right after the one the line started "
                                         "there before it")
        return True, ""

    def events(self):
        out = []
        while not self.out.empty():
            out.append(self.out.get())
        return out

    def _emit(self, kind, hids, why=""):
        for h in hids:
            self.out.put(Event(kind, h, why, self.name))

    def _loop(self):
        while True:
            with self.cv:
                while not self.waiting:
                    self.cv.wait()
                n = len(self.waiting) if self.together else 1
                batch, self.waiting = self.waiting[:n], self.waiting[n:]
                self.current = batch
            try:
                self._run([h for h, _ in batch], "\n\n".join(t for _, t in batch))
            except Exception as x:  # noqa: BLE001   (a hand-off is never lost without a word)
                self._emit("failed", [h for h, _ in batch], f"the hand-off could not run: {type(x).__name__}: {x}"[:300])
            finally:
                with self.cv:
                    self.current = None

    def _start(self, argv, stdin_text, cwd=None, env=None):
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                             cwd=cwd, env=env, **self.platform.child_options())
        err = []
        t = threading.Thread(target=lambda: err.extend(p.stderr), daemon=True)
        t.start()
        p._err_thread = t
        if stdin_text is not None:
            try:
                p.stdin.write(stdin_text)
                p.stdin.close()
            except OSError:
                pass
        return p, err


def _found(prog):
    return (os.path.isabs(prog) and os.path.exists(prog)) or shutil.which(prog) is not None


class HeadlessDriver(_Runner):
    """The session's CLI against the session itself, one turn per process (see the module text)."""
    name = "headless"

    def __init__(self, harness, session, record, bin=None, extra=(), holder=None, hold_s=600.0, poll_s=1.0, cwd=None,
                 platform=None, env=None, log=None, via_holder=None):
        super().__init__(platform, env, log)
        if harness not in ("claude", "codex"):
            raise ValueError(f"no headless hand-off for {harness!r} (claude or codex)")
        bad = [a for a in extra if a.split("=", 1)[0] in _FORBIDDEN]
        if bad:
            raise ValueError(f"handoff.args may not hold {bad[0]}: the hand-off resumes the session itself, never a copy")
        self.harness, self.session, self.record, self.extra = harness, session, record, list(extra)
        self.bin = list(bin) if bin else [self.platform.which(harness)]
        self.holder, self.hold_s, self.poll_s, self.cwd = holder, hold_s, poll_s, cwd
        self.via_holder = via_holder        # (text -> (ok, why): into the process holding the session, its own way in)

    def why_unavailable(self):
        if self.record() is None:
            return f"no saved record for the session {self.session[:8]}"
        if not _found(self.bin[0]):
            return f"the program {self.bin[0]!r} is not found"
        return ""

    def available(self):
        return not self.why_unavailable()

    def argv(self, text):
        if self.harness == "claude":
            return self.bin + ["-p", "--resume", self.session, "--output-format", "stream-json", "--verbose"] + self.extra
        return self.bin + ["exec", "resume", self.session, "--json"] + self.extra + ["--", text]

    def _run(self, hids, text):
        why = self.why_unavailable()
        if why:
            self._emit("failed", hids, why)
            return
        if self.holder is not None:
            since, told, why_not = time.monotonic(), False, ""
            if self.holder() and self.via_holder is not None:
                ok, why_not = self.via_holder(text)
                if ok:                      # (the process holding it took it: the watch confirms it from the record)
                    self._emit("launched", hids)
                    return
            while True:
                who = self.holder()
                if not who:
                    break
                if not told:
                    told = True
                    self._emit("waiting", hids, f"the session is open in another process ({who}) that took no message from "
                                                f"outside{f' ({why_not})' if why_not else ''}; it goes in as soon as that "
                                                f"process lets go of it")
                if time.monotonic() - since >= self.hold_s:
                    self._emit("failed", hids, f"the process that has the session open ({who}) took no message from outside"
                                               f"{f' ({why_not})' if why_not else ''} and kept it for {self.hold_s:.0f} s, so "
                                               f"nothing went in")
                    return
                time.sleep(self.poll_s)
        cwd = self.cwd
        if self.harness == "claude":
            cwd = cwd or session_cwd(self.record())
            if not cwd or not os.path.isdir(cwd):
                self._emit("failed", hids, f"the session's folder is not known or no longer exists ({cwd or 'none in its record'}); "
                                           f"resumed elsewhere its turn would work in the wrong folder")
                return
        p, err = self._start(self.argv(text), text if self.harness == "claude" else None, cwd=cwd, env=self.env)
        self._emit("launched", hids)
        started = ended = False
        for line in p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            t = ev.get("type")
            if self.harness == "claude":
                if t == "system" and ev.get("subtype") == "init" and not started:
                    started = True
                    sid = ev.get("session_id")
                    if sid and sid != self.session:
                        ended = True
                        self._emit("failed", hids, f"Claude Code started a copy under a new id ({sid[:8]}), not the session "
                                                   f"itself")
                    else:
                        self._emit("started", hids)
                elif t == "result" and not ended:
                    ended = True
                    sub = ev.get("subtype") or ""
                    if ev.get("is_error") or sub != "success":
                        self._emit("failed", hids, f"its turn ended with an error ({sub or 'error'}): "
                                                   f"{str(ev.get('result') or '')[:200]}".rstrip(": "))
                    else:
                        self._emit("done", hids)
            else:
                if t in ("thread.started", "turn.started") and not started:
                    started = True
                    tid = ev.get("thread_id")
                    if t == "thread.started" and tid and tid != self.session:
                        ended = True
                        self._emit("failed", hids, f"Codex started a new thread ({tid[:8]}), not the session itself")
                    else:
                        self._emit("started", hids)
                elif t in ("turn.failed", "error") and not ended:
                    ended = True
                    msg = (ev.get("error") or {}).get("message") if isinstance(ev.get("error"), dict) else ev.get("message")
                    self._emit("failed", hids, f"its turn failed: {str(msg or t)[:200]}")
                elif t == "turn.completed" and not ended:
                    ended = True
                    self._emit("done", hids)
        rc = p.wait()
        et = getattr(p, "_err_thread", None)
        if et is not None:
            et.join(timeout=1.0)
        if not ended:
            said = _tail(err)
            name = pathlib.Path(self.bin[-1]).name if self.bin[0] != self.harness else self.harness
            self._emit("failed", hids, f"the {name} run ended (exit status {rc}) without finishing its turn"
                                       + (f": {said}" if said else ""))


class CommandDriver(_Runner):
    """Any command: the text on its stdin, the session id in $HANDOFF_SESSION_ID (see the module text)."""
    name = "command"
    together = False                # (one hand-off per run: the command may deliver each as its own message)

    def __init__(self, command, session="", platform=None, env=None, log=None):
        super().__init__(platform, env, log)
        self.command, self.session = command, session
        self.argv = self.platform.split_command(command)
        if not self.argv:
            raise ValueError("handoff.command is empty")

    def _run(self, hids, text):
        if not _found(self.argv[0]):
            self._emit("failed", hids, f"the hand-off command's program {self.argv[0]!r} is not found")
            return
        env = dict(self.env, **{SESSION_VARIABLE: self.session}) if self.env is not None else \
            config.child_environment(**{SESSION_VARIABLE: self.session})
        p, err = self._start(self.argv, text, env=env)
        self._emit("launched", hids)
        out = p.stdout.read()
        rc = p.wait()
        et = getattr(p, "_err_thread", None)
        if et is not None:
            et.join(timeout=1.0)
        if rc != 0:
            said = _tail(err) or _tail(out.splitlines())
            self._emit("failed", hids, f"the hand-off command failed (exit status {rc})" + (f": {said}" if said else ""))
        else:
            self._emit("done", hids)


class Handoffs:
    """The line's one way in (see the module text): the chosen driver per hand-off, and the watch over each."""

    def __init__(self, drivers, mode="auto", door=None, watch_s=0.0, clock=time.time, has_record=None, log=None,
                 inbox_when_live=True):
        if mode != "auto" and mode not in drivers:
            raise ValueError(f"handoff.driver = {mode!r}: no such driver here ({', '.join(sorted(drivers))})")
        self.drivers, self.mode, self.door, self.watch_s, self.clock = drivers, mode, door, watch_s, clock
        self.has_record = has_record or (lambda: door is not None and door.record() is not None)
        self.log = log or (lambda *a: None)
        self.open, self.seq = {}, 0
        self.sent = []                  # [(hid, text, driver)]: lately sent, for the session's held notices (door.held)
        self._lock = threading.RLock()  # (orchestra mode: the talker's tool calls send from the bridge's thread)
        self.inbox_when_live = inbox_when_live  # (False for Codex: its door is there when the thread is saved, not live)

    def _pick(self):
        if self.mode != "auto":
            return self.drivers[self.mode]
        d = self.drivers
        if "command" in d:
            return d["command"]
        if "headless" in d and d["headless"].busy:
            return d["headless"]            # (its own turn runs: what comes next waits for it, never goes in beside it)
        if "inbox" in d and self.inbox_when_live and self.door is not None and self.door.present().there:
            return d["inbox"]
        if "headless" in d and d["headless"].available():
            return d["headless"]
        return d.get("inbox") or next(iter(d.values()))

    def chosen(self):
        return self._pick().name

    def presence(self, p):
        d = self._pick()
        if d.name == "inbox":
            return p
        if d.name == "headless":
            why = d.why_unavailable() if not d.busy else ""
            return doors.Presence(not why, why, p.pid)
        return doors.Presence(True, "", p.pid)

    def send(self, text, priority=None):
        """priority (the inbox driver: Claude Code's own field; "now" steers): ignored by the other drivers."""
        with self._lock:
            return self._send(text, priority)

    def _send(self, text, priority=None):
        d = self._pick()
        self.seq += 1
        hid = self.seq
        ok, why = d.submit(hid, text, priority) if priority else d.submit(hid, text)
        if not ok:
            return False, why, hid
        self.sent = self.sent[-(HELD_KEEP - 1):] + [(hid, text, d.name)]
        now = self.clock()
        watch = self.watch_s > 0
        if d.name == "inbox" and not watch:
            return True, "", hid            # (no watch: the inbox is the door, exactly as before; nothing is followed)
        self.open[hid] = {"text": text, "driver": d.name, "state": "queued" if d.name != "inbox" else "sent",
                          "deadline": now + self.watch_s if watch and d.name == "inbox" else None, "sent_at": now,
                          "started_at": None, "refused": False, "refuse_until": None}
        self.log(f"hand-off {hid} by {d.name}: {text[:80]}")
        return True, "", hid

    def _ev(self, kind, hid, why=""):
        return Event(kind, hid, why, self.open[hid]["driver"])

    def _start(self, hid, out, now):
        h = self.open[hid]
        if h["state"] in ("queued", "sent", "timed_out", "held"):
            out.append(self._ev("started", hid) if h["state"] in ("queued", "sent") else
                       self._ev("late", hid, "it was approved in the session's terminal and a turn started on it"
                                if h["state"] == "held" else "a turn started on it after all"))
            h["state"], h["started_at"], h["refuse_until"] = "started", now, now + REFUSE_WINDOW_S

    def _held(self, out):
        """The session holds a message the line sent for its user's approval (Claude Code's "Held peer message": the
        session bypasses permission prompts and the message's attestation was missing or did not match): told at once,
        with the session's name and its own reason, so the caller hears it; never a silence or a timeout."""
        held = getattr(self.door, "held", None)
        if held is None:
            return
        try:
            notices = held()
        except Exception as x:  # noqa: BLE001        (a record that cannot be read never breaks the watch)
            self.log(f"hand-off: held notices unreadable: {type(x).__name__}")
            return
        if not notices:
            return
        try:
            name = self.door.session_name() if hasattr(self.door, "session_name") else None
        except Exception:  # noqa: BLE001
            name = None
        label = f"the session «{name}»" if name and not name.startswith("the ") else (name or "the working session")
        for text, cause in notices:
            hit = next(((hid, drv) for hid, t, drv in reversed(self.sent) if t == text), None)
            if hit is None:
                continue
            hid, drv = hit
            if hid in self.open:
                self.open[hid]["state"] = "held"
            why = f"{label} is holding my message for approval in its terminal" + (f"; its own words: «{cause}»" if cause else "")
            out.append(Event("held", hid, why, drv))

    def poll(self, facts=()):
        with self._lock:
            return self._poll(facts)

    def _poll(self, facts):
        now, out = self.clock(), []
        self._held(out)
        for d in self.drivers.values():
            for e in d.events():
                h = self.open.get(e.hid)
                if h is None:
                    continue
                if e.kind == "launched":
                    if h["state"] == "queued":
                        h["state"], h["deadline"] = "sent", (now + self.watch_s if self.watch_s > 0 else None)
                elif e.kind == "started":
                    self._start(e.hid, out, now)
                elif e.kind == "done":
                    if h["state"] in ("queued", "sent", "timed_out") and (h["driver"] != "command" or not self.has_record()):
                        self._start(e.hid, out, now)
                    if h["state"] == "started":
                        h["state"] = "done"
                        h["refuse_until"] = min(h["refuse_until"], now + DONE_GRACE_S)   # (the record is read behind the CLI)
                        out.append(self._ev("done", e.hid))
                elif e.kind == "failed":
                    if h["state"] != "failed":
                        h["state"] = "failed"
                        out.append(self._ev("failed", e.hid, e.why))
                elif e.kind == "waiting":
                    out.append(self._ev("waiting", e.hid, e.why))
        for f in facts:
            kind = f[0]
            if kind in ("read", "prompt", "typed"):
                for hid, h in self.open.items():
                    if h["state"] in ("queued", "sent", "timed_out", "held") and h["text"] in str(f[1]):
                        self._start(hid, out, now)
            elif kind in ("said", "step"):
                for hid, h in self.open.items():
                    if h["driver"] == "command" and h["state"] in ("sent", "timed_out"):
                        self._start(hid, out, now)
            elif kind == "refused" and self.watch_s > 0:
                live = [hid for hid, h in self.open.items() if h["state"] in ("started", "done") and not h["refused"]
                        and h["refuse_until"] is not None and now < h["refuse_until"]]
                if live:
                    hid = live[-1]
                    self.open[hid]["refused"], self.open[hid]["state"] = True, "failed"
                    hint = _INBOX_HINT if self.open[hid]["driver"] == "inbox" else ""
                    out.append(self._ev("failed", hid, f"a turn started on it, but its tools were refused: «{str(f[2])[:200]}»{hint}"))
            elif kind == "turn_end":
                for h in self.open.values():
                    if h["state"] in ("started", "done"):
                        h["state"], h["refuse_until"] = "done", min(h["refuse_until"] or now, now)
        for hid, h in self.open.items():
            if h["state"] == "sent" and h["deadline"] is not None and now >= h["deadline"]:
                h["state"] = "timed_out"
                out.append(self._ev("failed", hid, f"no turn started on it within {self.watch_s:g} s"))
        for hid in [k for k, h in self.open.items() if h["state"] in ("done", "failed", "timed_out", "held")
                    and now - h["sent_at"] > REFUSE_WINDOW_S]:
            del self.open[hid]
        return out


def build(cfg, door, session, record, harness="claude", platform=None, log=None, follow=True):
    """The line's hand-off from the [handoff] settings and the working session (server.py). A bad setting stops the start
    (ValueError), never a call. follow False: the line does not follow the session's record (orchestra mode), so a
    command's exit 0 confirms it."""
    platform = platform or system.HERE
    h = cfg.handoff
    mode = (h.driver or default_driver(platform)).strip()
    if mode not in DRIVERS:
        raise ValueError(f"handoff.driver = {mode!r}: one of {', '.join(DRIVERS)}")
    bin_ = platform.split_command(h.program) if h.program.strip() else None
    extra = platform.split_command(h.args) if h.args.strip() else []

    def holder():
        p = door.present() if harness == "claude" else None
        return f"pid {p.pid}" if p is not None and p.there else None

    drivers = {"inbox": InboxDriver(door),
               "headless": HeadlessDriver(harness, session, record, bin=bin_, extra=extra, holder=holder, hold_s=h.hold_s,
                                          cwd=(cfg.session.working_dir or None) if harness == "codex" else None,
                                          platform=platform, log=log,
                                          via_holder=door.post if harness == "claude" else None)}
    cmd = h.command.strip()
    if cmd:
        drivers["command"] = CommandDriver(cmd, session=session, platform=platform, log=log)
    elif mode == "command":
        raise ValueError("handoff.driver = \"command\" needs handoff.command (the command the hand-off text is piped to)")
    return Handoffs(drivers, mode=mode, door=door, watch_s=h.watch_s, log=log, inbox_when_live=harness == "claude",
                    has_record=None if follow else (lambda: False))
