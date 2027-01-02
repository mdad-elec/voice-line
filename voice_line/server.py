"""The server. The line on its port: the page socket (the protocol the WebRTC leg and the phone page already speak), the audio
shell of the open call, the door into the working session and the follower of its record. It wires the shells to the core and
decides nothing. Its settings are the [line], [session] and [copy] sections of the configuration (config.py); nothing here
names a machine, a person or a session. session.provider, session.id and copy.model are required (see talker_settings)."""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shlex
import shutil
import sys
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response  # noqa: E402

from . import approvals  # noqa: E402
from . import config  # noqa: E402
from . import core as C  # noqa: E402
from . import door as doors  # noqa: E402
from . import handoff as handoffs  # noqa: E402
from . import system  # noqa: E402
from . import key  # noqa: E402
from . import line as runtime  # noqa: E402
from . import caller  # noqa: E402
from . import page_state  # noqa: E402
from . import calls_view  # noqa: E402
from . import pick  # noqa: E402
from . import talker_catalog  # noqa: E402
from . import working_sound  # noqa: E402
from .cue import RTC_CUE_OUT as rtc_cue_out  # noqa: E402
from . import record as records  # noqa: E402
from .providers import claude  # noqa: E402

CFG = config.settings()
STATE = pathlib.Path(CFG.line.state_dir)
TOKEN = pathlib.Path(CFG.line.key_file)
PORT = CFG.line.port
SESSION = CFG.session.id
ORCHESTRA = CFG.orchestra.on        # the talker as orchestrator of the CLI sessions (docs/orchestrator.md): no working session
DOOR_POLL_S = CFG.session.poll_s    # the session record is read this often
HELD_TICK_S = 0.02                  # a held sentence of mine starts within this of the caller's quiet time being up
NO_AUDIO = CFG.line.no_audio
PROVIDER_NAMES = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}
PREFIXES = tuple(dict.fromkeys(("", CFG.line.path.rstrip("/"))))   # (served at the root and under line.path)
HEARTBEAT_S = CFG.line.heartbeat_s
NUMBERS_S = 1.0                     # the call's numbers go to the pages at most this often, and only when they changed


_KEY = {}


def page_key():
    """The page key: the output of line.key_command (run once), else the key file, read on every request."""
    if CFG.line.key_command:
        if "v" not in _KEY:
            _KEY["v"] = config.secret("", CFG.line.key_command)
        return _KEY["v"]
    return TOKEN.read_text().strip()


def page_title(name, cfg, provider=None):
    """The name at the top of the call page: the working session's own name, else line.title, else the active CLI's name."""
    active = (provider or cfg.session.provider or "").strip()
    for x in (name, cfg.line.title, PROVIDER_NAMES.get(active), cfg.line.label):
        if x and str(x).strip():
            return " ".join(str(x).split())[:120]
    return ""


def rtc_page_url(query):
    """The leg's call page under rtc.path, with the query given; "" when there is none to send a page under line.path to
    (no rtc.path, or the same path)."""
    rtc, line = CFG.rtc.path.rstrip("/"), CFG.line.path.rstrip("/")
    if not rtc or rtc == line:
        return ""
    return rtc + "/" + ("?" + query if query else "")


def page_html():
    """The call page with line.path and rtc.path put in (the leg serves the same page the same way)."""
    return ((HERE / "web" / "page.html").read_text(encoding="utf-8")
            .replace("__LINE_PATH__", CFG.line.path).replace("__RTC_PATH__", CFG.rtc.path))


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


class Page:
    def __init__(self, ws):
        self.ws, self.q, self.closed = ws, asyncio.Queue(maxsize=512), False

    def post(self, m):
        if not self.closed:
            try:
                self.q.put_nowait(m)
            except asyncio.QueueFull:
                pass

    async def pump(self):
        try:
            while True:
                m = await self.q.get()
                if isinstance(m, (bytes, bytearray)):
                    await self.ws.send_bytes(bytes(m))
                else:
                    await self.ws.send_text(json.dumps(m))
        except Exception:  # noqa: BLE001
            self.closed = True


class ProtocolAudio:
    """No sound: explicit protocol receipts, for protocol-only tests."""

    def __init__(self, post, emit):
        self.post, self.emit, self.pending = post, emit, set()

    async def feed(self, data):
        return None

    def say(self, effect):
        self.pending.add(effect.pid)
        self.post({"type": "protocol_speech", "pid": effect.pid, "text": effect.text})

    def on_page(self, message):
        pid = message.get("pid")
        if pid in self.pending and message.get("type") == "playing":
            self.emit(C.PiecePlaying(pid))
        elif pid in self.pending and message.get("type") == "played":
            self.pending.remove(pid)
            self.emit(C.PiecePlayed(pid))

    def close(self, turn):
        return None

    def cut(self):
        self.pending.clear()

    def duck(self, on):
        return None

    async def end(self):
        self.pending.clear()


class Lease:
    """The call lease (in memory): one call at a time; a generation fences callbacks of an older page or audio task;
    a page that stops answering loses the call at the next heartbeat."""

    def __init__(self):
        self.generation, self.call, self.page = 0, None, None

    def attach(self, call, page):
        self.generation += 1
        self.call, self.page = call, page
        return self.generation

    def current(self, call, page, generation):
        return bool(call and call == self.call and page is self.page and generation == self.generation and not page.closed)

    def detach(self):
        self.call, self.page = None, None


PROVIDERS = ("claude", "codex", "agy")
EX_CONFIG = config.EX_CONFIG        # the exit status of a start refused for a missing setting (the unit does not restart on it)
NO_TALKER = ("The line cannot start without its talker: set session.provider (claude, codex or agy) and copy.model (the model "
             "the copy of the working session answers the caller on). See voice-line.example.toml.")
