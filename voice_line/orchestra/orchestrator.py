"""The orchestrator: the talker's tools over the coding-CLI sessions on this machine (docs/orchestrator.md).

    orch.call(tool, args) -> text      a tool call from the talker (through the bridge); always answers in words
    orch.index_text()     -> text      the session index for the talker's seed (index.py), from the last refresh
    on_update(line)                    each run's events, as lines for the talker (the line delivers them between turns)
    on_busy()                          a run started or ended (the line's working sound)

A session is named by a handle (`c3`: the CLI's letter and a number, fixed for the line's life) or by `cli:id`.
One writer per session: one run at a time here (the runs map), the session's file lock (runs.Run), and a running session
not run here (a terminal) is never resumed (stores.writers)."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import threading
import time
import uuid

from .. import door as doors
from . import clis as C
from . import digest as DG
from . import keys
from . import ocserver
from . import index as ix
from . import runs as R
from . import stores as S

TOOLS = {
    "list_sessions": {
        "description": "List coding-CLI sessions on this machine, newest first, beyond or within the index. Filter by CLI, words "
                       "in the title or first prompt, or folder. older=true reaches sessions older than the index shows.",
        "properties": {"cli": {"type": "string", "enum": list(C.CLIS)}, "query": {"type": "string"},
                       "folder": {"type": "string"}, "limit": {"type": "integer"}, "older": {"type": "boolean"}}},
    "read_session": {
        "description": "Read a session's full transcript, a page at a time: its state, model, effort, permission mode, "
                       "folder and running turn, then its exchanges (the user's prompts, its replies, tool calls counted; "
                       "full=true lists each tool call and its result, cut; notice-only turns are counted, not shown) "
                       "and background work; an active session is read in full by default (its last 12 exchanges with "
                       "their tool calls), an idle one briefly. The last `turns` exchanges, or by time: since= / before= ('3h', '40m', "
                       "'1d' or an ISO time); at=<a turn's time> gives that one turn whole.",
        "properties": {"session": {"type": "string", "description": "handle (c3) or cli:id"},
                       "turns": {"type": "integer"}, "since": {"type": "string"}, "before": {"type": "string"},
                       "full": {"type": "boolean"}, "at": {"type": "string"}},
        "required": ["session"]},
    "start_session": {
        "description": "Start a new session headless in a folder with a first prompt. Its replies come back as updates.",
        "properties": {"cli": {"type": "string", "enum": list(C.CLIS)}, "folder": {"type": "string"},
                       "prompt": {"type": "string"}, "model": {"type": "string"}, "effort": {"type": "string"},
                       "permission": {"type": "string"}, "title": {"type": "string"}},
        "required": ["cli", "folder", "prompt"]},
    "send_message": {
        "description": "Send a message to a session. when=now: an idle session is resumed with it at once; a running one "
                       "is steered (Claude Code takes it at its next step; the others are interrupted and resumed with it). "
                       "when=after_turn: it waits until the running turn ends. Its replies come back as updates.",
        "properties": {"session": {"type": "string"}, "text": {"type": "string"},
                       "when": {"type": "string", "enum": ["now", "after_turn"]}},
        "required": ["session", "text"]},
    "stop_session": {
        "description": "Interrupt the session's running turn (and drop what was queued for it).",
        "properties": {"session": {"type": "string"}}, "required": ["session"]},
    "set_model": {
        "description": "Change a session's model: at once on a running Claude Code turn, else from its next turn.",
        "properties": {"session": {"type": "string"}, "model": {"type": "string"}}, "required": ["session", "model"]},
    "set_effort": {
        "description": "Change a session's reasoning effort, from its next turn.",
        "properties": {"session": {"type": "string"}, "effort": {"type": "string"}}, "required": ["session", "effort"]},
    "set_permission": {
        "description": "Change a session's permission mode: at once on a running Claude Code turn, else from its next turn.",
        "properties": {"session": {"type": "string"}, "permission": {"type": "string"}},
        "required": ["session", "permission"]},
    "fork_session": {
        "description": "Start a new session from an existing one (the CLI's own fork) with a prompt; the original is untouched.",
        "properties": {"session": {"type": "string"}, "prompt": {"type": "string"}}, "required": ["session", "prompt"]},
    "list_models": {
        "description": "The models a CLI accepts.",
        "properties": {"cli": {"type": "string", "enum": list(C.CLIS)}}, "required": ["cli"]},
}

ACTIVE_TURNS = 12           # read_session's default for an active session (running, or written to lately)
CLAUDE_MODELS = "Claude Code takes an alias (fable, opus, sonnet, haiku) or a full model name."
START_WAIT_S = 20.0         # start and fork wait this long for the new session's id, so the answer carries its handle


def _said(settings):
    return ", ".join(f"{k} {v}" for k, v in vars(settings).items() if v)


def _home_short(path):
    home = str(pathlib.Path.home())
    p = str(path or "")
    return "~" + p[len(home):] if p == home or p.startswith(home + "/") else p


class Orchestrator:
    def __init__(self, state_dir, *, clis=C.CLIS, on_update=None, on_busy=None, stores=None, adapters=None,
                 read_turns=6, index_tokens=2500, recent_days=7.0, quiet_s=180.0, clock=time.time, inbox_post=None,
                 typer=None, oc_find=None):
        self.state = pathlib.Path(state_dir)
        self.locks = self.state / "locks"
        self.clis = tuple(c for c in clis if c in C.CLIS)
        self.adapters = adapters or {c: C.adapter(c) for c in self.clis}
        self.stores = stores or {c: S.STORES[c]() for c in self.clis}
        self.on_update = on_update or (lambda text: None)
        self.on_busy = on_busy or (lambda: None)
        self.read_turns, self.index_tokens, self.recent_days = read_turns, index_tokens, recent_days
        self.quiet_s, self.clock = quiet_s, clock
        self.inbox_post = inbox_post or (lambda sid, text: doors.ClaudeCodeDoor(sid).post(text))
        self.on_tool = lambda name, inp: None     # (set by the line: a driven session's tool call, for the call page)
        self.driven = set()                         # (cli, id) the talker sent to or started on this call
        self.oc_find = oc_find or ocserver.find     # (an OpenCode TUI's process, a session -> its server, or None)
        self.typer = typer or keys.find      # (the CLI's process -> a way to type into its terminal, or None)
        self.mu = threading.RLock()
        self.handles, self.keys, self.counts = {}, {}, {}
        self.runs = {}              # (cli, id) -> Run: the one run of each session here
        self.pending = set()        # runs of new sessions whose id has not come yet
        self.queue = {}             # (cli, id) -> [text]: to send when its turn ends (after_turn)
        self.urgent = {}            # (cli, id) -> [text]: to send the moment its interrupted turn has stopped (now)
        self.settings = {}          # (cli, id) -> Settings: for its next turn
        self.folders = {}           # (cli, id) -> the folder a session started here runs in
        self.terminal_wait = {}     # (cli, id) -> [text]: when its turn (by its transcript) has ended
        # every list above is kept on disk too (pending.json, 0600 in the state folder): a restart loses nothing; what
        # was waiting goes in once the session's turn has ended, as when it was waiting for a terminal
        self.pending_file = self.state / "pending.json"
        self._index, self._index_at = None, 0.0
        self._stop = threading.Event()
        self._load_pending()

    # ------------------------------------------------------------------------------------------------ handles
    def handle(self, cli, sid):
        with self.mu:
            key = (cli, sid)
            if key not in self.keys:
                letter = self.adapters[cli].letter if cli in self.adapters else cli[0]
                self.counts[letter] = self.counts.get(letter, 0) + 1
                h = f"{letter}{self.counts[letter]}"
                self.keys[key], self.handles[h] = h, key
            return self.keys[key]

    def resolve(self, ref):
        """handle | cli:id | id (or a unique start of one) -> (cli, id), or raise LookupError with what to do."""
        ref = (ref or "").strip()
        with self.mu:
            if ref in self.handles:
                return self.handles[ref]
        if ":" in ref:
            cli, sid = ref.split(":", 1)
            if cli in self.clis:
                return cli, sid
        hits = []
        for cli in self.clis:
            try:
                rows = self.stores[cli].list(400) if self.stores[cli].available() else []
            except Exception:  # noqa: BLE001
                rows = []
            hits += [(cli, s.id) for s in rows if ref and s.id.startswith(ref)]
        if len(hits) == 1:
            return hits[0]
        raise LookupError(f"no single session named «{ref}»; use a handle from the index or list_sessions")

    def title_of(self, ref):
        """A session's handle or cli:id -> what to call it on the call page: its title (or first prompt), else its CLI
        and folder name. Cached per session; never raises."""
        cache = self.__dict__.setdefault("_titles", {})
        try:
            cli, sid = self.resolve(ref)
        except LookupError:
            return None
        if (cli, sid) in cache:
            return cache[(cli, sid)]
        try:
            s = self.stores[cli].find(sid)
        except Exception:  # noqa: BLE001
            s = None
        label = self.adapters[cli].label if cli in self.adapters else cli
        title = (s.title or s.first) if s else ""
        if not title:
            where = os.path.basename((s.folder if s else "") or "") or "?"
            title = f"{label} in {where}"
        cache[(cli, sid)] = " ".join(title.split())
        return cache[(cli, sid)]

    # ------------------------------------------------------------------------------------------------ tools
    def call(self, tool, args):
        fn = getattr(self, "t_" + tool, None)
        if tool not in TOOLS or fn is None:
            return f"no tool {tool}"
        try:
            return fn(**{k: v for k, v in (args or {}).items() if v is not None})
        except LookupError as x:
            return str(x).strip("'\"")
        except TypeError as x:
            return f"wrong arguments: {x}"
        except Exception as x:  # noqa: BLE001
            return f"failed: {type(x).__name__}: {x}"

    def _ready(self, cli):
        if cli not in self.clis:
            raise LookupError(f"unknown CLI {cli}; one of {', '.join(self.clis)}")
        if not self.adapters[cli].installed():
            raise LookupError(f"{self.adapters[cli].label} is not installed on this machine")
        return self.adapters[cli]

    def t_list_sessions(self, cli=None, query=None, folder=None, limit=15, older=False):
        rows = ix.rows(self, limit_read=2000 if older else 400)
        if cli:
            rows = [r for r in rows if r["cli"] == cli]
        if folder:
            f = os.path.expanduser(folder)
            rows = [r for r in rows if r["folder"].startswith(f) or folder in _home_short(r["folder"])]
        if query:
            words = query.lower().split()
            rows = [r for r in rows if all(w in (r["name"] + " " + r["folder"]).lower() for w in words)]
        if not older:
            horizon = self.clock() - self.recent_days * 86400
            rows = [r for r in rows if r["last"] >= horizon or r["state"] != "idle"] or rows
        rows = rows[:max(1, min(int(limit), 60))]
        if not rows:
            return "no sessions match"
        return "\n".join(ix.line(self, r) for r in rows)

    def state_of(self, cli, sid, writers=None, meta=None):
        """-> (state word, Writer or None): running (here) | running-terminal | open-terminal | running? | idle."""
        with self.mu:
            if (cli, sid) in self.runs:
                return "running", None
        if writers is None:
            writers = self._writers(cli)
        w = writers.get(sid)
        s = meta
        if s is None and cli in ("claude", "codex"):
            try:
                s = self.stores[cli].find(sid)
            except Exception:  # noqa: BLE001
                s = None
        if w is not None:
            # Busy means a turn is running, as the session's own transcript shows it (the caller's message or a tool loop with no
            # turn end yet), never that its process is alive or the CLI's own status word: a terminal session whose
            # turn ended stays "busy" there while background shells or subagents run, and it takes a message at once.
            return ("running-terminal" if self.turn_open(cli, sid, s) else "open-terminal"), w
        if s is not None and s.ended is False and self.clock() - s.last < S.FRESH_S:
            # its turn has not ended and its file was written a moment ago, by no process seen here (another
            # machine's view of a shared folder, an app outside this system): a writer, not seen
            return "running?", S.Writer(None, "unknown", "busy", "its record is being written")
        return "idle", None

    def turn_open(self, cli, sid, meta=None):
        """A turn is running in the session, by its own transcript (Claude Code, Codex: its last turn has no end;
        OpenCode: its last reply is not completed). Antigravity keeps no readable transcript: never judged busy."""
        if cli in ("claude", "codex"):
            s = meta if meta is not None else self.stores[cli].find(sid)
            return bool(s is not None and s.ended is False)
        if cli == "opencode":
            try:
                v = self.stores[cli].read(sid, 1)
            except Exception:  # noqa: BLE001
                v = None
            return bool(v is not None and v.get("ended") is False)
        return False

    def _own_pids(self):
        with self.mu:
            return {r.pid for r in self.runs.values() if r.pid} | {r.pid for r in self.pending if r.pid}

    def _writers(self, cli):
        try:
            return self.stores[cli].writers(own=self._own_pids())
        except Exception:  # noqa: BLE001
            return {}

    def t_read_session(self, session, turns=None, since=None, before=None, full=None, at=None):
        cli, sid = self.resolve(session)
        n = max(1, min(int(turns or self.read_turns), 40))
        active = cli != "agy" and self._active(cli, sid)
        if full is None:                    # (an active session is read deep by default: enough to discuss it)
            full = active
        if active and not turns:
            n = max(n, ACTIVE_TURNS)
        if cli == "agy":                    # (no transcript to read: the list row and the turns run from here)
            view = self.stores[cli].read(sid, n)
            if view is None:
                raise LookupError(f"{cli}:{sid} is not in {self.adapters[cli].label}'s store")
            out = self._read_head(cli, sid, view["title"], view["folder"], view["model"], view["effort"],
                                  view["permission"], view["last"])
            out += [view["note"]] if view.get("note") else []
            for k, t in enumerate(view["turns"], 1):
                out.append(f"turn {k}: user: {t['user'] or '(none)'}")
                out.append(f"  it: {t['said'] or '(no text)'}" + (f" [{t['tools']} tool calls]" if t["tools"] else ""))
            return "\n".join(out)
        s = self.stores[cli].find(sid)
        if s is None:
            raise LookupError(f"{cli}:{sid} is not in {self.adapters[cli].label}'s store")
        head = self._read_head(cli, sid, s.name(), s.folder, s.model, s.effort, s.permission, s.last)
        return "\n".join(head + DG.read(self, cli, sid, n, since, before, bool(full), at))

    def _active(self, cli, sid):
        if (cli, sid) in self.runs or self.turn_open(cli, sid):
            return True
        try:
            s = self.stores[cli].find(sid)
        except Exception:  # noqa: BLE001
            return False
        return bool(s and self.clock() - s.last < DG.ACTIVE_S)

    def _read_head(self, cli, sid, title, folder, model, effort, permission, last):
        state, w = self.state_of(cli, sid)
        h = self.handle(cli, sid)
        nxt = self.settings.get((cli, sid))
        out = [f"{h} {self.adapters[cli].label} · {state}" + (f" ({w.kind}, {w.status or 'status unknown'})" if w else ""),
               f"title: {title}", f"folder: {_home_short(folder)}",
               f"model: {model or 'unknown'} · effort: {effort or 'default'} · permission: "
               f"{permission or 'default'}" + (f" · set for its next turn: {_said(nxt)}" if nxt else ""),
               f"last activity: {ix.age(self.clock() - last)} ago" if last else "last activity: unknown"]
        with self.mu:
            q = list(self.urgent.get((cli, sid), [])) + list(self.queue.get((cli, sid), []))
        if q:
            out.append(f"queued for its turn's end: {len(q)} message(s)")
        return out

    def t_start_session(self, cli, folder, prompt, model=None, effort=None, permission=None, title=None):
        a = self._ready(cli)
        path = pathlib.Path(os.path.expanduser(folder))
        if not path.is_dir():
            raise LookupError(f"no folder {folder}")
        s = C.Settings(model, effort, permission)
        why = a.check(s)
        if why:
            raise LookupError(why)
        new_id = str(uuid.uuid4()) if cli == "claude" else None
        argv = a.start_argv(path, prompt, s, title, new_id)
        run = self._launch(cli, new_id, argv, str(path), prompt, s, fresh=True)
        return self._started(cli, run, "started")

    def t_fork_session(self, session, prompt):
        cli, sid = self.resolve(session)
        a = self._ready(cli)
        s = self._resume_settings(cli, sid)
        folder = self._folder(cli, sid)
        argv = a.fork_argv(sid, prompt, s, folder)
        if argv is None:
            raise LookupError(f"{a.label} has no headless fork")
        run = self._launch(cli, None, argv, folder, prompt, s, fresh=True)
        return self._started(cli, run, f"forked from {self.handle(cli, sid)}")

    def _started(self, cli, run, what):
        run.got_id.wait(START_WAIT_S)
        if run.session_id:
            return f"{what}: {self.handle(cli, run.session_id)}. Its replies come as updates."
        if run.done.is_set():
            return f"it did not start: {run.end[1] if run.end else 'no session'}"
        return f"{what}; its handle comes with its first update."

    def _folder(self, cli, sid):
        """The session's folder: where it was started here, else its store's record, else home. (A resumed turn runs
        there: OpenCode in a folder not its own hung for the whole quiet bound in the live smoke.)"""
        if (cli, sid) in self.folders:
            return self.folders[(cli, sid)]
        s = None
        try:
            s = self.stores[cli].find(sid)
        except Exception:  # noqa: BLE001
            pass
        folder = (s.folder if s else "") or str(pathlib.Path.home())
        return folder if os.path.isdir(folder) else str(pathlib.Path.home())

    def t_send_message(self, session, text, when="now"):
        cli, sid = self.resolve(session)
        a = self._ready(cli)
        key, h = (cli, sid), self.handle(cli, sid)
        self.driven.add(key)
        with self.mu:
            run = self.runs.get(key)
            if run is not None:
                if when == "after_turn":
                    self.queue.setdefault(key, []).append(text)
                    self._save_pending()
                    return f"queued for {h}: it goes in when its turn ends."
                if run.steer(text):
                    run.steered.append(text)
                    return f"steered into {h}'s running turn: it takes it at its next step."
                self.urgent.setdefault(key, []).append(text)
                self._save_pending()
                run.interrupt()
                return f"interrupted {h}'s turn; your message goes in as soon as it stops."
        state, w = self.state_of(cli, sid)
        if w is not None:
            return self._to_terminal(cli, sid, h, text, when, w)
        s = self._resume_settings(cli, sid)
        folder = self._folder(cli, sid)
        self._launch(cli, sid, a.resume_argv(sid, text, s, folder), folder, text, s)
        return f"sent to {h}; it is working on it."

    def _resume_settings(self, cli, sid):
        """What a resumed turn runs with: what was set here, else what the session last ran with as its own record shows
        (Claude Code and Codex: a headless resume otherwise takes the CLI's defaults, and a session that ran with
        edits allowed would have every edit refused)."""
        s = self.settings.get((cli, sid)) or C.Settings()
        if cli not in ("claude", "codex"):
            return s
        try:
            meta = self.stores[cli].find(sid)
        except Exception:  # noqa: BLE001
            meta = None
        if meta is None:
            return s
        a = self.adapters[cli]
        own = C.Settings(meta.model or None,
                         meta.effort if meta.effort in a.efforts else None,
                         meta.permission if meta.permission in a.permissions else None)
        return own.merged(s)

    def _to_terminal(self, cli, sid, h, text, when, w):
        """A session held by another process (the caller's terminal or an app): never resumed (one writer). The message goes in
        as the caller would type it, into that terminal, where the terminal allows it (keys.find: a tmux pane); otherwise
        through the CLI's own hand-over to its running process (Claude Code's inbox, codex queue); else it is refused.
        after_turn while a turn runs (by its transcript): it waits for that turn's end."""
        if when == "after_turn" and self.turn_open(cli, sid):
            with self.mu:
                self.terminal_wait.setdefault((cli, sid), []).append(text)
            self._save_pending()
            self._watch_terminal()
            return f"{h} is in a turn in its terminal: your message goes in when that turn ends."
        return self._deliver_terminal(cli, sid, h, text, w)

    def _deliver_terminal(self, cli, sid, h, text, w):
        if cli == "opencode":               # (its own local server: the TUI shows the turn as it runs)
            srv = self.oc_find(w.pid if w is not None else None, sid)
            if srv is not None:
                ok, why = srv.prompt(sid, text)
                if ok:
                    return f"sent into {h} through its OpenCode server: its terminal runs it now."
        target = self.typer(w.pid) if w is not None and w.pid else None
        if target is not None:
            ok, why = target.type(text)
            if ok:
                return f"typed into {h}'s terminal ({target.how}), as if the caller typed it."
            fallback = f" (typing failed: {why})"
        else:
            fallback = ""
        if cli == "claude" and w is not None and w.how == "registry":
            ok, why = self.inbox_post(sid, text)
            return (f"handed to {h} through its inbox{fallback}: it takes it now if idle, else at its next step." if ok
                    else f"{h} is open in a terminal and its inbox refused: {why}")
        if cli == "codex":
            r = subprocess.run([self.adapters["codex"].binary, "queue", "--thread", sid, "--message", text],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                return f"queued into {h}{fallback}: it takes it at its next turn."
            return f"{h} is open in a terminal and Codex refused the queue: {(r.stderr.strip().splitlines() or ['?'])[-1][:160]}"
        return (f"{h} is open in a terminal ({w.how if w else 'unknown'}){fallback}; its CLI takes no message from "
                "outside and its terminal cannot be typed into from here, so I do not write into it.")

    def _watch_terminal(self):
        if getattr(self, "_tw", None) and self._tw.is_alive():
            return

        def loop():
            while not self._stop.wait(2.0):
                with self.mu:
                    waiting = dict(self.terminal_wait)
                if not waiting:
                    return
                for key, texts in waiting.items():
                    try:
                        self._flush_waiting(key, texts)
                    except Exception as x:  # noqa: BLE001
                        self.on_update(f"{self.handle(*key)}: a waiting message could not go in yet: {type(x).__name__}")
        self._tw = threading.Thread(target=loop, daemon=True)
        self._tw.start()

    def _flush_waiting(self, key, texts):
        """What waits for a session goes in once its turn has ended: into the process holding it (typed, or its own
        channel), else, nobody holding it, as a headless resume of its own."""
        cli, sid = key
        with self.mu:
            if key in self.runs:
                return                      # (a run of it here: its end sends what waits, _done)
        if self.turn_open(cli, sid):
            return
        h = self.handle(*key)
        w = self._writers(cli).get(sid)
        with self.mu:
            self.terminal_wait.pop(key, None)
        self._save_pending()
        if w is not None:
            for t in texts:
                self.on_update(f"{h}: its turn ended; your waiting message: " + self._deliver_terminal(cli, sid, h, t, w))
            return
        text = "\n\n".join(texts)
        s = self._resume_settings(cli, sid)
        folder = self._folder(cli, sid)
        try:
            self._launch(cli, sid, self.adapters[cli].resume_argv(sid, text, s, folder), folder, text, s)
            self.on_update(f"{h}: sent your {len(texts)} waiting message(s).")
        except LookupError as x:
            with self.mu:
                self.terminal_wait.setdefault(key, [])[:0] = texts
            self._save_pending()
            self.on_update(f"{h}: the waiting message(s) could not go in yet: {x}")

    def _save_pending(self):
        with self.mu:
            data = {name: {f"{k[0]}:{k[1]}": list(v) for k, v in d.items() if v and k[1]}
                    for name, d in (("queue", self.queue), ("urgent", self.urgent), ("waiting", self.terminal_wait))}
        try:
            if not any(data.values()):
                self.pending_file.unlink(missing_ok=True)
                return
            self.pending_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.pending_file.with_suffix(".tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.pending_file)
        except OSError:
            pass

    def _load_pending(self):
        """At start: what was waiting when the line stopped (its own runs' queues too: those runs are gone) waits again,
        for its session's turn to end."""
        try:
            data = json.loads(self.pending_file.read_text())
        except (OSError, ValueError):
            return
        n = 0
        for name in ("urgent", "queue", "waiting"):
            for ref, texts in (data.get(name) or {}).items():
                cli, _, sid = ref.partition(":")
                if cli in self.clis and sid and isinstance(texts, list):
                    self.terminal_wait.setdefault((cli, sid), []).extend(str(t) for t in texts)
                    n += len(texts)
        if n:
            self._save_pending()
            self._watch_terminal()

    def t_stop_session(self, session):
        cli, sid = self.resolve(session)
        key, h = (cli, sid), self.handle(cli, sid)
        with self.mu:
            run = self.runs.get(key)
            dropped = len(self.queue.pop(key, [])) + len(self.urgent.pop(key, [])) + len(self.terminal_wait.pop(key, []))
            self._save_pending()
        if run is not None:
            run.interrupt()
            return f"stopping {h}" + (f"; dropped {dropped} queued message(s)." if dropped else ".")
        state, w = self.state_of(cli, sid)
        if w is None:
            return f"{h} is not running."
        if cli == "opencode":
            srv = self.oc_find(w.pid, sid)
            if srv is not None:
                ok, why = srv.abort(sid)
                return f"stopped {h}'s turn through its OpenCode server." if ok else f"{h}: {why}"
        if cli == "claude" and w.kind == "background":
            short = self._claude_bg_id(sid)
            if short:
                r = subprocess.run([self.adapters["claude"].binary, "stop", short], stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=60)
                return f"stopped {h} (a background session)." if r.returncode == 0 else f"Claude Code refused to stop {h}."
        return f"{h} is running in a terminal; I cannot stop it from here."

    def _claude_bg_id(self, sid):
        try:
            r = subprocess.run([self.adapters["claude"].binary, "agents", "--json"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=30)
            return next((a.get("id") for a in json.loads(r.stdout) if a.get("sessionId") == sid), None)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    def _set(self, session, field, value, live_kind=None):
        cli, sid = self.resolve(session)
        a = self._ready(cli)
        why = a.check(C.Settings(**{field: value}))
        if why:
            raise LookupError(why)
        key, h = (cli, sid), self.handle(cli, sid)
        with self.mu:
            self.settings[key] = (self.settings.get(key) or C.Settings()).merged(C.Settings(**{field: value}))
            run = self.runs.get(key)
        if run is not None and live_kind and run.control(live_kind, value):
            return f"{h}: {field} is {value} now, on its running turn and after."
        return f"{h}: {field} {value} from its next turn."

    def t_set_model(self, session, model):
        return self._set(session, "model", model, "model")

    def t_set_effort(self, session, effort):
        return self._set(session, "effort", effort)

    def t_set_permission(self, session, permission):
        return self._set(session, "permission", permission, "permission")

    def t_list_models(self, cli):
        a = self._ready(cli)
        argv = a.models_argv()
        if argv is None:
            return CLAUDE_MODELS
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                           cwd=str(pathlib.Path.home()))
        names = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
        return ", ".join(names[:60]) if names else f"{a.label} listed no models"

    # ------------------------------------------------------------------------------------------------ runs
    def _launch(self, cli, sid, argv, cwd, prompt, settings, fresh=False):
        a = self.adapters[cli]
        key = (cli, sid) if sid else None
        run = R.Run(a, argv, cwd, prompt, self._event, locks=self.locks, session=sid, quiet_s=self.quiet_s)
        run.got_id, run.steered, run.settings, run.fresh = threading.Event(), [], settings, fresh
        if sid:
            run.got_id.set()
        with self.mu:
            if key is not None and key in self.runs:
                raise LookupError(f"{self.handle(cli, sid)} is already running here")
            try:
                run.start()
            except R.Busy:
                raise LookupError(f"{self.handle(cli, sid)} is held by another process on this machine") from None
            except OSError as x:
                raise LookupError(f"{a.label} did not start: {type(x).__name__}") from None
            if key is not None:
                self.runs[key] = run
            else:
                self.pending.add(run)
        self.on_busy()
        return run

    def _event(self, run, ev):
        cli = run.adapter.name
        kind = ev[0]
        if kind == "session":
            with self.mu:
                if run in self.pending:
                    self.pending.discard(run)
                    self.runs[(cli, ev[1])] = run
                if run.fresh:
                    self.folders[(cli, ev[1])] = run.cwd
                    self.driven.add((cli, ev[1]))
                if run.fresh and run.settings != C.Settings():   # (a new session's settings carry to its next turns)
                    self.settings.setdefault((cli, ev[1]), run.settings)
            self.handle(cli, ev[1])
            run.got_id.set()
            return
        if kind == "tool":                  # (the session it drives: under the orb on the call page)
            self.on_tool(ev[1], ev[2] if len(ev) > 2 else {})
            return
        h = self.handle(cli, run.session_id) if run.session_id else f"a new {run.adapter.label} session"
        if kind == "text":
            text = " ".join(ev[1].split())
            more = "" if len(text) <= S.TEXT_CUT else f" … ({len(text)} characters; read_session {h} for the rest)"
            self.on_update(f"{h} wrote: {text[:S.TEXT_CUT]}{more}")
        elif kind == "done":
            self._done(run, h, ev[1], ev[2])

    def _done(self, run, h, status, detail):
        cli, sid = run.adapter.name, run.session_id
        key = (cli, sid)
        with self.mu:
            self.pending.discard(run)
            if self.runs.get(key) is run:
                del self.runs[key]
            if run.steered and not run.texts:      # (a steer that met the turn's end unread goes in next, first)
                self.urgent.setdefault(key, [])[:0] = run.steered
            # what was sent "now" goes alone, at once; what waits for a turn's end then waits for that one's end
            nxt = (self.urgent.pop(key, None) or self.queue.pop(key, [])) if sid else []
        self._save_pending()
        tools = f", {run.tools} tool calls" if run.tools else ""
        word = {"finished": "finished its turn", "stopped": "stopped", "failed": "failed"}.get(status, status)
        self.on_update(f"{h} {word}{tools}" + (f": {detail}" if detail else "") + ".")
        if cli == "agy" and sid:
            log = self.stores["agy"].own_log.setdefault(sid, [])
            log.append({"user": run.prompt, "said": list(run.texts), "tools": run.tools})
        run.got_id.set()
        self.on_busy()
        if nxt and status != "failed":
            text = "\n\n".join(nxt)
            try:
                s = self._resume_settings(cli, sid).merged(self.settings.get(key) or C.Settings())
                folder = self._folder(cli, sid)
                self._launch(cli, sid, self.adapters[cli].resume_argv(sid, text, s, folder), folder, text, s)
                self.on_update(f"{h}: sent your {len(nxt)} waiting message(s).")
            except LookupError as x:
                self.on_update(f"{h}: the waiting message(s) could not go in: {x}")
        elif nxt:
            with self.mu:
                self.queue.setdefault(key, [])[:0] = nxt
            self._save_pending()
            self.on_update(f"{h}: {len(nxt)} waiting message(s) kept (it failed); send again to retry.")

    def busy(self):
        with self.mu:
            return bool(self.runs or self.pending)

    # ------------------------------------------------------------------------------------------------ the index
    def index_text(self, max_age_s=90.0):
        if self._index is None or time.monotonic() - self._index_at > max_age_s:
            self.refresh()
        return self._index

    def refresh(self):
        text = ix.build(self)
        self._index, self._index_at = text, time.monotonic()
        return text

    def start_refresh(self, every_s=60.0):
        def loop():
            while True:
                try:
                    self.refresh()
                except Exception:  # noqa: BLE001
                    pass
                if self._stop.wait(every_s):
                    return
        threading.Thread(target=loop, daemon=True).start()

    def close(self):
        self._stop.set()
        with self.mu:
            runs = list(self.runs.values()) + list(self.pending)
        for r in runs:
            r.stop()