NO_SESSION = ("The line cannot start without its working session: set session.id (the id of the {cli} working session), "
              "or session.pick to find it. See voice-line.example.toml.")


class Refused(SystemExit):
    """A start refused for a missing setting: one message, exit EX_CONFIG, never a fallback."""


def talker_settings(cfg):
    """-> (provider, model) from the configuration, or SystemExit with one message naming the settings. There is no line
    without a talker and nothing to fall back to."""
    provider = cfg.session.provider.strip()
    model = cfg.copy.model.strip()
    if provider not in PROVIDERS or not model:
        raise Refused(NO_TALKER)
    return provider, model


def load_saved_talker(state_dir, *, cfg=None, which=shutil.which):
    """Restore the last dropdown talker selection from `<state_dir>/talker.json`, unless overridden by env vars."""
    env_given = getattr(cfg, "env_given", ()) if cfg is not None else ()
    if ("session", "provider") in env_given or ("copy", "model") in env_given:
        return None
    p = pathlib.Path(state_dir) / "talker.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    prov = str(data.get("provider") or "").strip().lower()
    mdl = str(data.get("model") or "").strip()
    if prov not in PROVIDERS or not mdl:
        return None
    if which and not which(prov):
        return None
    return prov, mdl


def save_saved_talker(state_dir, provider, model):
    """Atomically persist the selected dropdown talker `(provider, model)` to `<state_dir>/talker.json` (mode 0600)."""
    p = pathlib.Path(state_dir) / "talker.json"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"provider": provider, "model": model}, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
    except OSError:
        pass


def load_saved_worker(state_dir, *, cfg=None, allowed=None, which=shutil.which):
    """Restore the last dropdown default task worker `(cli, model, effort)` from `<state_dir>/worker_cli.json`,
    unless `orchestra.default_cli` was overridden via env vars."""
    env_given = getattr(cfg, "env_given", ()) if cfg is not None else ()
    if ("orchestra", "default_cli") in env_given:
        return None
    p = pathlib.Path(state_dir) / "worker_cli.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    cli = str(data.get("cli") or "").strip().lower()
    valid = tuple(allowed) if allowed else talker_catalog.WORKER_ORDER
    if not cli or cli not in valid:
        return None
    if which and not which(cli):
        return None
    model = str(data.get("model") or "").strip()
    effort = str(data.get("effort") or "").strip().lower()
    if ("orchestra", "default_model") in env_given:
        model = str(getattr(cfg.orchestra, "default_model", "") or "").strip()
    if ("orchestra", "default_effort") in env_given:
        effort = str(getattr(cfg.orchestra, "default_effort", "") or "").strip().lower()
    return cli, model, effort


def load_saved_worker_cli(state_dir, *, cfg=None, allowed=None, which=shutil.which):
    """Restore the last dropdown default task/worker CLI from `<state_dir>/worker_cli.json`, unless overridden by env."""
    got = load_saved_worker(state_dir, cfg=cfg, allowed=allowed, which=which)
    return got[0] if got is not None else None


def save_saved_worker_cli(state_dir, cli, model="", effort=""):
    """Atomically persist the selected dropdown default task worker `(cli, model, effort)` to `<state_dir>/worker_cli.json` (mode 0600)."""
    p = pathlib.Path(state_dir) / "worker_cli.json"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"cli": cli, "model": str(model or "").strip(), "effort": str(effort or "").strip().lower()},
                          f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
    except OSError:
        pass


class Server:
    def __init__(self):
        # TESTS ONLY (exists only with test.door_dir): a stand-in for the fork (tests/fake_fork.py), no model, no seat
        stand_in = CFG.test.talker_command.strip() if CFG.test.door_dir else ""
        provider, model = ("", "") if stand_in else talker_settings(CFG)
        try:                # the working sounds: decoded, and (with audio) checked against the voice detector
            tops = working_sound.load(check=not NO_AUDIO)
            if tops:
                log("working sounds: " + ", ".join(f"{s} {working_sound.length_s(s):.2f} s, voice confidence "
                                                   f"{t:.2f}" if t is not None else s for s, t in tops.items()))
        except working_sound.SoundError as e:
            raise Refused(str(e)) from None
        STATE.mkdir(parents=True, exist_ok=True)
        os.chmod(STATE, 0o700)
        self.catalog = talker_catalog.TalkerCatalog()
        worker_cli = str(getattr(CFG.orchestra, "default_cli", "") or "").strip().lower()
        worker_model = str(getattr(CFG.orchestra, "default_model", "") or "").strip()
        worker_effort = str(getattr(CFG.orchestra, "default_effort", "") or "").strip().lower()
        if ORCHESTRA and not stand_in and not CFG.test.door_dir:
            saved = load_saved_talker(STATE, cfg=CFG)
            if saved is not None:
                provider, model = saved
                log(f"talker restored: {provider}:{model}")
            saved_worker = load_saved_worker(STATE, cfg=CFG, allowed=CFG.orchestra.clis,
                                             which=self.catalog.worker_installed)
            if saved_worker is not None:
                worker_cli, worker_model, worker_effort = saved_worker
                log(f"default task worker restored: {worker_cli}" + (f":{worker_model}" if worker_model else "")
                    + (f" ({worker_effort})" if worker_effort else ""))
        if ORCHESTRA and not worker_cli:
            worker_cli = self.catalog.default_worker_cli(CFG.orchestra.clis)
        self.stand_in, self.provider = stand_in, provider
        self.session_id, why = (SESSION, "") if SESSION.strip() else pick.resolve(CFG.session)
        if why and CFG.session.pick:
            log(f"session.pick: {why}")
        elif CFG.session.pick and not SESSION.strip():
            log(f"session.pick: the working session is {self.session_id}")
        sid_now = self.session_id
        facts_fn = None
        self.orch = self.bridge = None
        if ORCHESTRA and not stand_in:  # (no working session: the talker runs the sessions itself)
            if not system.HERE.has_unix_sockets:
                raise Refused(f"orchestra mode is not built for {system.HERE.name}: its tools reach the line over a Unix "
                              "socket (set orchestra.on = false)")
            from .orchestra import talker as orchestra
            self.door = orchestra.NoDoor()
        elif CFG.session.provider.strip() == "agy":
            raise Refused("Antigravity talker (session.provider = \"agy\") runs in orchestra mode: set orchestra.on = true.")
        elif CFG.session.provider.strip() == "codex":    # (the door into a Codex CLI working session)
            from .providers import codex
            if not sid_now.strip():
                raise Refused(NO_SESSION.format(cli="Codex"))
            self.door, facts_fn = codex.CodexDoor(sid_now), codex.facts
        elif CFG.test.door_dir:        # (tests only: a folder; posts go to a session-shaped file, no session)
            self.door = doors.FileDoor(CFG.test.door_dir)
        elif not sid_now.strip():
            raise Refused(f"{why}. " + NO_SESSION.format(cli="Claude Code") if why and CFG.session.pick else
                          NO_SESSION.format(cli="Claude Code"))
        else:
            self.door = doors.ClaudeCodeDoor(sid_now, attest=CFG.handoff.attest)
        if stand_in:
            talker = claude.TalkerConfig(command=lambda call: shlex.split(stand_in), calls_dir=STATE / "calls",
                                           wake=lambda: self.loop.call_soon_threadsafe(self.line.pump))
        elif ORCHESTRA:
            self.orch, self.bridge, talker = orchestra.setup(
                CFG, STATE, provider, model, wake=self.wake, on_update=lambda text: self.line.add_update(text), log=log,
                inbox_post=self.orchestra_post,
                in_call=lambda: getattr(self, "line", None) is not None and self.line.call_rec is not None,
                on_tool=(lambda name, inp, session=None: self.line.add_tool(name, inp, session=session)) if CFG.orchestra.session_tools else None,
                on_event=lambda kind: getattr(self, "line", None) is not None and self.line.add_event(kind),
                default_cli=worker_cli, default_model=worker_model, default_effort=worker_effort)
        elif provider == "codex":
            prompt = pathlib.Path(CFG.copy.prompt_file or HERE / "prompts" / "phone.md")
            text = caller.with_name((prompt.read_text() if prompt.exists() else "") + codex.CODEX_NOTE, CFG.line.caller_name)
            parent, cwd = sid_now, CFG.session.working_dir or None

            def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag):
                return codex.CodexForkTalker(parent, model, text, on_sentence, on_end, log=lg, on_tool=on_tool,
                                               on_usage=on_usage, on_tag=on_tag, cwd=cwd)
            talker = claude.TalkerConfig(command=None, calls_dir=STATE / "calls", make=make, presence=codex.presence_point,
                                           wake=lambda: self.loop.call_soon_threadsafe(self.line.pump))
        else:
            # (design rule) a fork of the working session per call answers the caller; the caller's words do not go into the working
            # session; the talker's flag posts a content-free marker through the door
            prompt = pathlib.Path(CFG.copy.prompt_file or HERE / "prompts" / "phone.md")
            talker = claude.TalkerConfig(
                command=lambda call: claude.fork_command(self.session_id, model, prompt_file=prompt if prompt.exists() else None,
                                                         caller_name=CFG.line.caller_name),
                calls_dir=STATE / "calls", wake=lambda: self.loop.call_soon_threadsafe(self.line.pump))
        self.handoff_session, handoff = self.make_handoff(stand_in, provider, sid_now)
        self.line = runtime.Line(runtime.Transcript(STATE / "thread.jsonl"), self.door, records.Follower(self.door.record, facts_fn), log=log,
                                talker=talker, handoff=handoff, handoff_markers=not (ORCHESTRA and not stand_in),
                                approvals=approvals.from_settings(CFG.approvals, log=log))
        self.line.on_view = self.changed
        self.line.on_talker_change = self.broadcast_talker
        if self.orch is not None:
            self.worker_cli, self.worker_model, self.worker_effort = self.orch.get_default_worker()
        else:
            self.worker_cli, self.worker_model, self.worker_effort = "", "", ""
        self.pages, self.lease, self.audio, self.view_due = set(), Lease(), None, False
        self.ready = {"audio": False, "protocol": False}
        self.numbers_sent, self.numbers_at = 0, 0.0
        self.title = page_title(None, CFG, provider=provider if (ORCHESTRA and not stand_in) else None)
        self.readiness_sent, self.ready_call, self.tools_sent = None, None, 0
        self.sound_on, self.sound = False, None

    def make_handoff(self, stand_in, provider, sid=None):
        """-> (the session the hand-off carries to, handoff.Handoffs or None: the door itself). docs/handoff.md. With the
        test door: the door itself unless a driver is named. In orchestra mode: only for session.id, when it is set (the
        talker's messages to that session while it is open in a terminal); never the line's own markers."""
        sid = (pick.resolve(CFG.session)[0] if sid is None else sid).strip()
        if CFG.test.door_dir and not CFG.handoff.driver:
            return None, None
        orch = ORCHESTRA and not stand_in
        if orch:
            if not sid:
                return None, None
            if provider == "codex":
                from .providers import codex
                door = codex.CodexDoor(sid)
            else:
                door = doors.ClaudeCodeDoor(sid, attest=CFG.handoff.attest)
        else:
            door = self.door
        try:
            h = handoffs.build(CFG, door, sid, door.record, harness=provider or "claude", log=log, follow=not orch)
        except ValueError as e:
            raise Refused(f"the hand-off cannot start: {e}") from None
        log(f"hand-off: {h.mode}" + (f" (now: {h.chosen()})" if h.mode == "auto" else "") +
            (f"; watch {h.watch_s:g} s" if h.watch_s > 0 else "; no watch") + ("; for session.id only (orchestra)" if orch else ""))
        return sid, h

    def orchestra_post(self, sid, text, priority=None):
        """(orchestra mode, the bridge's thread) A message for a Claude Code session open in a terminal: through the hand-off
        when it is session.id's, else its inbox (orchestrator.Orchestrator's default). priority: Claude Code's own ("now"
        steers: docs/cli-commands.md)."""
        if sid == self.handoff_session and self.handoff_session:
            return self.line.send_to_session(text, priority)
        orch = getattr(self, "orch", None)
        door = orch.inbox_door(sid) if orch is not None else doors.ClaudeCodeDoor(sid, attest=CFG.handoff.attest)
        return door.post(text, priority)

    def refresh_session(self):
        """At the start of a call: session.pick looked up again (pick.py). A program that wraps the session may have started
        a new one under a new id since the line started; the line follows it: its door, the record it follows, the copy
        it forks and the hand-off (in orchestra mode, the hand-off only). A fixed session.id is never looked up again.
        -> True when the session changed."""
        if SESSION.strip() or not CFG.session.pick or CFG.test.door_dir:
            return False
        sid, why = pick.resolve(CFG.session)
        if not sid:
            log(f"session.pick: {why}; the line keeps {self.session_id}")
            return False
        if sid == self.session_id:
            return False
        log(f"session.pick: the working session is now {sid} (it was {self.session_id})")
        self.session_id = sid
        door = follower = None
        if not (ORCHESTRA and not self.stand_in) and self.provider == "claude":
            self.door = door = doors.ClaudeCodeDoor(sid, attest=CFG.handoff.attest)
            follower = records.Follower(door.record)
        self.handoff_session, handoff = self.make_handoff(self.stand_in, self.provider, sid)
        self.line.retarget(door, follower, handoff)
        return True

    def wake(self):
        """(any thread) Something arrived for the line: it pumps on its loop (before the loop runs: nothing to do)."""
        loop = getattr(self, "loop", None)
        if loop is not None:
            loop.call_soon_threadsafe(self.line.pump)

    def changed(self):
        """After every input the line took: the view, the page's readiness and tool lines, the working sound."""
        self.view_soon()
        try:                            # (what the page shows beside the call never breaks the call)
            self.page_state()
            self.sound_check()
        except Exception as e:  # noqa: BLE001
            log(f"page state: {type(e).__name__}: {e}")

    def readiness(self):
        """Level: the line's readiness as the page shows it (page_state.readiness), from what is true now."""
        ln, core = self.line, self.line.core
        call = core.call
        r = page_state.readiness(
            models="ready" if (self.ready["audio"] or self.ready["protocol"]) else "loading",
            there=core.there, there_why=ln.there_why, call=call,
            media_wait=ln.media_wait is not None and ln.media_wait == call,
            copy=ln.copy_state, pickup=ln.pickup, latched=bool(call) and self.ready_call == call,
            labels=page_state.ORCHESTRA_LABELS if ORCHESTRA else None)
        if call and r["ready"]:
            self.ready_call = call      # (a call that was ready once stays ready: the loading never comes back mid-call)
        return {"type": "ready", **r}

    def tools_message(self):
        """The working session's latest tool calls (page_state.tool_line), each with how long ago the line saw it."""
        now = time.monotonic()
        rows = []
        for t in self.line.tools:
            row = {"id": t["id"], "kind": t["kind"], "text": t["text"], "age_s": round(now - t["seen"], 1)}
            if t.get("cli"):
                row["cli"] = t["cli"]
            if t.get("session"):
                row["session"] = t["session"]
            rows.append(row)
        return {"type": "tools", "rows": rows}

    def page_state(self):
        """Level: the readiness and the tool lines go to every page when they changed; the view, when what the work is
        doing (thinking, its tool call, its thinking text) changed."""
        if self.working() != getattr(self, "working_sent", None):
            self.view_soon()
        r = self.readiness()
        if r != self.readiness_sent:
            self.readiness_sent = r
            for p in list(self.pages):
                p.post(r)
        if self.line.tools_n != self.tools_sent:
            self.tools_sent = self.line.tools_n
            m = self.tools_message()
            for p in list(self.pages):
                p.post(m)

    def sound_check(self):
        """The working sounds (working_sound.Conductor): a play or a stop, told to the call's page (the WebRTC leg on a
        WebRTC call) when it is due. Run at every input the line takes, at every voice window of the caller's (Audio.on_voice) and
        every poll."""
        a, page = self.audio, self.lease.page
        if not (self.sound and page is not None and hasattr(a, "audible") and self.line.call_rec is not None):
            return
        now = time.monotonic()
        core = self.line.core
        speaking = a.audible() or bool(core.pieces)
        caller_at = max(getattr(a, "raw_voice_at", -1e9), getattr(a, "near_voice_at", -1e9))
        reading = (a.reader_busy or not a.readings.empty()) and not a.det.open     # (the caller's voice ended, the caller's words being read)
        quiet = working_sound.allowed(floor_open=bool(core.call) and core.floor == C.OPEN and not core.pieces,
                                      speaking=speaking, caller_open=a.det.open, caller_quiet_s=now - caller_at)
        act = self.sound.step(now, quiet=quiet, hearing=reading, tool_starts=self.line.tool_starts,
                              tools_running=self.line.tools_running(now), thinking=self.line.thinking(now),
                              events=self.line.sound_events)
        if act:
            do, name = act
            log(f"{name} sound {do}")
            page.post({"type": "working_sound", "do": do, "slot": name, "pid": working_sound.pid(name)})
        self.sound_on = self.sound.sounding(now)

    def numbers(self, now):
        """Level, from the door loop: the call's numbers (telemetry) to every page when they changed, at most every NUMBERS_S."""
        tm = self.line.telemetry
        if tm.version == self.numbers_sent or now - self.numbers_at < NUMBERS_S:
            return False
        self.numbers_sent, self.numbers_at = tm.version, now
        snap = tm.snapshot()
        for p in list(self.pages):
            p.post(snap)
        return True

    def view_soon(self):
        if not self.view_due:
            self.view_due = True
            asyncio.get_running_loop().call_later(0.12, self._view)

    def working(self, now=None):
        """(thinking, activity) for the page: whether work goes on in a call (the talker's turn, a tool call, work it
        started) and what it is now (line.activity), or None for the page's plain "Thinking"."""
        now = time.monotonic() if now is None else now
        ln = self.line
        call = ln.call_rec is not None and bool(ln.core.call)
        busy = call and (ln.thinking(now) or ln.tools_running(now))
        # (sessions running in the background: their latest step is shown quietly, with no thinking orb and no sound)
        return busy, (ln.activity(now) if busy or (call and ln.background()) else None)

    def view(self):
        """The view the page draws: the call's rows, with whether work goes on and what it is (working)."""
        v = self.line.core.screen(tail=40)
        v["thinking"], v["activity"] = self.working_sent = self.working()
        return v

    def _view(self):
        self.view_due = False
        v = self.view()
        for p in list(self.pages):
            p.post(v)

    def _active_provider(self):
        return (getattr(self.line, "active_provider", "") or self.provider or CFG.session.provider).strip()

    async def refresh_title(self):
        """The working session's own name as its CLI records it (door.session_name, read only), else the fallbacks."""
        try:
            name = await asyncio.get_running_loop().run_in_executor(None, self.door.session_name)
        except Exception as e:  # noqa: BLE001
            log(f"session name: {type(e).__name__}")
            name = None
        self.title = page_title(name, CFG, provider=self._active_provider())
        return self.title

    def talker_payload(self):
        """Current talker selection and live provider/model catalog for the call-page dropdown."""
        provider = self._active_provider()
        model = getattr(self.line, "active_model", "") or CFG.copy.model.strip()
        selectable = bool(getattr(self.line.talker, "make_for", None))
        return self.catalog.snapshot(provider, model, selectable=selectable)

    def broadcast_talker(self):
        payload = self.talker_payload()
        msg = {"type": "talker", **payload}
        new_title = None
        if ORCHESTRA and not self.stand_in:
            new_title = page_title(None, CFG, provider=payload["provider"])
            self.title = new_title
        for p in list(self.pages):
            p.post(msg)
            if new_title is not None:
                p.post({"type": "title", "title": new_title})

    def select_talker(self, provider, model=""):
        """Validate and switch the talker provider & model (takes effect for next call or live mid-call)."""
        provider = str(provider or "").strip().lower()
        model = str(model or "").strip()
        if provider not in PROVIDERS:
            return False, f"unknown talker provider: {provider!r}", self.talker_payload()
        if not self.catalog.installed(provider):
            label = PROVIDER_NAMES.get(provider, provider)
            return False, f"{label} ({provider}) is not installed on this machine", self.talker_payload()
        if not model:
            model = self.catalog.default_model(provider)
        if not model:
            return False, f"no model selected for {PROVIDER_NAMES.get(provider, provider)}", self.talker_payload()
        ok, err = self.line.set_talker(provider, model)
        if not ok:
            return False, err, self.talker_payload()
        self.provider = provider
        if ORCHESTRA and not self.stand_in and not CFG.test.door_dir:
            save_saved_talker(STATE, provider, model)
        log(f"talker selected: {provider}:{model}")
        self.broadcast_talker()
        return True, "", self.talker_payload()

    def _apply_talker_spec(self, spec):
        if not spec or not getattr(self.line.talker, "make_for", None):
            return
        if isinstance(spec, dict):
            p, m = str(spec.get("provider") or "").strip(), str(spec.get("model") or "").strip()
        else:
            p, _, m = str(spec).partition(":")
            p, m = p.strip(), m.strip()
        if p in PROVIDERS:
            ok, err, _ = self.select_talker(p, m)
            if not ok and err:
                log(f"call_start talker ignored: {err}")

    def worker_payload(self):
        """Current default task/worker CLI, model, and effort selection for the call-page dropdown."""
        if self.orch is None:
            return self.catalog.worker_snapshot("", (), selectable=False)
        cli, mdl, eff = self.orch.get_default_worker()
        return self.catalog.worker_snapshot(
            cli or getattr(self, "worker_cli", ""),
            self.orch.clis,
            active_model=mdl,
            active_effort=eff,
            selectable=True,
        )

    def broadcast_worker(self):
        payload = self.worker_payload()
        msg = {"type": "worker", **payload}
        for p in list(self.pages):
            p.post(msg)

    def select_worker_cli(self, cli, model="", effort=""):
        """Validate and switch the default CLI, model, and effort for new worker sessions (start_session)."""
        cli = str(cli or "").strip().lower()
        model = str(model or "").strip()
        effort = str(effort or "").strip().lower()
        if self.orch is None:
            return False, "default task CLI is only selectable in orchestra mode", self.worker_payload()
        if cli not in self.orch.clis:
            return False, f"unknown or disabled task CLI: {cli!r}", self.worker_payload()
        if not self.catalog.worker_installed(cli):
            label = talker_catalog.WORKER_LABELS.get(cli, cli)
            return False, f"{label} ({cli}) is not installed on this machine", self.worker_payload()
        try:
            cli, model, effort = self.orch.set_default_worker(cli, model, effort)
        except LookupError as x:
            return False, str(x), self.worker_payload()
        self.worker_cli, self.worker_model, self.worker_effort = cli, model, effort
        if ORCHESTRA and not self.stand_in and not CFG.test.door_dir:
            save_saved_worker_cli(STATE, cli, model, effort)
        log(f"default task worker selected: {cli}" + (f":{model}" if model else "") + (f" ({effort})" if effort else ""))
        self.broadcast_worker()
        return True, "", self.worker_payload()

    def _apply_worker_spec(self, spec):
        if not spec or self.orch is None:
            return
        if isinstance(spec, dict):
            cli = str(spec.get("cli") or "").strip().lower()
            mdl = str(spec.get("model") or "").strip()
            eff = str(spec.get("effort") or "").strip().lower()
        else:
            cli = str(spec or "").strip().lower()
            mdl, eff = "", ""
        if cli and cli in self.orch.clis:
            ok, err, _ = self.select_worker_cli(cli, mdl, eff)
            if not ok and err:
                log(f"call_start worker ignored: {err}")

    def hello(self):
        return {"type": "hello", "chat": {"title": self.title, "label": CFG.line.label, "ready": True, "error": None}, "rows": [],
                "view": self.view(), "ready": self.ready["audio"], "protocol_only": NO_AUDIO,
                "readiness": self.readiness(), "tools": self.tools_message(), "talker": self.talker_payload(),
                "worker": self.worker_payload()}

    def current_call(self, page):
        return self.lease.current(self.line.core.call, page, self.lease.generation)

    async def start_call(self, page, info):
        if self.line.core.call:
            return False
        call = f"c{time.time_ns():x}"
        generation = self.lease.attach(call, page)

        def emit(event):
            if self.lease.current(self.line.core.call, page, generation):   # (an old audio task never mutates the next call)
                self.line.feed(event)

        if NO_AUDIO:
            self.audio = ProtocolAudio(page.post, emit)
        else:
            from . import audio as audio_shell
            self.audio = audio_shell.Audio(page.post, emit, info, log=log)
            self.audio.on_voice = self.sound_check
            if info.get("out") != rtc_cue_out:
                # (a call on the page's own socket: the page plays the working sounds; each slot's sound, sent once)
                import struct
                for name in working_sound.names():
                    page.post(struct.pack("<IIII", audio_shell.CHUNK_MAGIC, working_sound.pid(name), 0, working_sound.RATE)
                              + working_sound.sample(name).tobytes())
            asyncio.get_running_loop().run_in_executor(None, audio_shell.rewarm, log)     # (cold recognisers after idle)
        self.line.mouth = self.audio
        self.sound_on = False
        plan = working_sound.plan()
        self.sound = working_sound.Conductor.of(plan, plan.lengths()) if plan.sounds else None
        log(f"call {call} started: {json.dumps(info)[:300]}")
        if info.get("talker"):
            self._apply_talker_spec(info.get("talker"))
        if info.get("worker"):
            self._apply_worker_spec(info.get("worker"))
        try:
            self.refresh_session()
        except Exception as e:  # noqa: BLE001      (a lookup that fails never stops the call: the line keeps its session)
            log(f"session.pick: {type(e).__name__}: {e}")
        self.line.feed(C.CallStart(call), media_pending=info.get("media") == "pending")
        asyncio.ensure_future(self.post_title())        # (beside the call's start, never in its way)
        return call

    async def post_title(self):
        title = await self.refresh_title()
        for p in list(self.pages):
            p.post({"type": "title", "title": title})

    async def end_call(self, why):
        if not self.line.core.call:
            return
        log(f"call {self.line.core.call} ended: {why}")
        self.line.feed(C.CallEnd(why))
        audio, self.audio, self.line.mouth = self.audio, None, None
        self.lease.detach()
        self.sound_on = False
        self.page_state()
        if audio is not None:
            await audio.end()

    async def held_loop(self):
        """A sentence of mine held only by the caller's quiet time starts when that time is up, not at the next poll of the session."""
        while True:
            await asyncio.sleep(HELD_TICK_S)
            try:
                due = self.line.core.held_until()
                if due is not None and self.line.clock() >= due:
                    self.line.feed(C.Tick())
            except Exception as x:  # noqa: BLE001 (the poll's own Tick still starts it)
                log(f"held tick: {type(x).__name__}")

    async def door_loop(self):
        loop = asyncio.get_running_loop()
        heartbeat = 0.0
        while True:
            await asyncio.sleep(DOOR_POLL_S)
            try:
                now = time.monotonic()
                if self.lease.page is not None and now - heartbeat >= HEARTBEAT_S:
                    heartbeat = now
                    if self.lease.page.closed:
                        await self.end_call("the call page stopped answering")
                p = await loop.run_in_executor(None, self.door.present)
                self.line.observe(p, await loop.run_in_executor(None, self.line.follower.poll))
                self.numbers(time.monotonic())
                self.page_state()
                self.sound_check()
            except Exception as e:  # noqa: BLE001
                log(f"door: {type(e).__name__}: {e}")

    async def boot(self):
        self.loop = asyncio.get_running_loop()
        if self.line.core.call:
            self.line.feed(C.CallEnd("the line restarted"))
        self.line.boot()                    # (on the loop: it feeds the core, which posts the view)
        self._bg_tasks = [asyncio.create_task(self.door_loop()), asyncio.create_task(self.held_loop())]
        if not CFG.test.door_dir:
            self._bg_tasks.append(asyncio.create_task(self._refresh_catalog_bg()))
        if NO_AUDIO:
            self.ready["protocol"] = True
            self.page_state()
            return
        from . import audio as audio_shell
        if await warm_or_stop(audio_shell.warm):
            self.ready["audio"] = True
            self.page_state()

    async def _refresh_catalog_bg(self, force=False):
        try:
            changed = await asyncio.get_running_loop().run_in_executor(None, self.catalog.refresh, force)
            if changed:
                self.broadcast_talker()
                self.broadcast_worker()
        except Exception as e:  # noqa: BLE001
            log(f"talker catalog refresh: {type(e).__name__}: {e}")


def _stop(status):
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(status)


async def warm_or_stop(warm, stop=_stop):
    """Load the speech models; a model that does not load stops the line at once with one message naming it (stderr and
    the log) and exit status 78: the line never sits there refusing calls without saying why."""
    try:
        await asyncio.get_running_loop().run_in_executor(None, warm, log)
        return True
    except Exception as e:  # noqa: BLE001
        why = str(e) if type(e).__name__ == "ModelNotLoaded" else f"the line cannot start: the speech models did not load ({type(e).__name__}: {e})"
        log(why)
        print(why, file=sys.stderr, flush=True)
        stop(EX_CONFIG)
        return False


def make_app():
    from contextlib import asynccontextmanager
    srv = Server()

    @asynccontextmanager
    async def lifespan(app):
        boot = asyncio.ensure_future(srv.boot())
        yield
        boot.cancel()
        for t in getattr(srv, "_bg_tasks", ()):
            t.cancel()
        await asyncio.gather(boot, *getattr(srv, "_bg_tasks", ()), return_exceptions=True)
        await srv.end_call("the line is stopping")

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.srv = srv

    def ok(q):
        try:
            token = page_key()
        except Exception:  # noqa: BLE001 (OSError, TimeoutExpired from key_command, etc.)
            return False
        return key.matches(q.get("k") or "", token)

    def need(request):
        if not ok(request.query_params):
            raise HTTPException(403, "missing or wrong key")

    _SEC_HEADERS = {
        "cache-control": "no-store",
        "referrer-policy": "no-referrer",
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
    }

    async def page(request: Request):
        need(request)
        if not request.url.path.endswith("/"):
            return RedirectResponse(request.url.path.rsplit("/", 1)[-1] + "/?" + request.url.query)
        return HTMLResponse(page_html(), headers=_SEC_HEADERS)

    async def page_moved(request: Request):
        """The page under line.path: one link for the call, the leg's page under rtc.path (the call over WebRTC, which goes
        on behind another app; a call on this page's socket stopped there on iOS). The query (the key) goes with it. The
        line's API and socket stay under line.path: the page under rtc.path talks to the line there."""
        need(request)
        return RedirectResponse(rtc_page_url(request.url.query), status_code=307,
                                headers={"cache-control": "no-store"})

    async def capture_script():
        return Response((HERE / "web" / "capture.js").read_text(encoding="utf-8"),
                        media_type="application/javascript", headers={"cache-control": "no-store"})

    async def state(request: Request):
        need(request)
        core = srv.line.core
        r = srv.readiness()
        return JSONResponse({"title": srv.title, "label": CFG.line.label, "audio_ready": srv.ready["audio"], "protocol_ready": srv.ready["protocol"],
                             "call": core.call, "floor": core.floor, "there": core.there, "lines": len(core.entries),
                             "ready": r["ready"], "steps": r["steps"], "working_sound": srv.sound_on,
                             "provider": srv.line.active_provider or srv.provider, "model": srv.line.active_model or CFG.copy.model,
                             "worker_cli": srv.worker_cli, "worker_model": srv.worker_model, "worker_effort": srv.worker_effort})

    async def talker_get(request: Request):
        need(request)
        if request.query_params.get("refresh") == "1":
            await asyncio.to_thread(srv.catalog.refresh, True)
        return JSONResponse(srv.talker_payload(), headers={"cache-control": "no-store"})

    async def talker_post(request: Request):
        need(request)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(400, "JSON body required") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        ok_sel, err, payload = srv.select_talker(body.get("provider"), body.get("model") or "")
        if not ok_sel:
            return JSONResponse({"error": err, **payload}, status_code=400, headers={"cache-control": "no-store"})
        return JSONResponse(payload, headers={"cache-control": "no-store"})

    async def worker_get(request: Request):
        need(request)
        if request.query_params.get("refresh") == "1":
            await asyncio.to_thread(srv.catalog.refresh, True)
        return JSONResponse(srv.worker_payload(), headers={"cache-control": "no-store"})

    async def worker_post(request: Request):
        need(request)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise HTTPException(400, "JSON body required") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        ok_sel, err, payload = srv.select_worker_cli(
            body.get("cli"), body.get("model") or "", body.get("effort") or "",
        )
        if not ok_sel:
            return JSONResponse({"error": err, **payload}, status_code=400, headers={"cache-control": "no-store"})
        return JSONResponse(payload, headers={"cache-control": "no-store"})

    async def calls_page(request: Request):
        """What the line heard, said and did, call by call, and what its own work is doing now (any time, not only on
        a call): /calls/?k=…"""
        need(request)
        if not request.url.path.endswith("/"):
            return RedirectResponse(request.url.path.rsplit("/", 1)[-1] + "/?" + request.url.query)
        return HTMLResponse((HERE / "web" / "calls.html").read_text(encoding="utf-8")
                            .replace("__LINE_PATH__", CFG.line.path), headers=_SEC_HEADERS)

    async def calls_api(request: Request):
        need(request)
        q = request.query_params
        d = STATE / "calls"
        core = getattr(getattr(srv, "line", None), "core", None)
        live = getattr(core, "call", None)
        if q.get("call"):
            got = await asyncio.to_thread(calls_view.rows, d, q.get("call"))
            if got is None:
                raise HTTPException(404, "no such call")
            return JSONResponse({"call": q.get("call"), "live": bool(live) and q.get("call") == live, "rows": got},
                                headers={"cache-control": "no-store"})
        listing = await asyncio.to_thread(calls_view.calls, d)
        now = await asyncio.to_thread(calls_view.work, getattr(srv, "orch", None))
        return JSONResponse({"live": live, "calls": listing, "work": now},
                            headers={"cache-control": "no-store"})

    async def test_heard(request: Request):
        """TESTS ONLY (exists only with test.door_dir): the caller's utterance with two differing readings, as the audio shell would
        hand it over, so the page check can see an unsure row without depending on a recogniser disagreeing."""
        need(request)
        j = await request.json()
        srv.line.feed(C.CallerTurnEnd(str(j["text"]), str(j["other"]), evidence={"lexical_uncertain": True}))
        return JSONResponse({"ok": True})

    async def ws(websocket: WebSocket):
        if not ok(websocket.query_params):
            await websocket.close(code=4403)
            return
        await websocket.accept()
        pg = Page(websocket)
        srv.pages.add(pg)
        pump = asyncio.ensure_future(pg.pump())
        mine = False
        await srv.refresh_title()
        pg.post(srv.hello())
        try:
            while True:
                m = await websocket.receive()
                if m["type"] == "websocket.disconnect":
                    break
                if m.get("bytes") is not None:
                    if mine and srv.audio is not None and srv.current_call(pg):
                        await srv.audio.feed(m["bytes"])
                    continue
                try:
                    j = json.loads(m.get("text") or "")
                except ValueError:
                    continue
                if not isinstance(j, dict):
                    continue
                t = j.get("type")
                if t == "call_start":
                    if not (srv.ready["audio"] or srv.ready["protocol"]):
                        pg.post({"type": "call", "state": "refused", "why": "the line is still loading its voice; try again in a moment"})
                        continue
                    info = {k: j.get(k) for k in ("ua", "ctx_rate", "track", "out", "capture", "mode", "media", "talker", "worker") if k in j}
                    call = await srv.start_call(pg, info)
                    if not call:
                        pg.post({"type": "call", "state": "refused", "why": "another call is already open; end it first"})
                        continue
                    mine = True
                    pg.post({"type": "call", "state": "on", "mode": "default", "call": call, "generation": srv.lease.generation})
                elif t == "call_resume":
                    if not (mine and srv.current_call(pg)):
                        pg.post({"type": "call", "state": "gone"})
                elif t == "call_end":
                    if mine and pg is srv.lease.page:
                        await srv.end_call("the caller ended it")
                        mine = False
                    pg.post({"type": "call", "state": "off"})
                elif t in ("playing", "played", "sched", "cut_at", "duck_at"):
                    if mine and srv.audio is not None and srv.current_call(pg):
                        srv.audio.on_page(j)
                elif t == "text" and str(j.get("text") or "").strip():
                    if mine and srv.current_call(pg):
                        srv.line.feed(C.Typed(str(j["text"])[:8000]))
                    else:
                        pg.post({"type": "notice", "text": "Start or reconnect the call to send a message."})
                elif t == "media" and j.get("state") == "connected":
                    if mine and srv.current_call(pg):
                        log(f"call {srv.line.core.call}: its sound connected")
                        srv.line.media_connected()
                elif t == "net":                # (the WebRTC leg's reading of this call leg: the call's numbers)
                    if mine and srv.current_call(pg):
                        srv.line.telemetry.net(j)
                elif t == "set_talker":
                    ok_sel, err, _ = srv.select_talker(j.get("provider"), j.get("model") or "")
                    if not ok_sel and err:
                        pg.post({"type": "notice", "text": err})
                elif t == "set_worker":
                    ok_sel, err, _ = srv.select_worker_cli(
                        j.get("cli"), j.get("model") or "", j.get("effort") or "",
                    )
                    if not ok_sel and err:
                        pg.post({"type": "notice", "text": err})
                elif t in ("refresh_talker", "refresh_worker"):
                    asyncio.ensure_future(srv._refresh_catalog_bg(force=True))
                elif t == "client":
                    log("page:", str(j.get("text"))[:300])
        except WebSocketDisconnect:
            pass
        except Exception as e:  # noqa: BLE001
            log(f"page socket: {type(e).__name__}: {e}")
        finally:
            pg.closed = True
            srv.pages.discard(pg)
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
            if mine and pg is srv.lease.page:
                await srv.end_call("the line to the phone dropped")

    for base in PREFIXES:
        shown = page_moved if base and rtc_page_url("") else page   # (under line.path: to the leg's page under rtc.path)
        app.add_api_route(base + "/", shown, methods=["GET"])
        if base:
            app.add_api_route(base, shown, methods=["GET"])
        app.add_api_route(base + "/capture.js", capture_script, methods=["GET"])
        app.add_api_route(base + "/api/state", state, methods=["GET"])
        app.add_api_route(base + "/api/talker", talker_get, methods=["GET"])
        app.add_api_route(base + "/api/talker", talker_post, methods=["POST"])
        app.add_api_route(base + "/api/worker", worker_get, methods=["GET"])
        app.add_api_route(base + "/api/worker", worker_post, methods=["POST"])
        app.add_api_route(base + "/calls/", calls_page, methods=["GET"])
        app.add_api_route(base + "/calls", calls_page, methods=["GET"])
        app.add_api_route(base + "/api/calls", calls_api, methods=["GET"])
        if CFG.test.door_dir:
            app.add_api_route(base + "/api/test/heard", test_heard, methods=["POST"])
        app.add_api_websocket_route(base + "/ws", ws)
    return app


async def main():
    import uvicorn
    try:
        os.nice(-5)
    except OSError:
        pass
    try:
        app = make_app()
    except Refused as e:
        print(e.code, file=sys.stderr, flush=True)
        raise SystemExit(EX_CONFIG) from None
    log(f"voice line pid {os.getpid()} on loopback:{PORT}; state {STATE}; talker {CFG.session.provider}")
    if getattr(CFG, "lacking", None):
        log(f"not in the configuration file (defaults used): {', '.join(CFG.lacking)}; `voice-line doctor --fix` adds them")
    await uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=PORT, log_level="warning",
        ws_max_size=8 * 1024 * 1024, ws_ping_interval=10.0, ws_ping_timeout=10.0,
    )).serve()

