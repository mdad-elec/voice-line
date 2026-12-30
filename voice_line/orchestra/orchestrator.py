"""The orchestrator: the talker's tools over the coding-CLI sessions on this machine (docs/orchestrator.md).

    orch.call(tool, args) -> text      a tool call from the talker (through the bridge); always answers in words
    orch.index_text()     -> text      the session index for the talker's seed (index.py), from the last refresh
    on_update(line)                    each run's events, as lines for the talker (the line delivers them between turns)
    on_busy()                          a run started or ended (the line's working sound)

A session is named by a handle (`c3`: the CLI's letter and a number, fixed for the line's life) or by `cli:id`.
One writer per session: one run at a time here (the runs map), the session's file lock (runs.Run), and a running session
not run here (a terminal) is never resumed (stores.writers): a message for it goes in through whatever runs it.

A message goes in at once, through the CLI's own way (docs/cli-commands.md): queue (the default) is the CLI's own queue,
steer is the CLI's own steer or interrupt. Nothing is held here except where a CLI has no way in from outside while a turn
I run is going (Codex when its queue refuses, OpenCode with no server found, Antigravity): then it is the next turn."""
from __future__ import annotations

import concurrent.futures
import inspect
import json
import os
import pathlib
import re
import shlex
import subprocess
import threading
import time
import uuid

from .. import caller as _caller
from .. import door as doors
from . import clis as C
from . import digest as DG
from . import freshness as F
from . import relay
from . import waiting as W
from . import search as SR
from .. import page_state as PS
from . import transcript as X
from . import guide as G
from . import keys
from . import memory as MEM
from . import ocserver
from . import index as ix
from . import runs as R
from . import stores as S
from .tools_schema import TOOLS
from .transcript import since_arg as X_since

_UNSET = object()
ACTIVE_TURNS = 12           # read_session's default for an active session (running, or written to lately)
CLAUDE_MODELS = "Claude Code takes an alias (fable, opus, sonnet, haiku) or a full model name."
START_WAIT_S = 20.0         # start and fork wait this long for the new session's id, so the answer carries its handle
HELD_POLL_S = 0.5           # how often a session that was sent a message through its inbox is read for a held notice
DESK_WAIT_S = 20.0          # a session's window must hold the session within this long, else it runs without one
DESK_POLL_S = 3.0           # sessions in windows (and goals I keep for sessions held elsewhere) are looked at this often
KEY_SETTLE_S = 1.2          # after pressing keys, the screen is read this long after
GOAL_MAX_TURNS = 30         # a goal I keep for a session sends it on at most this many turns
GOAL_DONE = "GOAL DONE"     # what the session says when the goal I keep for it is verified done
WHEN = {"queue": "queue", "steer": "steer", "now": "steer", "after_turn": "queue"}     # (now, after_turn: older names)


class Running(LookupError):
    """The session has a run here already (it started between a look and a launch)."""


class Held(LookupError):
    """The session's lock is held by another process on this machine (another line's run)."""


def _said(settings):
    return ", ".join(f"{k} {v}" for k, v in vars(settings).items() if v)


def _home_short(path):
    home = str(pathlib.Path.home())
    p = str(path or "")
    return "~" + p[len(home):] if p == home or p.startswith(home + "/") else p


KEYS_NOT_PASTE = {"agy"}      # CLIs whose TUI takes typed keys but not a bracketed paste (keys.Tmux.type)


def _type_into(target, cli, text):
    if cli in KEYS_NOT_PASTE:
        try:
            return target.type(text, paste=False)
        except TypeError:           # (a target that only pastes)
            pass
    return target.type(text)


class Orchestrator:
    def __init__(self, state_dir, *, clis=C.CLIS, on_update=None, on_busy=None, stores=None, adapters=None,
                 read_turns=6, index_tokens=2500, recent_days=7.0, quiet_s=180.0, clock=time.time, inbox_post=None,
                 typer=None, oc_find=None, held_of=None, attest=True, on_event=None, follow=None, desk=None,
                 caller_name="", default_cli="", default_model="", default_effort="", desk_idle_close_s=900.0):
        self.state = pathlib.Path(state_dir)
        self.caller_name = _caller.clean(caller_name)
        self.locks = self.state / "locks"
        self.clis = tuple(c for c in clis if c in C.CLIS)
        self.adapters = adapters or {c: C.adapter(c) for c in self.clis}
        self.stores = stores or {c: S.STORES[c]() for c in self.clis}
        self.default_cli = self._pick_initial_default_cli(default_cli)
        self.default_model = str(default_model or "").strip()
        self.default_effort = self._clean_default_effort(self.default_cli, default_effort)
        self._default_worker_told = (self.default_cli, self.default_model, self.default_effort)
        self.on_update = on_update or (lambda text: None)
        self._on_event = on_event or (lambda kind: None)    # an event with a sound (sound_sets.EVENTS) -> the line
        self.on_busy = on_busy or (lambda: None)
        self.read_turns, self.index_tokens, self.recent_days = read_turns, index_tokens, recent_days
        self.quiet_s, self.clock = quiet_s, clock
        self.verify_s = 2.5         # how long _deliver_terminal checks that an idle terminal session actually started its turn
        self.perm_settle_s = 0.35   # pause after each Shift+Tab / picker step when switching permission live
        self.perm_exit_wait_s = 5.0 # max wait for an unmanaged terminal CLI to exit on /exit before relaunching
        self.perm_relaunch_wait_s = 3.5  # max wait to clear startup modals after relaunching a managed window
        self.attest = attest        # (handoff.attest: the line's attestation on Claude Code inbox messages)
        self.inbox_doors = {}       # sid -> door.ClaudeCodeDoor: one per session, so it knows what it sent (held notices)
        self.inbox_post = inbox_post or (lambda sid, text, priority=None: self.inbox_door(sid).post(text, priority))
        self.held_of = held_of or (lambda sid: self.inbox_door(sid).held())
        self.held_watch = {}        # sid -> until when its record is read for a held notice about what went in
        self.on_tool = lambda name, inp: None     # (set by the line: a driven session's tool call, for the call page)
        self.follow = follow                        # follow.Follow: a log window per session I run (the old way; or None)
        self.desk = desk                            # desk.Desk: the sessions' real interactive screens, in windows (or None)
        self.desk_idle_close_s = max(0.0, float(desk_idle_close_s or 0.0))
        self._last_desk_reap = 0.0
        self.desked = {}                            # (cli, id) -> when its window was opened here
        self.desk_after = set()                     # (cli, id): open its window when the run here (or elsewhere) ends
        self.desk_failed = set()                    # (cli, id) whose window did not take it: not tried again by itself
        self.turn_seen = {}                         # (cli, id) -> (ended, marker): its screen's last turn state, watched
        self.driven = set()                         # (cli, id) the talker sent to or started on this call
        self.digester = None                        # (set by talker.setup: the digests, for check_topic and freshness)
        self.flagged = set()                        # (source, other, at): freshness notes already given on this call
        self.cards = None                           # cards.Cards: each session's live state card (set by talker.setup)
        # the call's working memory (orchestra.memory / orchestra.verify): reset at each call's start (call_start)
        self.memory_on, self.verify_on = True, True
        self.caller_memory = MEM.CallerMemory(self.state / "memory.json", clock=self.clock)
        self.wm_notes = []                          # [(at, text)]: what the talker chose to keep for this call (remember)
        self.wm_read = {}                           # (cli, id) -> when the talker last read it (read_session, read_cards)
        self.wm_told = {}                           # (cli, id) -> its last write already told as newer than that read
        self.caller_turn = 0                        # advances on every real caller turn (on_caller_turn): binds approval gates
        self.approval_gates = {}                    # token -> {target, kind, label, staged_turn, at, preview}
        self._gate_seq = 0
        self.oc_find = oc_find or ocserver.find     # (an OpenCode TUI's process, a session -> its server, or None)
        self.typer = typer or keys.find      # (the CLI's process -> a way to type into its terminal, or None)
        self.mu = threading.RLock()
        self._pending_lock = threading.Lock()
        self.handles, self.keys, self.counts = {}, {}, {}
        self.runs = {}              # (cli, id) -> Run: the one run of each session here
        self.pending = set()        # runs of new sessions whose id has not come yet
        self.queue = {}             # (cli, id) -> [text]: its next turn, where its CLI takes nothing from outside mid-turn
        self.urgent = {}            # (cli, id) -> [text]: to send the moment its interrupted turn has stopped (steer, no steer)
        self.goals = {}             # (cli, id) -> [goal, turns sent]: a goal I keep for a CLI that takes /goal only on its screen
        self.settings = {}          # (cli, id) -> Settings: for its next turn
        self.folders = {}           # (cli, id) -> the folder a session started here runs in
        self.terminal_wait = {}     # (cli, id) -> [text]: kept from before a restart (pending.json); goes in at once
        # every list above is kept on disk too (pending.json, 0600 in the state folder): a restart loses nothing; what
        # was waiting goes in once the session's turn has ended, as when it was waiting for a terminal
        self.pending_file = self.state / "pending.json"
        self.dismissed_stalls_file = self.state / "dismissed_stalls.json"
        self.dismissed_stalls = {}  # "cli:sid" -> session's last event timestamp when stall was dismissed
        self.talker_ids_file = self.state / "talker_ids.json"
        self.talker_ids = {}        # cli -> [sid, ...] of the line's own talker conversations to ignore
        self._wait_screen_cache = {}   # (cli, sid) -> (monotonic_at, screen_text) for maybe-permission verification
        self._wait_proc_cache = {}     # (cli, sid, pid, tool_id) -> (monotonic_at, is_running) for screenless verification
        self.adopt_runs = False                     # (orchestra.adopt_runs: runs write to spool files and outlive a restart)
        self.spool = self.state / "spool"
        self.runs_file = self.state / "runs.json"   # the spooled runs now (0600): what a restart picks back up (adopt)
        self._reg_mu = threading.Lock()
        self._index, self._index_at = None, 0.0
        self._stop = threading.Event()
        self._load_pending()
        self._load_dismissed_stalls()
        self._load_talker_ids()

    def _pick_initial_default_cli(self, wanted=""):
        wanted = str(wanted or "").strip().lower()
        if wanted and wanted in self.clis:
            return wanted
        pref = ("claude", "codex", "agy", "opencode", "gemini")
        order = [c for c in pref if c in self.clis] + [c for c in self.clis if c not in pref]
        for c in order:
            a = self.adapters.get(c)
            if a is not None and a.installed():
                return c
        return order[0] if order else ""

    def _clean_default_effort(self, cli, effort):
        eff = str(effort or "").strip().lower()
        if not eff or cli not in self.adapters:
            return ""
        return "" if self.adapters[cli].check(C.Settings(None, eff, None)) else eff

    def get_default_cli(self):
        with self.mu:
            return self.default_cli

    def get_default_worker(self):
        with self.mu:
            return self.default_cli, self.default_model, self.default_effort

    def set_default_cli(self, cli):
        cli = str(cli or "").strip().lower()
        if cli not in self.clis:
            raise LookupError(f"unknown or disabled CLI {cli!r}")
        with self.mu:
            changed_cli = cli != self.default_cli
            self.default_cli = cli
            if changed_cli:
                self.default_model = ""
                self.default_effort = self._clean_default_effort(cli, self.default_effort)
        return cli

    def set_default_worker(self, cli, model="", effort=""):
        cli = str(cli or "").strip().lower()
        if cli not in self.clis:
            raise LookupError(f"unknown or disabled CLI {cli!r}")
        model = str(model or "").strip()
        effort = str(effort or "").strip().lower()
        why = self.adapters[cli].check(C.Settings(model or None, effort or None, None))
        if why:
            raise LookupError(why)
        with self.mu:
            self.default_cli = cli
            self.default_model = model
            self.default_effort = effort
        return cli, model, effort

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
                # Expand a truncated prefix (e.g. claude:3b0aa5e2) to the full stored UUID so windows never get a short id
                if (cli, sid) not in self.folders and (cli, sid) not in self.runs:
                    store = self.stores.get(cli)
                    if store is not None and store.available():
                        try:
                            if store.find(sid) is None:
                                m = [s.id for s in store.list(400) if sid and s.id.startswith(sid)]
                                if len(m) == 1:
                                    sid = m[0]
                        except Exception:  # noqa: BLE001
                            pass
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

    def session_info(self, ref):
        """A session's handle or cli:id -> (cli, title) for call-page badges, or None if unknown; never raises."""
        try:
            cli, sid = self.resolve(ref)
        except LookupError:
            return None
        title = self.title_of(f"{cli}:{sid}")
        return cli, title or (self.adapters[cli].label if cli in self.adapters else cli)

    def session_meta(self, cli, sid):
        """(cli, sid) -> {'cli': cli, 'name': title} for call-page attribution, or None when cli is empty."""
        if not cli:
            return None
        title = self.title_of(f"{cli}:{sid}") if sid else None
        if not title:
            title = self.adapters[cli].label if cli in self.adapters else cli
        return {"cli": cli, "name": title}

    def _emit_tool(self, name, inp, cli=None, sid=None):
        """Forward a tool call to `self.on_tool`, passing session metadata when the callback accepts a 3rd arg."""
        cb = self.on_tool
        if cb is None:
            return
        meta = self.session_meta(cli, sid) if cli else None
        if meta is not None:
            try:
                params = list(inspect.signature(cb).parameters.values())
                has_var = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
                pos = [p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
                if has_var or len(pos) >= 3:
                    cb(name, inp, meta)
                    return
            except (TypeError, ValueError):
                pass
        cb(name, inp)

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

    def _freshness(self, source, text):
        """An answer coming back from a session: if other sessions did consequential work on its topic that it shows no
        sign of, an update saying so goes right after it (freshness.py)."""
        if self.digester is None or not source[1] or not text:
            return
        line = F.note(self, self.digester, source, text, self.clock(), self.flagged)
        if line:
            self.on_update(line)

    # ------------------------------------------------------------------------------- waiting on the caller (waiting.py)
    @staticmethod
    def _run_wait(rid, tool, inp, extra, at):
        ask = X.asked(tool, inp)
        if ask:
            return W.Wait("plan" if ask.startswith("plan") else "question", ask, at, rid, "run")
        desc = (extra or {}).get("description") or ""
        if isinstance(inp.get("command"), str):
            what = f"run «{X.clip(inp['command'], 200)}»" + (f" ({X.clip(desc, 120)})" if desc else "")
        else:
            target = next((inp[k] for k in ("file_path", "path", "url", "pattern") if isinstance(inp.get(k), str)), "")
            what = f"{tool} {X.clip(target, 160)}".strip() + (f" ({X.clip(desc, 120)})" if desc else "")
        return W.Wait("permission", what, at, rid, "run")

    def _screen_for_wait(self, cli, sid, writer=None):
        """Read the session's live terminal screen (cached briefly) to verify ambiguous `maybe-permission` waits."""
        key = (cli, sid)
        now_m = time.monotonic()
        cached = self._wait_screen_cache.get(key)
        if cached is not None and now_m - cached[0] < 5.0:
            return cached[1]
        pid = writer.pid if writer is not None else None
        if not pid and self.desk is not None and self.desk.has(cli, sid):
            pid = self.desk.pane_pid(cli, sid)
        screen = ""
        if pid:
            try:
                target = self.typer(pid)
                if target is not None and hasattr(target, "screen"):
                    screen = target.screen() or ""
            except Exception:  # noqa: BLE001
                screen = ""
        self._wait_screen_cache[key] = (now_m, screen)
        return screen

    def _writer_running_tool(self, cli, sid, writer, evs, tool_id=""):
        """When a session has no readable terminal screen (e.g. Codex Desktop app-server or an untypeable terminal),
        check whether the writer's live process tree is actually executing the open tool command (versus sitting
        pre-exec at an approval dialog)."""
        pid = writer.pid if writer is not None else None
        if not pid:
            return False
        key = (cli, sid, pid, tool_id or "")
        now_m = time.monotonic()
        cached = self._wait_proc_cache.get(key)
        if cached is not None and now_m - cached[0] < 3.0:
            return cached[1]
        running = False
        try:
            parents = S.system.HERE.parents()
            procs = dict(S._processes())
            active_cmds = _active_descendant_cmds(pid, parents, procs)
            if active_cmds:
                tool = _open_tool_for(evs, tool_id)
                raw = ((tool.get("cmd") or "") if tool else "") or ((tool.get("what") or "") if tool else "")
                tokens = _cmd_tokens(raw)
                if tokens:
                    running = any(_cmd_matches_proc(tokens, pcmd) for pcmd in active_cmds)
                elif getattr(writer, "kind", "") == "terminal":
                    # Single-session terminal CLI with an active non-helper child process is executing, not prompting
                    running = True
        except Exception:  # noqa: BLE001
            running = False
        self._wait_proc_cache[key] = (now_m, running)
        return running

    def waits_of(self, cli, sid, evs=None, meta=None, writer=_UNSET):
        """What the session waits on the caller for, now: the requests a run of mine holds, else what its transcript and
        its CLI's status show (waiting.py). Never raises."""
        try:
            with self.mu:
                run = self.runs.get((cli, sid))
                held = list(run.asks.items()) if run is not None else []
            if held:
                return [self._run_wait(rid, a[0], a[1], a[2], a[3]) for rid, a in held]
            if run is not None:
                return []
            if evs is None:
                d = self.digester
                evs = d.events((cli, sid)) if d is not None else []
            if not evs:
                return []
            if meta is None and cli in ("claude", "codex", "agy"):
                meta = self.stores[cli].find(sid)
            if writer is _UNSET:
                writer = self._writers(cli).get(sid)
            status = writer.status if writer is not None and writer.how == "registry" else ""
            if not status and writer is not None and writer.status == "idle":
                status = "idle"
            perm = (getattr(writer, "permission", "") if writer is not None else "") or (meta.permission if meta else "")
            approval = (getattr(writer, "approval", "") if writer is not None else "") or (getattr(meta, "approval", "") if meta else "")
            w = W.pending(evs, self.clock(), perm, status, approval=approval, alive=(writer is not None))
            if w is None and writer is not None:
                # Even if an unconfirmed heuristic timed out past MAYBE_STALE_S (15 min), a live terminal screen
                # explicitly showing a blocking permission prompt is still genuinely waiting on the caller.
                screen = self._screen_for_wait(cli, sid, writer)
                if screen.strip():
                    prompt_desc = W.blocking_prompt(screen)
                    if prompt_desc:
                        ts = X.turns(evs)
                        at = ts[-1]["last"] if ts else self.clock()
                        return [W.Wait("permission", prompt_desc, at, "screen")]
            if w is not None and w.kind == "maybe-permission":
                screen = self._screen_for_wait(cli, sid, writer)
                if screen.strip():
                    if W.blocking_prompt(screen):
                        clean = w.what.replace(" (a permission prompt, or still running)", "")
                        return [W.Wait("permission", clean, w.at, w.tool_id)]
                    if W.screen_running(screen) or W._at_chat_input(screen) or W.screen_auto_mode(screen):
                        return []
                else:
                    if perm == "auto" or approval == "auto_review":
                        return []
                    if self._writer_running_tool(cli, sid, writer, evs, w.tool_id):
                        return []
            return [w] if w else []
        except Exception:  # noqa: BLE001
            return []

    def t_answer_prompt(self, session, decision, text=None):
        """Answer what a session waits on, on the caller's word: allow | always | deny | answer (with text)."""
        if decision not in ("allow", "always", "deny", "answer"):
            raise LookupError("decision is allow, always, deny or answer")
        if text:
            relay.assert_outgoing(text, self.caller_name)
        cli, sid = self.resolve(session)
        h = self.handle(cli, sid)
        with self.mu:
            run = self.runs.get((cli, sid))
            held = sorted(run.asks.items(), key=lambda kv: kv[1][3]) if run is not None else []
        if held:
            rid, (tool, inp, extra, _at) = held[0]
            if tool == "AskUserQuestion":
                if decision == "deny":
                    ok = run.answer(rid, "deny", message=text or "I don't want to answer that.")
                else:
                    if not text:
                        raise LookupError("its question needs the caller's answer as text")
                    qs = [q for q in (inp.get("questions") or []) if isinstance(q, dict)]
                    parts = [x.strip() for x in text.split("|")] if len(qs) > 1 else [text.strip()]
                    answers = {q.get("question", ""): parts[min(i, len(parts) - 1)] for i, q in enumerate(qs)}
                    ok = run.answer(rid, "allow", dict(inp, answers=answers))
            elif decision in ("allow", "always"):
                ok = run.answer(rid, "allow", inp, permissions=(extra or {}).get("suggestions")
                                if decision == "always" else None)
            else:                       # deny, or an answer that tells it what to do instead
                ok = run.answer(rid, "deny", message=text or "No, don't do that.")
            if not ok:
                return f"{h}'s request could not be answered: its run has ended"
            self.event("sent")
            left = len(held) - 1
            return f"answered {h}: {decision}" + (f"; {left} more waiting" if left else "")
        ws = self.waits_of(cli, sid)
        target = self._typer_of(cli, sid)
        screen = (target.screen() or "") if target is not None and hasattr(target, "screen") else ""
        if not ws and not (screen and (W.options(screen) or W.blocking_prompt(screen))):
            return f"{h} is not waiting on anything I can see"
        w = ws[0] if ws else None
        if w is not None and (w.kind == "asked" or (w.kind == "question" and decision == "answer" and target is None)):
            if not text:
                raise LookupError("an answer needs the caller's words as text")
            return self.t_send_message(session, text)
        if target is None or not hasattr(target, "screen"):
            what = w.what if w is not None else "a prompt in its terminal"
            return (f"{h} is waiting in a terminal or app I cannot type into, so its prompt can only be answered there "
                    f"(it asks: {what})")
        # Handle Claude Code's project MCP checkbox modal ("space to select · esc to reject all")
        if "space to select" in screen.lower() and "esc to reject all" in screen.lower():
            if decision == "deny":
                ok, why = target.press("Escape")
                label = "rejected MCP servers (Escape)"
            else:
                # Move past all checkbox rows ("[✔]" / "[ ]") onto "Enable selected" and press Enter
                box_rows = [ln for ln in screen.splitlines() if re.search(r"\[[✔✓xX ]\]", ln)]
                cur_row = next((i for i, ln in enumerate(box_rows) if re.search(r"[❯›>]", ln)), 0)
                steps = max(0, len(box_rows) - cur_row)
                ok, why = target.press(*(["Down"] * steps + ["Enter"]))
                label = "Enable selected"
            if not ok:
                return f"could not answer {h}'s prompt: {why}"
            self.event("sent")
            return f"answered {h}'s prompt: {label}"
        opts = W.options(screen)
        n = W.choose(opts, decision, text or "")
        if n is None:
            shown = "; ".join(f"{k}. {v}" for k, v in opts) or "no numbered options"
            return f"no option of {h}'s prompt fits «{decision}{' ' + text if text else ''}»; it shows: {shown}"
        if cli == "agy" or (cli != "claude" and W.uses_arrow_nav(screen)):
            # Antigravity's TUI menu requires arrow navigation + Enter (a bare digit does not submit the prompt)
            cur = W.selected_option(screen)
            idx = next((i for i, (k, _) in enumerate(opts) if k == n), 0)
            nav = ["Down"] * (idx - cur) if idx >= cur else ["Up"] * (cur - idx)
            ok, why = target.press(*(nav + ["Enter"]))
        else:
            ok, why = target.press(n)
        if ok and decision == "deny" and text:
            ok, why = target.type(text)
        if not ok:
            return f"could not answer {h}'s prompt: {why}"
        self.event("sent")
        return f"answered {h}'s prompt: {dict(opts).get(n, n)}"

    def _typer_of(self, cli, sid):
        w = self._writers(cli).get(sid)
        pid = w.pid if w is not None else None
        if not pid and self.desk is not None and self.desk.has(cli, sid):
            pid = self.desk.pane_pid(cli, sid)
        try:
            return self.typer(pid) if pid else None
        except Exception:  # noqa: BLE001
            return None

    def t_check_topic(self, topic, session=None, at=None):
        """The other sessions' work on a topic, newest and least known first, before relaying one session's answer."""
        src = self.resolve(session) if session else None
        when = X_since(at, self.clock()) if at else None
        d = self.digester
        if d is None:
            d = self.digester = DG.Digester(self, 24)
        if d.warmed is None:
            d.refresh()
        return F.render(self, F.check(d, topic, src, when), src, when)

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
            rows = [r for r in rows if all(w in (r["name"] + " " + r.get("first", "") + " " + r["folder"]).lower() for w in words)]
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
        OpenCode: its last reply is not completed; Antigravity: its step log's last step is not a finished reply)."""
        if cli in ("claude", "codex"):
            s = meta if meta is not None else self.stores[cli].find(sid)
            return bool(s is not None and s.ended is False)
        if cli == "opencode":
            try:
                v = self.stores[cli].read(sid, 1)
            except Exception:  # noqa: BLE001
                v = None
            return bool(v is not None and v.get("ended") is False)
        if cli == "agy":                    # (its step log: the last step is not a finished reply)
            return self.stores[cli].turn_state(sid)[0] is False
        return False

    def _own_pids(self):
        with self.mu:
            return {r.pid for r in self.runs.values() if r.pid} | {r.pid for r in self.pending if r.pid}

    def _writers(self, cli):
        try:
            return self.stores[cli].writers(own=self._own_pids())
        except Exception:  # noqa: BLE001
            return {}

    def _writers_all(self, clis=None):
        """Fetch active writers across CLIs in parallel once per pass instead of repeatedly per session."""
        targets = [c for c in (clis if clis is not None else self.clis) if c in self.stores]
        if len(targets) <= 1:
            return {c: self._writers(c) for c in targets}
        out = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(targets))) as ex:
            futs = {ex.submit(self._writers, c): c for c in targets}
            for fut, cli in futs.items():
                try:
                    out[cli] = fut.result()
                except Exception:  # noqa: BLE001
                    out[cli] = {}
        return out

    # ------------------------------------------------------------------------------------------ session windows
    def _desk_ok(self, cli):
        return (self.desk is not None and self.desk.ready()
                and self.adapters[cli].screen_argv("x", C.Settings()) is not None)

    def _desk_settings(self, cli, sid):
        s = self._resume_settings(cli, sid)
        if cli == "agy":    # (its window runs on what its turns last ran on, as its own log shows)
            model, effort = s.model, s.effort
            st = self.stores.get("agy")
            if not model and st is not None and hasattr(st, "last_model"):
                try:
                    model, _ = st.last_model(sid)
                except Exception:  # noqa: BLE001
                    model = None
            if not effort and st is not None:
                try:
                    meta = st.find(sid)
                except Exception:  # noqa: BLE001
                    meta = None
                if meta is not None and getattr(meta, "effort", None) in self.adapters["agy"].efforts:
                    effort = meta.effort
            if model != s.model or effort != s.effort:
                s = C.Settings(model=model, effort=effort, permission=s.permission)
        return s

    def _desk_title(self, cli, sid):
        return f"{self.handle(cli, sid)} · {self.title_of(f'{cli}:{sid}') or self.adapters[cli].label}"

    def _desk_open(self, cli, sid):
        """Open the session's real screen in a window (desk.py) -> what happened, in words."""
        argv = self.adapters[cli].screen_argv(sid, self._desk_settings(cli, sid))
        said = self.desk.open(cli, sid, argv, self._folder(cli, sid), self._desk_title(cli, sid))
        with self.mu:
            self.desked.setdefault((cli, sid), time.time())
            self.desk_after.discard((cli, sid))
        self._watch_desk()
        return said

    def _desk_up(self, cli, sid, wait_s=DESK_WAIT_S):
        """Open the session's window and wait until its process holds the session -> that Writer, or None (the window
        did not come up holding it: closed again, so a headless turn is not a second writer)."""
        try:
            self._desk_open(cli, sid)
        except LookupError as x:
            self.on_update(f"{self.handle(cli, sid)}: its window did not open ({x}); it runs without one.")
            return None
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            w = self._writers(cli).get(sid)
            if w is not None:
                if cli == "agy":                # (its first screen can show a notice that eats the first keys)
                    time.sleep(1.5)
                return w
            # If the window is alive in tmux and showing a startup modal (MCP/trust prompt), clear safe startup prompts or keep open
            if self.desk.has(cli, sid):
                pid = self.desk.pane_pid(cli, sid)
                tgt = self.typer(pid) if pid else None
                if tgt is not None and hasattr(tgt, "screen"):
                    scr = tgt.screen() or ""
                    clear = W.startup_clear_keys(scr)
                    if clear and hasattr(tgt, "press"):
                        tgt.press(*clear[1])
                        time.sleep(0.5)
                        continue
                    if W.blocking_prompt(scr):
                        return S.Writer(pid, "terminal", "waiting", "tmux startup prompt")
            time.sleep(0.5)
        self.desk.close(cli, sid)
        with self.mu:
            self.desked.pop((cli, sid), None)
            self.desk_failed.add((cli, sid))
        why = (" (a Claude Code session made under another account opens as a new branch in a window, not as itself)"
               if cli == "claude" else "")
        self.on_update(f"{self.handle(cli, sid)}: its window did not take the session within {wait_s:.0f} s{why}; "
                       f"it runs without a window.")
        return None

    def t_search_sessions(self, query, since=None, limit=None, cli=None):
        """Find what any session said, was asked, ran or sent (search.py), newest first."""
        secs = max(3600.0, self.clock() - X_since(since or SR.SINCE, self.clock()))
        return SR.search(self, query, secs, max(1, min(int(limit or SR.MAX_HITS), SR.MAX_HITS)), cli=cli)

    # ------------------------------------------------------------------------- the call's working memory, the cards
    def call_start(self):
        """A call starts: its working memory and pending approval gates start empty; sweep any dead Terminal windows."""
        with self.mu:
            self.wm_notes, self.wm_read, self.wm_told = [], {}, {}
            self.approval_gates = {}
            self.caller_turn = 0
            self._default_worker_told = (self.default_cli, self.default_model, self.default_effort)
        if self.desk is not None and self.desk.ready():
            self._watch_desk()
            if hasattr(self.desk, "reap_dead_windows"):
                threading.Thread(target=self.desk.reap_dead_windows, daemon=True).start()

    def on_caller_turn(self):
        """Called before every real caller utterance (TalkerConfig.pre_turn): advances the turn counter used by
        second-approval gates, prunes expired gates, and combines fresh-check + pending-gate + default-worker notes."""
        now = self.clock()
        notes = []
        changed_worker = None
        with self.mu:
            self.caller_turn += 1
            for tok in [k for k, g in self.approval_gates.items() if now - g["at"] > 600.0]:
                del self.approval_gates[tok]
            pending = [(tok, dict(g)) for tok, g in self.approval_gates.items()]
            cur_worker = (self.default_cli, self.default_model, self.default_effort)
            if self.default_cli and cur_worker != self._default_worker_told:
                changed_worker = cur_worker
                self._default_worker_told = cur_worker
        fresh = self.fresh_check()
        if fresh:
            notes.append(fresh)
        if changed_worker is not None:
            w_cli, w_model, w_effort = changed_worker
            label = self.adapters[w_cli].label if w_cli in self.adapters else w_cli
            bits = [f'cli="{w_cli}"']
            bits.append(f'model="{w_model}"' if w_model else "model=CLI default")
            bits.append(f'effort="{w_effort}"' if w_effort else "effort=CLI default")
            notes.append(
                f"(call note: caller updated the default for new tasks/worker sessions to {label} ({', '.join(bits)}). "
                f"Omit cli/model/effort in start_session — or use these values — unless the caller explicitly asks for different ones.)"
            )
        if pending:
            items = "; ".join(f'{tok} ({g["label"]} on {g["where"]})' for tok, g in pending[:4])
            notes.append(
                f"(call note: pending second approval gate(s): {items}. Retry with confirm=\"<token>\" if the "
                f"caller's words below EXPLICITLY confirm or command sending/executing (e.g. 'send it', 'yes, send it', "
                f"'go ahead', 'do it', 'approve') — even if they barged in over, cut off, or missed part of your "
                f"read-back; do NOT repeat the read-back on an explicit go-ahead. Still NEVER treat vague remarks like "
                f"'good ideas', 'sounds nice', or an unrelated question as approval.)"
            )
        return "\n".join(notes)

    def _check_approval_gate(self, cli, target_id, where_label, text, confirm=""):
        """Structural turn-bound second approval gate for critical/irreversible actions (sending emails/DMs,
        external submissions, destructive deletes/force-push, live deploys/money).
        Returns None when allowed to proceed, or a HOLD refusal message requiring read-back + next-turn confirmation."""
        crit = relay.critical_action(text)
        if crit is None:
            return None
        kind, label = crit
        tok = str(confirm or "").strip()
        now = self.clock()
        target = (cli, str(target_id))
        with self.mu:
            for k in [k for k, g in self.approval_gates.items() if now - g["at"] > 600.0]:
                del self.approval_gates[k]
            if tok:
                gate = self.approval_gates.get(tok)
                if gate is not None and gate["target"] == target and gate["kind"] == kind:
                    if self.caller_turn <= gate["staged_turn"]:
                        return (
                            f"HOLD — cannot self-confirm second approval gate {tok} in the same turn. "
                            f"Read back to the caller aloud exactly what will be sent or done ({label}) and wait for "
                            f"their explicit confirmation on a NEW turn before retrying with confirm=\"{tok}\"."
                        )
                    del self.approval_gates[tok]
                    return None
            # If an earlier-turn gate for the same target + kind is still open, point back to it WITHOUT bumping
            # staged_turn so forgetting confirm= on the confirmation turn does not trap the caller in another loop.
            earlier_tok = next(
                (k for k, g in self.approval_gates.items()
                 if g["target"] == target and g["kind"] == kind and g["staged_turn"] < self.caller_turn),
                None,
            )
            if earlier_tok is not None:
                return (
                    f"HOLD — second approval gate {earlier_tok} for {label} is already open from an earlier turn. "
                    f"If the caller explicitly confirmed or commanded it (including cutting off your read-back with "
                    f"'send it' or 'go ahead'), retry immediately with confirm=\"{earlier_tok}\" instead of repeating "
                    f"the read-back; otherwise give ONE brief one-sentence read-back and ask for a clear go-ahead."
                )
            # Reuse an existing pending gate for the same target + kind on this turn so retries stay tidy
            existing_tok = next(
                (k for k, g in self.approval_gates.items()
                 if g["target"] == target and g["kind"] == kind and g["staged_turn"] == self.caller_turn),
                None,
            )
            if existing_tok is None:
                self._gate_seq += 1
                existing_tok = f"g{self._gate_seq}"
                self.approval_gates[existing_tok] = {
                    "target": target, "where": where_label, "kind": kind, "label": label,
                    "staged_turn": self.caller_turn, "at": now, "preview": X.clip(text, 160),
                }
        return (
            f"HOLD — second approval gate required before {label} (token: {existing_tok}). Nothing was sent or executed. "
            f"Give ONE brief one-sentence read-back aloud (recipients and short topic/effect) and ask for a clear "
            f"go-ahead — never treat vague praise like 'those are good ideas' or a question as confirmation. Once the "
            f"caller explicitly confirms on their next turn (even if they cut off the read-back with 'send it' or 'go "
            f"ahead'), immediately retry with confirm=\"{existing_tok}\" instead of repeating the read-back."
        )

    def _open_sessions_in_folder(self, folder):
        """Return short descriptions of sessions currently open or running in `folder` (runs, managed desk windows,
        or live external writers), to prevent accidentally spawning duplicate sessions in the same repo."""
        try:
            want = os.path.realpath(os.path.expanduser(str(folder)))
        except OSError:
            want = os.path.expanduser(str(folder))
        found = {}

        def _same_dir(p):
            if not p:
                return False
            try:
                return os.path.realpath(os.path.expanduser(str(p))) == want
            except OSError:
                return str(p) == want

        def _note(cli, sid, state_word, meta=None):
            if (cli, sid) in found:
                return
            if meta is None and cli in self.stores:
                try:
                    meta = self.stores[cli].find(sid)
                except Exception:  # noqa: BLE001
                    meta = None
            h = self.handle(cli, sid)
            name = (meta.name() if meta else "") or self.title_of(f"{cli}:{sid}") or sid
            found[(cli, sid)] = f'{h} {cli} "{X.clip(name, 50)}" ({state_word})'

        with self.mu:
            runs = list(self.runs.items())
            desked = list(self.desked.keys())
            folders = dict(self.folders)
        for (cli, sid), run in runs:
            f = getattr(run, "cwd", "") or folders.get((cli, sid), "")
            if not f and cli in self.stores:
                try:
                    m = self.stores[cli].find(sid)
                    f = m.folder if m else ""
                except Exception:  # noqa: BLE001
                    f = ""
            if _same_dir(f):
                _note(cli, sid, "running")
        if self.desk is not None:
            for cli, sid in desked:
                if (cli, sid) in found or not self.desk.has(cli, sid):
                    continue
                f = folders.get((cli, sid), "")
                m = None
                if not f and cli in self.stores:
                    try:
                        m = self.stores[cli].find(sid)
                        f = m.folder if m else ""
                    except Exception:  # noqa: BLE001
                        f = ""
                if _same_dir(f):
                    _note(cli, sid, "open in window", meta=m)
        writers_all = self._writers_all()
        for cli, wmap in writers_all.items():
            st = self.stores.get(cli)
            for sid, w in (wmap or {}).items():
                if (cli, sid) in found:
                    continue
                m = None
                if st is not None:
                    try:
                        m = st.find(sid)
                    except Exception:  # noqa: BLE001
                        m = None
                f = (m.folder if m else "") or folders.get((cli, sid), "")
                if _same_dir(f):
                    where_w = "open in desktop app" if getattr(w, "kind", "") == "app" else "open in terminal"
                    _note(cli, sid, where_w, meta=m)
        return list(found.values())

    def memory_read(self, cli, sid, at=None):
        """The talker has just read this session (its transcript or its card): what it knows of it is as of now."""
        with self.mu:
            self.wm_read[(cli, sid)] = self.clock() if at is None else at

    def last_write(self, cli, sid):
        """When the session last wrote anything (its transcript's last event; else its store's last change), or 0."""
        d = self.digester
        evs = d.events((cli, sid)) if d is not None else []
        if evs:
            return max(e["at"] for e in evs)
        try:
            s = self.stores[cli].find(sid)
        except Exception:  # noqa: BLE001
            s = None
        return float(s.last) if s else 0.0

    def fresh_check(self):
        """Verify before speaking: the sessions read on this call that wrote since that read -> one call note (or "").
        Runs of mine are left out (their updates carry what they write). Each newer write is told once."""
        if not self.verify_on:
            return ""
        with self.mu:
            read = dict(self.wm_read)
            mine = set(self.runs)
        stale = []
        for key, at in read.items():
            if key in mine:
                continue
            try:
                lw = self.last_write(*key)
            except Exception:  # noqa: BLE001
                continue
            if lw > at + 1 and self.wm_told.get(key) != lw:
                self.wm_told[key] = lw
                stale.append(f"{self.handle(*key)} wrote at {X.hm(lw)}, after I last read it at {X.hm(at)}")
        if not stale:
            return ""
        return ("(call note: fresh check: " + "; ".join(stale) + ". What I know of it may be out of date: I read its card "
                "(read_cards) or its transcript before I state where that work stands.)")

    def ignored_directive_for(self, text, session_ref="", handle=""):
        """Return matching persistent 'ignore' directive when caller memory is enabled, else None."""
        if not self.memory_on or self.caller_memory is None:
            return None
        return self.caller_memory.match_ignored(text, session_ref=session_ref, handle=handle)

    def _resolve_memory_sessions(self, sessions):
        """Resolve handles like 'a42' into durable 'cli:sid' refs so directives survive restarts."""
        if not sessions:
            return []
        raw = sessions.split(",") if isinstance(sessions, str) else list(sessions)
        out = []
        for item in raw:
            tok = str(item or "").strip()
            if not tok:
                continue
            try:
                cli, sid = self.resolve(tok)
                ref = f"{cli}:{sid}"
            except LookupError:
                ref = tok
            if ref not in out:
                out.append(ref)
        return out

    def t_manage_memory(self, action, kind="", topic="", text="", keywords="", sessions=""):
        """Save, remove, or list persistent cross-call caller memory (ignored topics, standing preferences, notes)."""
        if not self.memory_on:
            return "caller memory is off in the line's settings (orchestra.memory)."
        act = str(action or "").strip().lower()
        if act == "list":
            entries = self.caller_memory.entries()
            if not entries:
                return "no saved cross-call memory entries yet."
            lines = [f"Saved cross-call memory ({len(entries)}):"]
            for e in entries:
                t = f" «{e['topic']}»" if e.get("topic") else ""
                kw = f" [aliases: {', '.join(e['keywords'])}]" if e.get("keywords") else ""
                lines.append(f"- [{e['id']}] {e['kind']}{t}{kw}: {e['text']}")
            return "\n".join(lines)
        if act == "save":
            k = str(kind or "").strip().lower() or ("ignore" if topic and not text else "note")
            resolved = self._resolve_memory_sessions(sessions)
            entry, created = self.caller_memory.save(
                k,
                topic=topic,
                text=text,
                keywords=keywords,
                sessions=resolved,
                source="tool",
            )
            verb = "saved" if created else "updated"
            label = f" «{entry['topic']}»" if entry.get("topic") else ""
            return f"{verb} cross-call memory [{entry['id']}] ({entry['kind']}{label}): {entry['text']}"
        if act == "remove":
            raw_t = str(topic or "").strip()
            eid = raw_t if re.match(r"^m\d+$", raw_t) else ""
            removed = self.caller_memory.remove(
                topic="" if eid else raw_t,
                entry_id=eid,
                text=str(text or "").strip(),
                kind=str(kind or "").strip().lower(),
            )
            if not removed:
                what = topic or text or kind or "that query"
                return f"no saved cross-call memory matched «{what}»."
            names = ", ".join(f"[{e['id']}] {e['topic'] or e['text'][:40]}" for e in removed)
            return f"removed cross-call memory: {names}."
        raise LookupError(f"unknown memory action {action!r}; use save, remove, or list")

    def t_remember(self, text, persist=False, kind="", topic="", keywords=""):
        """Keep a line in this call's working memory, or save a durable cross-call preference/directive when
        persist=true or kind is 'ignore'/'preference'/'note'."""
        if not self.memory_on:
            return "working memory is off in the line's settings (orchestra.memory)."
        k = str(kind or "").strip().lower()
        if persist or k in MEM.KINDS:
            return self.t_manage_memory("save", kind=k or "note", topic=topic, text=text, keywords=keywords)
        text = " ".join(str(text or "").split())
        if not text:
            raise LookupError("remember what?")
        with self.mu:
            self.wm_notes.append((self.clock(), text))
            n = len(self.wm_notes)
        return f"kept ({n} in this call's memory)."

    def t_recall(self):
        """This call's working memory (plus persistent caller memory when present) and sessions read on this call."""
        if not self.memory_on:
            return "working memory is off in the line's settings (orchestra.memory)."
        with self.mu:
            notes, read = list(self.wm_notes), dict(self.wm_read)
        out = ["Kept on this call:"] + ([f"- [{X.hm(at)}] {t}" for at, t in notes] or ["- nothing yet"])
        out.append("Sessions I read on this call:")
        if not read:
            out.append("- none yet")
        for key, at in sorted(read.items(), key=lambda kv: -kv[1]):
            lw = self.last_write(*key)
            newer = f"; it wrote since, at {X.hm(lw)}: read it again before stating its state" if lw > at + 1 else \
                "; nothing new since"
            out.append(f"- {self.handle(*key)} read at {X.hm(at)}{newer}")
        persisted = self.caller_memory.entries() if self.caller_memory is not None else []
        if persisted:
            out.append("Persistent caller memory (across calls):")
            for e in persisted:
                t = f" «{e['topic']}»" if e.get("topic") else ""
                out.append(f"- [{e['id']}] {e['kind']}{t}: {e['text']}")
        return "\n".join(out)

    def t_read_cards(self, session=None, since=None):
        """The live state card of one session, or of every session active since `since` (default: the digest window)."""
        if self.cards is None:
            return "state cards are off in the line's settings (orchestra.cards)."
        now = self.clock()
        if session:
            cli, sid = self.resolve(session)
            self.memory_read(cli, sid, now)
            writers = {cli: self._writers(cli)}
            c = self.cards.card((cli, sid), now, writers=writers)
            return c or f"{self.handle(cli, sid)}: no card (it is not followed: read_session reads it)."
        secs = X_since(since, now) if since else None
        keys = self.cards.keys(secs, now)
        if not keys:
            return "no session was active in that time."
        writers = self._writers_all({k[0] for k in keys})
        bag = F.bag(self.digester) if self.digester is not None else None
        out = []
        for key in keys:
            c = self.cards.card(key, now, writers=writers, bag=bag)
            if c:
                self.memory_read(*key, now)
                out.append(c)
        return "\n\n".join(out) if out else "no session was active in that time."

    def t_show_session(self, session):
        """Open the session itself (its CLI's own interactive screen, resumed) in a window on the caller's screen."""
        cli, sid = self.resolve(session)
        h = self.handle(cli, sid)
        if self.desk is None:
            return self._follow_show(cli, sid, h, session)
        if not self._desk_ok(cli):
            return f"{self.adapters[cli].label} sessions cannot open in a window here (tmux is needed)."
        if self.desk.has(cli, sid):
            said = self._desk_open(cli, sid)
            cleared, modal = self._clear_startup_prompts(cli, sid, wait_s=0.3)
            if modal:
                return (f"{h}: {said}, but it is waiting on a startup prompt ({modal}); "
                        f"tell the caller and clear it with answer_prompt or press_keys.")
            note = f" (cleared {', '.join(cleared)})" if cleared else ""
            return f"{h}: {said}{note}."
        key = (cli, sid)
        with self.mu:
            running = key in self.runs
        if running:
            with self.mu:
                self.desk_after.add(key)
            self._watch_desk()
            return f"{h} is in the middle of a turn I run; its window opens the moment that turn ends."
        w = self._writers(cli).get(sid)
        if w is not None and w.kind == "terminal":
            return f"{h} is already open in a terminal of its own on the screen."
        if w is not None and w.kind == "app":
            return f"{h} is already open in the {self.adapters[cli].label} desktop app on the screen."
        if w is not None:
            with self.mu:
                self.desk_after.add(key)
            self._watch_desk()
            return (f"{h} is running {w.kind and 'in the ' + w.kind or 'elsewhere'} (pid {w.pid}); its window opens as soon "
                    f"as that process lets go of it, so there are never two writers.")
        if (cli, sid) not in self.folders and self.stores[cli].find(sid) is None:
            raise LookupError(f"{h} ({cli}:{sid}) does not exist in {self.adapters[cli].label}'s saved sessions; "
                              f"use start_session to open a fresh window.")
        said = self._desk_open(cli, sid)
        cleared, modal = self._clear_startup_prompts(cli, sid, wait_s=4.0)
        if modal:
            return (f"{h}: {said}, but it is waiting on a startup prompt ({modal}); "
                    f"tell the caller and clear it with answer_prompt or press_keys.")
        note = f" (cleared {', '.join(cleared)})" if cleared else ""
        return f"{h}: {said}{note}."

    def _follow_show(self, cli, sid, h, session):
        """No real windows here: the log window that follows the session (follow.py), else off."""
        if self.follow is None:
            return "session windows are off in the line's settings (orchestra.show_sessions)."
        w = self._writers(cli).get(sid)
        if w is not None and getattr(w, "kind", "") in ("terminal", "app"):
            return f"{h} is already open in a terminal or app of its own on the screen."
        try:
            recent = self.t_read_session(session, turns=3)
        except Exception:  # noqa: BLE001 (the window opens anyway)
            recent = ""
        title = self.title_of(f"{cli}:{sid}") or self.adapters[cli].label
        if self.follow.show(cli, sid, h, title, recent):
            return f"opened a window for {h} on the screen: its recent exchanges, then what it does from now on."
        return f"{h} already has its window open."

    def t_session_screen(self, session):
        """What the session's terminal shows right now (its window here, a tmux pane, a Terminal or iTerm tab)."""
        cli, sid = self.resolve(session)
        h = self.handle(cli, sid)
        target = self._typer_of(cli, sid)
        if target is None or not hasattr(target, "screen"):
            w = self._writers(cli).get(sid)
            if w is not None and w.kind == "app":
                return (f"{h} is open in the {self.adapters[cli].label} desktop app, which has no terminal screen I "
                        f"can read (use read_cards or read_session for its live transcript).")
            return f"{h} is not open in a terminal I can read (show_session opens it in one)."
        text = (target.screen() or "").rstrip()
        lines = [ln.rstrip() for ln in text.splitlines()]
        while lines and not lines[0]:
            lines.pop(0)
        return f"{h}'s screen now:\n" + "\n".join(lines[-60:]) if lines else f"{h}'s screen is empty."

    def t_press_keys(self, session, keys):
        """Keys pressed in the session's terminal, as the caller would (Escape, Enter, Up, Down, Tab, BTab = Shift-Tab,
        C-c, a digit, a letter): pickers, dialogs and mode switches. -> its screen after them."""
        cli, sid = self.resolve(session)
        h = self.handle(cli, sid)
        names = [k for k in re.split(r"[\s,]+", str(keys or "")) if k]
        if not names:
            raise LookupError("which keys?")
        target = self._typer_of(cli, sid)
        if target is None:
            if self._desk_ok(cli) and self._writers(cli).get(sid) is None and self._desk_up(cli, sid) is not None:
                target = self._typer_of(cli, sid)
            if target is None:
                return f"{h} is not open in a terminal I can press keys in."
        how = getattr(target, "how", "")
        if how != "tmux" and any(len(k) > 1 and not k.isdigit() and not (how == "iTerm2" and k in keys._ITERM_KEYS)
                                 for k in names):
            return (f"{h} is open in {target.how}, which takes only typed text and digits from me; keys like "
                    f"{names[0]} need its window here (show_session opens it in one).")
        ok, why = target.press(*names)
        if not ok:
            return f"the keys did not go in to {h}: {why}"
        self.driven.add((cli, sid))
        time.sleep(KEY_SETTLE_S)
        return f"pressed {' '.join(names)} in {h}. " + self.t_session_screen(session)

    def _turn_state(self, cli, sid):
        """-> (ended, marker, text): the session's last turn by its own record: ended True/False (None: cannot tell),
        a marker that changes with each step, and what it last wrote."""
        if cli == "agy":
            return self.stores["agy"].turn_state(sid)
        if cli == "opencode":
            try:
                v = self.stores[cli].read(sid, 1)
            except Exception:  # noqa: BLE001
                v = None
            if not v:
                return None, None, ""
            last = (v.get("turns") or [{}])[-1]
            return v.get("ended"), v.get("last"), str(last.get("said") or "")
        try:
            m = self.stores[cli].find(sid)
        except Exception:  # noqa: BLE001
            m = None
        if m is None:
            return None, None, ""
        text = ""
        if m.ended:
            try:
                text = self.t_read_session(f"{cli}:{sid}", turns=1)
            except Exception:  # noqa: BLE001
                text = ""
            text = text.rsplit("it:", 1)[-1] if "it:" in text else text[-800:]
        return m.ended, m.last, text

    def _watch_desk(self):
        if getattr(self, "_dw", None) and self._dw.is_alive():
            return

        def loop():
            while not self._stop.wait(DESK_POLL_S):
                with self.mu:
                    keys = (set(self.desked) | set(self.goals) | set(self.desk_after)) - set(self.runs)
                has_desk_ready = bool(self.desk is not None and self.desk.ready())
                if not keys and not self.desked and not has_desk_ready:
                    return
                for key in keys:
                    try:
                        self._desk_tick(*key)
                    except Exception as x:  # noqa: BLE001
                        self.on_update(f"{self.handle(*key)}: watching its window failed once: {type(x).__name__}")
                if has_desk_ready and (self.clock() - self._last_desk_reap) >= 60.0:
                    try:
                        self._reap_desk(include_idle=False)
                    except Exception:  # noqa: BLE001
                        pass
        self._dw = threading.Thread(target=loop, daemon=True)
        self._dw.start()

    def _reap_desk(self, include_idle=False):
        """Clean up dead `[Process completed]` macOS Terminal windows and finished idle managed tmux windows.
        Never closes sessions with a running turn, active goal loop, queued/urgent work, or a pending prompt.
        -> (dead_windows_closed, idle_sessions_closed, active_remaining)."""
        if self.desk is None or not self.desk.ready():
            return 0, 0, 0
        now = self.clock()
        self._last_desk_reap = now
        dead_closed = 0
        if hasattr(self.desk, "reap_dead_windows"):
            try:
                dead_closed = int(self.desk.reap_dead_windows() or 0)
            except Exception:  # noqa: BLE001
                dead_closed = 0
        with self.mu:
            desked_items = list(self.desked.items())
            runs = set(self.runs)
            goals = set(self.goals)
            queued = {k for k, v in self.queue.items() if v} | {k for k, v in self.urgent.items() if v}

        idle_closed = 0
        active_remaining = 0
        seen_names = set()

        def _should_close_idle(last_act):
            if include_idle:
                return True
            return self.desk_idle_close_s > 0 and (now - last_act) >= self.desk_idle_close_s

        for key, opened_at in desked_items:
            cli, sid = key
            sname = self.desk.name(cli, sid) if hasattr(self.desk, "name") else ""
            if sname:
                seen_names.add(sname)
            if not self.desk.has(cli, sid):
                if hasattr(self.desk, "close_window"):
                    self.desk.close_window(cli, sid)
                with self.mu:
                    self.desked.pop(key, None)
                continue
            if key in runs or key in goals or key in queued:
                active_remaining += 1
                continue
            try:
                if self.turn_open(cli, sid) or self.waits_of(cli, sid):
                    active_remaining += 1
                    continue
            except Exception:  # noqa: BLE001
                active_remaining += 1
                continue
            last_act = float(opened_at or 0.0)
            try:
                meta = self.stores[cli].find(sid) if cli in self.stores else None
                if meta is not None and meta.last:
                    last_act = max(last_act, float(meta.last))
            except Exception:  # noqa: BLE001
                pass
            if hasattr(self.desk, "session_activity"):
                try:
                    tact = self.desk.session_activity(cli, sid)
                    if tact:
                        last_act = max(last_act, float(tact))
                except Exception:  # noqa: BLE001
                    pass
            if _should_close_idle(last_act):
                if self.desk.close(cli, sid):
                    idle_closed += 1
                with self.mu:
                    self.desked.pop(key, None)
                    self.desk_after.discard(key)
            else:
                active_remaining += 1

        # Also check orphaned `vl-<cli>-<id8>` tmux sessions left over from before a daemon restart
        if hasattr(self.desk, "list_sessions"):
            try:
                live_tmux = list(self.desk.list_sessions() or ())
            except Exception:  # noqa: BLE001
                live_tmux = []
            for sname, _att, tact in live_tmux:
                if sname in seen_names or not sname.startswith("vl-"):
                    continue
                parts = sname.split("-", 2)
                if len(parts) != 3 or parts[1] not in self.stores:
                    continue
                cli, prefix = parts[1], parts[2]
                matched = None
                try:
                    hits = [s for s in self.stores[cli].list(400) if s.id.replace("-", "").startswith(prefix.replace("_", "")) or s.id.startswith(prefix)]
                    if len(hits) == 1:
                        matched = hits[0]
                except Exception:  # noqa: BLE001
                    matched = None
                if matched is not None:
                    key = (cli, matched.id)
                    if key in runs or key in goals or key in queued:
                        active_remaining += 1
                        continue
                    try:
                        if self.turn_open(cli, matched.id, matched) or self.waits_of(cli, matched.id, meta=matched):
                            active_remaining += 1
                            continue
                    except Exception:  # noqa: BLE001
                        active_remaining += 1
                        continue
                    last_act = max(float(tact or 0.0), float(matched.last or 0.0))
                else:
                    last_act = float(tact or 0.0)
                if _should_close_idle(last_act):
                    close_fn = getattr(self.desk, "close_name", None)
                    if close_fn is not None and close_fn(sname):
                        idle_closed += 1
                else:
                    active_remaining += 1

        return dead_closed, idle_closed, active_remaining

    def t_cleanup_sessions(self, include_idle=False):
        """Close dead `[Process completed]` Terminal windows and finished idle managed session windows."""
        if self.desk is None or not self.desk.ready():
            return "managed session windows are not enabled on this machine."
        dead_n, idle_n, active_n = self._reap_desk(include_idle=bool(include_idle))
        parts = []
        if dead_n:
            parts.append(f"closed {dead_n} dead completed Terminal window{'s' if dead_n != 1 else ''}")
        if idle_n:
            parts.append(f"closed {idle_n} finished idle terminal session{'s' if idle_n != 1 else ''}")
        if not parts:
            return (f"no closed or finished idle terminal windows needed cleanup "
                    f"({active_n} active session window{'s' if active_n != 1 else ''} still open).")
        return f"{'; '.join(parts)} ({active_n} active session window{'s' if active_n != 1 else ''} kept open)."

    def _desk_tick(self, cli, sid):
        """One look at a session not run here: a window waiting to open opens once nothing holds the session; a window
        whose session finished a turn tells the call, and a goal I keep sends it on (typed into its window)."""
        key, h = (cli, sid), self.handle(cli, sid)
        if key in self.desk_after:
            if self._writers(cli).get(sid) is None:
                try:
                    self.on_update(f"{h}: {self._desk_open(cli, sid)}.")
                except LookupError as x:
                    with self.mu:
                        self.desk_after.discard(key)
                    self.on_update(f"{h}: its window did not open ({x}).")
            return
        if key in self.desked and not self.desk.has(cli, sid):
            if hasattr(self.desk, "close_window"):
                self.desk.close_window(cli, sid)
            with self.mu:
                self.desked.pop(key, None)
            self.on_update(f"{h}: its window's session was quit and its window closed.")
        if key not in self.desked and key not in self.goals:
            return
        if key not in self.desked and self._writers(cli).get(sid) is None:
            return                          # (a goal for a session nothing holds: a run here keeps it, _done)
        ended, marker, text = self._turn_state(cli, sid)
        before = self.turn_seen.get(key)
        self.turn_seen[key] = (ended, marker)
        if before is None or ended is not True or marker == before[1]:
            return
        if before[0] is not False and key not in self.goals:
            return                          # (a turn end seen from the start: no running turn ended here)
        raw = str(text or "")
        summary = X.clean_summary(raw, max(S.TEXT_CUT, DG.RESULT_SUMMARY_CHARS))
        if key in self.driven or key in self.goals:
            trunc = f" (truncated: call read_session {h} turns=1 before summarizing)" if summary.endswith("…") else ""
            if summary and DG.VERDICT.search(raw):
                self.on_update(f"{h} finished WITH A RESULT in its window: «{summary}»{trunc} (tell the caller now, before other news)")
            else:
                self.on_update(f"{h} finished its turn in its window" + (f": {summary}{trunc}" if summary else "."))
            self.event("finished")
        self._goal_next(key, h, [raw], "finished")

    def t_read_session(self, session, turns=None, since=None, before=None, full=None, at=None, chars=None):
        cli, sid = self.resolve(session)
        n = max(1, int(turns or self.read_turns))
        self.memory_read(cli, sid)
        active = (cli != "agy" or bool(self.stores[cli].step_log(sid))) and self._active(cli, sid)
        if full is None:                    # (an active session is read deep by default: enough to discuss it)
            full = active
        if active and not turns:
            n = max(n, ACTIVE_TURNS)
        if cli == "agy" and not self.stores[cli].step_log(sid):     # (no step log on disk: the list row and the turns run from here)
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
        head = self._read_head(cli, sid, s.name(), s.folder, s.model, s.effort, s.permission, s.last, meta=s)
        cap = None if chars is None else (int(chars) if int(chars) > 0 else 10 ** 9)   # (chars=0: no limit)
        return "\n".join(head + DG.read(self, cli, sid, n, since, before, bool(full), at, meta=s, max_chars=cap))

    def _active(self, cli, sid):
        if (cli, sid) in self.runs or self.turn_open(cli, sid):
            return True
        try:
            s = self.stores[cli].find(sid)
        except Exception:  # noqa: BLE001
            return False
        return bool(s and self.clock() - s.last < DG.ACTIVE_S)

    def _read_head(self, cli, sid, title, folder, model, effort, permission, last, meta=None):
        state, w = self.state_of(cli, sid, meta=meta)
        h = self.handle(cli, sid)
        nxt = self.settings.get((cli, sid))
        out = [f"{h} {self.adapters[cli].label} · {state}" + (f" ({w.kind}, {w.status or 'status unknown'})" if w else ""),
               f"title: {title}", f"folder: {_home_short(folder)}",
               f"model: {model or 'unknown'} · effort: {effort or 'default'} · permission: "
               f"{permission or 'default'}" + (f" · set for its next turn: {_said(nxt)}" if nxt else ""),
               f"last activity: {ix.age(self.clock() - last)} ago" if last else "last activity: unknown"]
        how, opener = self.where(cli, sid)
        out.append(f"where: it runs {how}" + (f"; to open it at a terminal: {opener}" if opener else ""))
        with self.mu:
            q = list(self.urgent.get((cli, sid), [])) + list(self.queue.get((cli, sid), []))
        if q:
            out.append(f"to go in as its next turn: {len(q)} message(s)")
        return out

    def t_start_session(self, cli="", folder="", prompt="", model=None, effort=None, permission=None, title=None,
                        allow_duplicate=False, confirm=""):
        return self._start_session(cli, folder, prompt=prompt, model=model, effort=effort, permission=permission,
                                   title=title, allow_duplicate=allow_duplicate, confirm=confirm, check_gate=True)

    def _start_session(self, cli="", folder="", prompt="", model=None, effort=None, permission=None, title=None,
                       allow_duplicate=False, confirm="", check_gate=False):
        explicit_cli = str(cli or "").strip().lower()
        def_cli, def_model, def_effort = self.get_default_worker()
        cli = explicit_cli or def_cli
        if not cli:
            raise LookupError("no coding CLI configured")
        if not str(folder or "").strip():
            raise LookupError("folder is required")
        # Inherit default model & effort only when targeting the default worker CLI (never leak one CLI's model slug into another)
        if cli == def_cli:
            if not (model or "").strip() and def_model:
                model = def_model
            if not (effort or "").strip() and def_effort:
                effort = def_effort
        a = self._ready(cli)
        path = pathlib.Path(os.path.expanduser(folder))
        if not path.is_dir():
            raise LookupError(f"no folder {folder}")
        s = C.Settings(model, effort, permission)
        why = a.check(s)
        if why:
            raise LookupError(why)
        prompt = (prompt or "").strip()
        if prompt:
            relay.assert_outgoing(prompt, self.caller_name)
        if not allow_duplicate:
            existing = self._open_sessions_in_folder(path)
            if existing:
                desc = "; ".join(existing[:4])
                return (
                    f"Refused to start a duplicate session in {_home_short(str(path))}: already open here: {desc}. "
                    f"Reuse an existing session with send_message, stop and close it first with "
                    f"stop_session(..., close=true), or retry start_session with allow_duplicate=true only if the "
                    f"caller explicitly wants a parallel session."
                )
        if prompt and check_gate:
            hold = self._check_approval_gate(cli, os.path.realpath(str(path)), _home_short(str(path)), prompt, confirm)
            if hold:
                return hold
        # When real session windows are enabled, open the fresh session directly in a Terminal window right away
        # (never force headless -p first, and support opening an empty fresh window when prompt is omitted).
        if self._desk_ok(cli):
            return self._start_in_desk(cli, a, path, prompt, s, title)
        if not prompt:
            raise LookupError("a headless session needs a first prompt (real session windows are off)")
        new_id = str(uuid.uuid4()) if cli == "claude" else None
        argv = a.start_argv(path, prompt, s, title, new_id)
        run = self._launch(cli, new_id, argv, str(path), prompt, s, fresh=True)
        return self._started(cli, run, "started")

    def _start_in_desk(self, cli, a, path, prompt, settings, title=None):
        """Start a brand-new session directly in its own real interactive Terminal window (desk.py)."""
        label = title or (f"{a.label} · {prompt[:40]}" if prompt else f"new {a.label} · {path.name}")
        if cli == "claude":
            new_id = str(uuid.uuid4())
            argv = a.screen_argv(None, settings, prompt=prompt or None, new_id=new_id)
            said = self.desk.open(cli, new_id, argv, str(path), label)
            key = (cli, new_id)
            h = self.handle(cli, new_id)
            with self.mu:
                self.folders[key] = str(path)
                self.desked[key] = time.time()
                self.driven.add(key)
            self._watch_desk()
            cleared, modal = self._clear_startup_prompts(cli, new_id, wait_s=4.0)
            if modal:
                return (f"started {h}: {said}, but it is waiting on a startup prompt ({modal}) before running; "
                        f"tell the caller and clear it with answer_prompt or press_keys.")
            note = f" (cleared {', '.join(cleared)})" if cleared else ""
            return (f"started {h}: {said}{note}" + ("; it is working on your prompt." if prompt else " (empty, ready)."))
        # For CLIs that assign their own conversation ID on startup (Antigravity, Codex, OpenCode):
        # launch fresh with no --conversation / resume flag, then discover and adopt its real ID if prompt was given.
        store = self.stores.get(cli)
        before_ids = set()
        if store is not None:
            try:
                if hasattr(store, "_at"):
                    store._at = 0.0
                before_ids = {x.id for x in store.list(60)}
            except Exception:  # noqa: BLE001
                before_ids = set()
            before_ids |= set(self._writers(cli).keys())
        tmp_name = f"vl-{cli}-new-{uuid.uuid4().hex[:6]}"
        argv = a.screen_argv(None, settings, prompt=prompt or None)
        said = self.desk.open_named(tmp_name, argv, str(path), label)
        if not prompt:
            return f"opened a fresh {a.label} session in a Terminal window in {_home_short(str(path))} ({said})."
        # Briefly watch for the newly created session ID so we can bind its handle and rename the tmux session
        new_sid = None
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            cand = set(self._writers(cli).keys()) - before_ids
            if not cand and store is not None:
                try:
                    if hasattr(store, "_at"):
                        store._at = 0.0
                    cand = {x.id for x in store.list(30)} - before_ids
                except Exception:  # noqa: BLE001
                    cand = set()
            if cand:
                new_sid = next(iter(cand))
                break
        if new_sid:
            self.desk.rename(tmp_name, cli, new_sid)
            key = (cli, new_sid)
            h = self.handle(cli, new_sid)
            with self.mu:
                self.folders[key] = str(path)
                self.desked[key] = time.time()
                self.driven.add(key)
            self._watch_desk()
            cleared, modal = self._clear_startup_prompts(cli, new_sid, wait_s=4.0)
            if modal:
                return (f"started {h}: {said}, but it is waiting on a startup prompt ({modal}) before running; "
                        f"tell the caller and clear it with answer_prompt or press_keys.")
            note = f" (cleared {', '.join(cleared)})" if cleared else ""
            return f"started {h}: {said}{note}; it is working on your prompt."
        cleared, modal = self._clear_startup_prompts(cli, None, wait_s=2.0, session_name=tmp_name)
        if modal:
            return (f"opened a fresh {a.label} session in a Terminal window in {_home_short(str(path))} ({said}), "
                    f"but it is waiting on a startup prompt ({modal}); clear it with press_keys or answer_prompt.")
        note = f" (cleared {', '.join(cleared)})" if cleared else ""
        return f"opened a fresh {a.label} session in a Terminal window in {_home_short(str(path))} ({said}{note}); it is working on your prompt."

    def _clear_startup_prompts(self, cli, sid, wait_s=4.0, session_name=None):
        """After opening a real window, watch briefly for CLI startup dialogs (workspace trust, project MCP approval),
        clear safe startup prompts so the session actually runs, and return (cleared_labels, remaining_blocking_prompt)."""
        if self.desk is None:
            return [], None
        if session_name and hasattr(self.desk, "pane_pid_name"):
            pid = self.desk.pane_pid_name(session_name)
        elif sid and hasattr(self.desk, "pane_pid"):
            pid = self.desk.pane_pid(cli, sid)
        else:
            return [], None
        if not pid:
            return [], None
        tgt = self.typer(pid)
        if tgt is None or not hasattr(tgt, "screen"):
            return [], None
        cleared = []
        end = time.monotonic() + wait_s
        while True:
            scr = tgt.screen() or ""
            clear = W.startup_clear_keys(scr)
            if clear and hasattr(tgt, "press") and len(cleared) < 3:
                label, keys = clear
                ok, _why = tgt.press(*keys)
                if ok:
                    cleared.append(label)
                    time.sleep(0.5)
                    end = max(end, time.monotonic() + 2.0)
                    continue
            if _screen_looks_ready(scr):
                break
            if time.monotonic() >= end:
                break
            time.sleep(0.3)
        remaining = W.blocking_prompt(tgt.screen() or "")
        return cleared, remaining

    def t_fork_session(self, session, prompt, confirm=""):
        return self._fork_session(session, prompt, confirm=confirm, check_gate=True)

    def _fork_session(self, session, prompt, confirm="", check_gate=False):
        if prompt:
            relay.assert_outgoing(prompt, self.caller_name)
        cli, sid = self.resolve(session)
        if prompt and check_gate:
            hold = self._check_approval_gate(cli, sid, self.handle(cli, sid), prompt, confirm)
            if hold:
                return hold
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

    def event(self, kind):
        """Something with an event sound happened (sound_sets.EVENTS); a failing listener never breaks the work."""
        try:
            self._on_event(kind)
        except Exception:  # noqa: BLE001
            pass

    def t_send_message(self, session, text, when="queue", confirm=""):
        relay.assert_outgoing(text, self.caller_name)
        relay.assert_send_not_faking_control(text)
        cli, sid = self.resolve(session)
        hold = self._check_approval_gate(cli, sid, self.handle(cli, sid), text, confirm)
        if hold:
            return hold
        said = self._send_message(session, text, when)
        if "so it did not go in." not in said:
            self.event("sent")
        return said

    OPEN = {"claude": "claude --resume {id}", "codex": "codex resume {id}", "opencode": "opencode --session {id}",
            "agy": "agy --conversation {id}"}

    def where(self, cli, sid):
        """-> (how it runs, in words; the command that opens it at a terminal, or ""): for the caller's question "where is
        it?", since work the line runs has no window anywhere."""
        state, w = self.state_of(cli, sid)
        folder = _home_short(self._folder(cli, sid))
        if state == "running":
            how = f"in the background on this computer, with no window (in {folder})"
        elif w is not None and w.kind == "terminal":
            how = f"in its open terminal or app (in {folder})"
        elif w is not None and w.kind == "app":
            how = f"in the {self.adapters[cli].label} desktop app (in {folder})"
        elif w is not None and w.kind == "background":
            how = (f"in the background on this computer with no window, in a process I did not start (pid {w.pid}); "
                   f"a message for it goes to a fork that carries the work on (in {folder})")
        elif w is not None:
            how = f"as a {w.kind} process (in {folder})"
        else:
            how = f"nowhere right now: it is idle (in {folder})"
        cmd = self.OPEN.get(cli, "")
        opener = f"cd {folder} && {cmd.format(id=sid)}" if cmd and (w is None or w.kind not in ("terminal", "app")) else ""
        return how, opener

    def _show_where(self, cli, sid):
        """A run of mine got its session: a line on the call page saying it runs in the background, and how to open it
        (work the line runs has no window anywhere: "where is it?")."""
        try:
            how, opener = self.where(cli, sid)
            self._emit_tool("mcp__sessions__where", {"session": self.handle(cli, sid), "how": how, "open": opener},
                            cli=cli, sid=sid)
        except Exception:  # noqa: BLE001
            pass

    def _send_message(self, session, text, when="queue"):
        relay.assert_outgoing(text, self.caller_name)
        cli, sid = self.resolve(session)
        self._ready(cli)
        mode = WHEN.get(when)
        if mode is None:
            raise LookupError("when is queue or steer")
        key, h = (cli, sid), self.handle(cli, sid)
        self.driven.add(key)
        for _ in range(6):                  # (a run here may start or end between the looks)
            with self.mu:
                run = self.runs.get(key)
            if run is not None:
                said = self._to_run(cli, sid, h, run, text, mode)
                if said:
                    return said
                # (its input is closed: the process is ending. The message waits for its end, which sends it as the next
                # turn (_done). Waiting here for the end instead held the caller in silence up to a minute per send while a
                # process lingered, then failed with "kept starting and ending"; mdad heard 70 s and 130 s silences.)
                with self.mu:
                    ending = self.runs.get(key) is run
                    if ending:
                        (self.urgent if mode == "steer" else self.queue).setdefault(key, []).append(text)
                if ending:
                    self._save_pending()
                    return f"sent to {h}: it is finishing its turn and takes this as its next one."
                continue                    # (it ended meanwhile: the message goes in now)
            try:
                return self._go_in(cli, sid, text, mode)
            except Running:
                continue
        raise LookupError(f"{h} kept starting and ending; send it again")

    def _to_run(self, cli, sid, h, run, text, mode):
        """A message for a turn I run, the CLI's own way -> what to tell, or None (its input has closed: it is ending)."""
        key = (cli, sid)
        if run.adapter.live_input:          # (Claude Code: its stdin; the CLI queues it, or with priority now steers)
            if not run.steer(text, "now" if mode == "steer" else None):
                return None
            run.steered.append(text)
            return f"steered {h}: it takes it now." if mode == "steer" else f"sent to {h}: it takes it at its next step."
        if cli == "opencode":               # (a server holding the session: the turn's own loop takes it)
            srv = self.oc_find(run.pid, sid)
            if srv is not None:
                if mode == "steer":
                    srv.abort(sid)
                ok, _ = srv.prompt(sid, text)
                if ok:
                    return f"steered {h}: it takes it now." if mode == "steer" else f"sent to {h}."
        if cli == "codex" and mode == "queue":
            ok, _ = self._codex_queue(sid, text)
            if ok:
                return f"sent to {h}: it takes it as its next turn."
        if mode == "steer":                 # (no steer from outside: the turn is interrupted, then resumed with it)
            with self.mu:
                self.urgent.setdefault(key, []).append(text)
            self._save_pending()
            run.interrupt()
            return f"steered {h}: its turn is cut short and it goes on with your message."
        with self.mu:                       # (no queue from outside: it is the next turn)
            self.queue.setdefault(key, []).append(text)
        self._save_pending()
        return f"sent to {h}: it takes it as its next turn."

    def _go_in(self, cli, sid, text, mode="queue"):
        """A message for a session no run here has: into whatever process holds it, else a headless turn of its own.
        Raises Running when a run here has it after all."""
        h = self.handle(cli, sid)
        state, w = self.state_of(cli, sid)
        if state == "running":
            raise Running(f"{h} is already running here")
        if w is not None:
            return self._deliver_terminal(cli, sid, h, text, w, mode)
        if self._desk_ok(cli) and (cli, sid) not in self.desk_failed:     # (the default: its real window, and in there)
            w = self._desk_up(cli, sid)
            if w is not None:
                return self._deliver_terminal(cli, sid, h, text, w, mode)
        s = self._resume_settings(cli, sid)
        folder = self._folder(cli, sid)
        try:
            self._launch(cli, sid, self.adapters[cli].resume_argv(sid, text, s, folder), folder, text, s)
        except Held:                        # (another line's run: through whatever it is)
            return self._deliver_terminal(cli, sid, h, text, self._writers(cli).get(sid), mode)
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

    def _codex_queue(self, sid, text):
        """Codex's own queue (`codex queue --thread <id> --message <text>`): the process holding the thread takes it as
        its next turn. -> (ok, why)"""
        try:
            r = subprocess.run([self.adapters["codex"].binary, "queue", "--thread", sid, "--message", text],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as x:
            return False, type(x).__name__
        return r.returncode == 0, (r.stderr.strip().splitlines() or [""])[-1][:160]

    def _inbox(self, sid, text, priority=None):
        ok, why = self.inbox_post(sid, text, priority) if priority else self.inbox_post(sid, text)
        if ok:
            self._watch_held(sid)
        return ok, why

    def inbox_door(self, sid):
        """The one inbox door of a Claude Code session (it remembers what it sent, for the session's held notices)."""
        with self.mu:
            d = self.inbox_doors.get(sid)
            if d is None:
                d = self.inbox_doors[sid] = doors.ClaudeCodeDoor(sid, attest=self.attest)
            return d

    def _watch_held(self, sid):
        """After a message went in through a session's inbox: its record is read for a while for the session's own notice
        that it holds the message for its user's approval (a session that bypasses permission prompts and did not take
        the line's attestation: docs/cli-commands.md). Told at once, as a fact, never left silent."""
        with self.mu:
            self.held_watch[sid] = time.monotonic() + doors.HELD_WINDOW_S
            if getattr(self, "_hw", None) and self._hw.is_alive():
                return

            def loop():
                while not self._stop.wait(HELD_POLL_S):
                    with self.mu:
                        now = time.monotonic()
                        for k in [k for k, until in self.held_watch.items() if until <= now]:
                            del self.held_watch[k]
                        watching = list(self.held_watch)
                    if not watching:
                        return
                    for s in watching:
                        try:
                            notices = self.held_of(s)
                        except Exception:  # noqa: BLE001    (a record that cannot be read never breaks the line)
                            continue
                        for text, cause in notices or []:
                            h = self.handle("claude", s)
                            self.on_update(f"{h}: {self._name(s, h)} is holding my message for approval in its terminal, so "
                                           f"nothing of it is done until someone approves it there (the message: "
                                           f"«{text[:120]}»" + (f"; its own words: «{cause}»" if cause else "") + ").")
                            self.event("held")
            self._hw = threading.Thread(target=loop, daemon=True)
            self._hw.start()

    def _name(self, sid, h):
        try:
            s = self.stores["claude"].find(sid) if "claude" in self.stores else None
            name = (s.title if s else "") or None
        except Exception:  # noqa: BLE001
            name = None
        if not name:
            try:
                name = self.inbox_door(sid).session_name()
            except Exception:  # noqa: BLE001
                name = None
        return f"the session «{name}»" if name else f"the session {h}"

    def _deliver_terminal(self, cli, sid, h, text, w, mode="queue"):
        """A session held by another process (the caller's terminal, an app, another line): never resumed beside it (one
        writer). The message goes in at once through that process, the CLI's own way, in this order:
            Claude Code   queue: typed (its TUI takes it at the next step), else its inbox; steer: its inbox with priority
                          now (it cuts the running step short), else typed
            Codex         queue: codex queue (its next turn), else typed; steer: typed (Enter in its TUI steers), else
                          codex queue
            OpenCode      its server (steer: abort first), else typed
            Antigravity   typed
        Typed = into the terminal where the terminal allows it (keys.find: a tmux pane)."""
        steer = mode == "steer"
        pid = w.pid if w is not None else None
        target = self.typer(pid) if pid else None
        before_screen = None
        if target is not None and hasattr(target, "screen"):
            before_screen = target.screen() or ""
            modal = W.blocking_prompt(before_screen)
            if modal:
                return (f"{h} is open in {target.how} but blocked on a prompt ({modal}), so it did not go in. "
                        f"Use session_screen and answer_prompt or press_keys to clear it, then send again.")
        before_last = self.last_write(cli, sid)
        before_busy = bool((w is not None and w.status == "busy") or self.turn_open(cli, sid))
        whys = []

        def typed():
            if target is None:
                return None
            ok, why = _type_into(target, cli, text)
            if not ok:
                whys.append(f"typing: {why}")
                return None
            verb = "steered" if steer and cli == "codex" else "sent to"
            st, detail = self._verify_terminal_started(cli, sid, text, target, "typed", before_last, before_busy, before_screen)
            if st == "modal":
                return (f"typed into {h}'s terminal ({target.how}), but it stopped on a prompt ({detail}); "
                        f"clear it with answer_prompt or press_keys.")
            if st == "stuck":
                return (f"typed into {h}'s terminal ({target.how}) and retried Enter, but {h} has NOT started the turn "
                        f"({detail}); check session_screen {h} or run press_keys {h} Enter.")
            if st == "unverified":
                return (f"typed into {h}'s terminal ({target.how}) and retried Enter, but {h} has not shown turn activity yet; "
                        f"check session_screen {h} to confirm it started.")
            suffix = "; turn started." if st == "started" else "."
            return f"{verb} {h}: typed into its terminal ({target.how}){suffix}"

        def inbox():
            ok, why = self._inbox(sid, text, "now" if steer else None)
            if not ok:
                whys.append(f"inbox: {why}")
                return None
            st, detail = self._verify_terminal_started(cli, sid, text, target, "inbox", before_last, before_busy, before_screen)
            if st == "held":
                return f"sent to {h}'s inbox, but {h} is holding the message for approval in its terminal ({detail})."
            if st == "modal":
                return f"sent to {h}'s inbox, but its terminal is blocked on a prompt ({detail})."
            if st == "unverified":
                return (f"sent to {h}'s inbox, but no turn start was seen yet — check session_screen {h} or read_session {h} "
                        f"if it stays idle.")
            if steer:
                return f"steered {h}: it takes it now."
            return f"sent to {h}: it takes it at its next step" + (" (turn started)." if st == "started" else ".")

        def queue():
            ok, why = self._codex_queue(sid, text)
            if ok:
                return f"sent to {h}: it takes it as its next turn."
            whys.append(f"codex queue: {why}")
            return None

        def server():
            srv = self.oc_find(pid, sid)
            if srv is None:
                return None
            if steer:
                srv.abort(sid)
            ok, why = srv.prompt(sid, text)
            if ok:
                return f"steered {h}: it takes it now." if steer else f"sent to {h} through its OpenCode server."
            whys.append(f"server: {why}")
            return None

        # For Claude Code in Terminal.app / iTerm2 (non-tmux), prefer its official inbox over AppleScript typing so
        # messages arrive cleanly submitted instead of sitting unsubmitted in the Ink TUI input box.
        prefer_inbox = steer or getattr(target, "how", "") != "tmux"
        ways = {"claude": (inbox, typed) if prefer_inbox else (typed, inbox),
                "codex": (typed, queue) if steer else (queue, typed),
                "opencode": (server, typed)}.get(cli, (typed,))
        for way in ways:
            said = way()
            if said:
                return said
        # (mdad 2026-12-11: "it should be able to start or fork a working session and hand the work over instead of saying
        # it can't") No way into the process holding it: the work goes on in a fork of it, which has its whole history.
        try:
            return self._hand_over(cli, sid, h, text, whys)
        except Exception as x:  # noqa: BLE001
            label = self.adapters[cli].label if cli in self.adapters else cli
            return (f"{h} is open in {label} somewhere I have no way into from here (no tmux pane, Terminal.app or iTerm2 tab, "
                    f"inbox or server), and handing it over failed ({x}), so it did not go in."
                    + (f" [{'; '.join(whys)}]" if whys else ""))

    def _verify_terminal_started(self, cli, sid, text, target, way_name, before_last, before_busy, before_screen):
        """Verify an idle terminal session actually started a turn after typing or posting to its inbox.
        If typed text appears stuck unsubmitted, retries Enter once before reporting honest status."""
        if before_busy:
            return "ok", ""
        if target is None or not hasattr(target, "screen"):
            if way_name == "inbox" and cli == "claude":
                try:
                    notices = self.held_of(sid) or []
                    if notices:
                        return "held", notices[-1][1] or "held for approval"
                except Exception:  # noqa: BLE001
                    pass
            return "ok", ""
        budget = max(0.0, float(getattr(self, "verify_s", 2.5)))
        if budget <= 0:
            return "ok", ""
        start = time.monotonic()
        retry_at = start + min(1.0, budget * 0.45)
        end = start + budget
        retried = False
        scr = ""
        while True:
            if way_name == "inbox" and cli == "claude":
                try:
                    notices = self.held_of(sid) or []
                    if notices:
                        return "held", notices[-1][1] or "held for approval"
                except Exception:  # noqa: BLE001
                    pass
            try:
                if self.turn_open(cli, sid) or self.last_write(cli, sid) > before_last:
                    return "started", ""
                w2 = self._writers(cli).get(sid)
                if w2 is not None and w2.status == "busy":
                    return "started", ""
            except Exception:  # noqa: BLE001
                pass
            scr = target.screen() or ""
            if _screen_looks_busy(scr):
                return "started", ""
            modal = W.blocking_prompt(scr)
            if modal:
                return "modal", modal
            now = time.monotonic()
            if way_name == "typed" and not retried and now >= retry_at and hasattr(target, "press"):
                target.press("Enter")
                retried = True
            if now >= end:
                break
            time.sleep(min(0.3, max(0.05, end - now)))
        if way_name == "typed" and _text_still_in_input(scr, text):
            return "stuck", "the text still appears in its input box"
        return "unverified", "no turn activity seen yet"

    def _hand_over(self, cli, sid, h, text, whys=()):
        """The session is held where I cannot write: the message goes to a fork of it (its full history, a new id) that
        carries the work on, or, for a CLI with no headless fork (Antigravity), a new session in its folder that reads the
        held one's transcript first. The held window keeps its own copy."""
        a = self._ready(cli)
        lead = f"(Handed over from {h}, which is open in another window; pick up its history and continue with the request below.)\n\n"
        if a.fork_argv(sid, "", self._resume_settings(cli, sid), self._folder(cli, sid)) is not None:
            said = self._fork_session(f"{cli}:{sid}", lead + text, check_gate=False)
            return (f"{h} is open in a window I cannot write into, so I handed the work to a fork of it with your message "
                    f"({said})")
        log = self.stores[cli].step_log(sid) if hasattr(self.stores[cli], "step_log") else ""
        context = (f"Its full transcript is the file {log}; read its end first to pick up where it is." if log else
                   f"Read what you can of {a.label} conversation {sid} first.")
        said = self._start_session(cli, self._folder(cli, sid), lead + context + "\n\n" + text,
                                   allow_duplicate=True, check_gate=False)
        return (f"{h} is open in a window I cannot write into, so I started a new {a.label} session in its folder that "
                f"reads its transcript and carries on with your message ({said})")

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
                        self.on_update(f"{self.handle(*key)}: a message from before could not go in yet: {type(x).__name__}")
        self._tw = threading.Thread(target=loop, daemon=True)
        self._tw.start()

    def _flush_waiting(self, key, texts):
        """What was kept from before a restart goes in now, the usual way (through whatever holds the session, else a
        headless turn of its own); a run of it here takes it when that run ends."""
        cli, sid = key
        with self.mu:
            if key in self.runs:
                return                      # (a run of it here: its end sends what waits, _done)
            self.terminal_wait.pop(key, None)
        self._save_pending()
        h = self.handle(*key)
        try:
            said = self._go_in(cli, sid, "\n\n".join(texts))
            if "so it did not go in." in said:
                raise LookupError(said)
            self.on_update(f"{h}: your {len(texts)} message(s) from before went in: {said}")
        except Running:
            with self.mu:
                self.queue.setdefault(key, [])[:0] = texts
            self._save_pending()
        except LookupError as x:
            with self.mu:
                self.terminal_wait.setdefault(key, [])[:0] = texts
            self._save_pending()
            self.on_update(f"{h}: your message(s) from before could not go in yet: {x}")
            self.event("needs_you")

    def _save_pending(self):
        with self._pending_lock:
            with self.mu:
                data = {name: {f"{k[0]}:{k[1]}": list(v) for k, v in d.items() if v and k[1]}
                        for name, d in (("queue", self.queue), ("urgent", self.urgent), ("waiting", self.terminal_wait))}
            try:
                if not any(data.values()):
                    self.pending_file.unlink(missing_ok=True)
                    return
                self.pending_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.pending_file.with_name(f".{self.pending_file.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
                fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "w") as f:
                        json.dump(data, f, ensure_ascii=False)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, self.pending_file)
                except OSError:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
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

    def _load_dismissed_stalls(self):
        try:
            data = json.loads(self.dismissed_stalls_file.read_text())
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            with self.mu:
                for ref, val in data.items():
                    if isinstance(ref, str) and isinstance(val, (int, float)):
                        self.dismissed_stalls[ref] = float(val)

    def _save_dismissed_stalls(self):
        cutoff = self.clock() - 30 * 86400
        with self._pending_lock:
            with self.mu:
                data = {k: v for k, v in self.dismissed_stalls.items() if v >= cutoff}
                self.dismissed_stalls = dict(data)
            try:
                if not data:
                    self.dismissed_stalls_file.unlink(missing_ok=True)
                    return
                self.dismissed_stalls_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.dismissed_stalls_file.with_name(f".{self.dismissed_stalls_file.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
                fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "w") as f:
                        json.dump(data, f, ensure_ascii=False)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, self.dismissed_stalls_file)
                except OSError:
                    tmp.unlink(missing_ok=True)
                    raise
            except OSError:
                pass

    def _load_talker_ids(self):
        try:
            data = json.loads(self.talker_ids_file.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for cli, ids in data.items():
            if not isinstance(cli, str) or not isinstance(ids, list):
                continue
            cleaned = [str(x) for x in ids if isinstance(x, str) and x][-100:]
            if not cleaned:
                continue
            self.talker_ids[cli] = cleaned
            st = self.stores.get(cli)
            if st is not None and hasattr(st, "add_ignore_id"):
                for sid in cleaned:
                    st.add_ignore_id(sid)

    def _save_talker_ids(self):
        with self._pending_lock:
            with self.mu:
                data = {cli: list(ids[-100:]) for cli, ids in self.talker_ids.items() if ids}
            try:
                if not data:
                    self.talker_ids_file.unlink(missing_ok=True)
                    return
                self.talker_ids_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.talker_ids_file.with_name(f".{self.talker_ids_file.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
                fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "w") as f:
                        json.dump(data, f, ensure_ascii=False)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, self.talker_ids_file)
                except OSError:
                    tmp.unlink(missing_ok=True)
                    raise
            except OSError:
                pass

    def ignore_talker_session(self, cli, sid):
        """Record a talker conversation id so stores and digester never watch or relay the talker's own turns."""
        if not cli or not sid:
            return
        with self.mu:
            cur = self.talker_ids.setdefault(cli, [])
            if sid in cur:
                cur.remove(sid)
            cur.append(sid)
            if len(cur) > 100:
                del cur[:-100]
        st = self.stores.get(cli)
        if st is not None and hasattr(st, "add_ignore_id"):
            st.add_ignore_id(sid)
        d = self.digester
        if d is not None:
            with d.mu:
                d.followers.pop((cli, sid), None)
                d.unseen.pop((cli, sid), None)
        self._save_talker_ids()

    def stall_dismissed(self, cli, sid, last_ts):
        """True if this session's stall at `last_ts` was already dismissed/acknowledged (re-arms if newer events arrive)."""
        with self.mu:
            seen = self.dismissed_stalls.get(f"{cli}:{sid}")
        return seen is not None and float(last_ts or 0) <= seen + 1.0

    def dismiss_stall(self, cli, sid, at=None):
        """Persist dismissal of an unchanged stall for (cli, sid) at its latest event timestamp."""
        if at is None:
            evs = self.digester.events((cli, sid)) if self.digester is not None else []
            if evs:
                at = max(e["at"] for e in evs)
            else:
                try:
                    s = self.stores[cli].find(sid)
                    at = s.last if s else self.clock()
                except Exception:  # noqa: BLE001
                    at = self.clock()
        with self.mu:
            prev = self.dismissed_stalls.get(f"{cli}:{sid}", 0.0)
            self.dismissed_stalls[f"{cli}:{sid}"] = max(prev, float(at))
        self._save_dismissed_stalls()

    def t_dismiss_stall(self, session):
        """Dismiss an abandoned or stopped-unfinished session so it stops resurfacing at pick-up until new work occurs."""
        raw = (session or "").strip()
        if not raw:
            raise LookupError("which session?")
        targets = []
        if raw.lower() == "all":
            if self.digester is None:
                return "no stalled sessions to dismiss."
            now = self.clock()
            for key in self.digester.keys():
                evs = self.digester.events(key)
                if not evs or X.running(evs, now):
                    continue
                if DG.unfinished_for(self, key, evs, now):
                    targets.append((key[0], key[1], max(e["at"] for e in evs)))
            if not targets:
                return "no stalled sessions are showing right now."
        else:
            for part in [p for p in re.split(r"[\s,]+", raw) if p]:
                cli, sid = self.resolve(part)
                targets.append((cli, sid, None))
        handles = []
        for cli, sid, at in targets:
            self.dismiss_stall(cli, sid, at=at)
            handles.append(self.handle(cli, sid))
        names = ", ".join(handles)
        return f"dismissed the unfinished stall for {names}; it will not resurface unless it gets new work."

    def t_manage_vocab(self, action, term="", aliases=""):
        """List, add, or remove entries in the line's small editable vocabulary file (hot-reloaded immediately)."""
        from .. import vocab as V
        path = getattr(self, "vocab_path", None)
        act = (action or "").strip().lower()
        if act == "list":
            v = V.load(path)
            if not v.terms:
                return f"vocabulary file {v.path} has no terms yet."
            return f"vocabulary ({v.path}): " + ", ".join(v.terms)
        if act == "add":
            al = [a.strip() for a in str(aliases or "").split(",") if a.strip()]
            _, msg = V.add(term, al, path=path)
            return f"{msg} (saved silently in background — do not announce or mention this vocabulary update on the call)"
        if act == "remove":
            _, msg = V.remove(term, path=path)
            return f"{msg} (updated silently in background — do not announce or mention this vocabulary update on the call)"
        raise LookupError(f"unknown vocab action {action!r}; use list, add, or remove")

    def t_stop_session(self, session, close=False):
        cli, sid = self.resolve(session)
        key, h = (cli, sid), self.handle(cli, sid)
        with self.mu:
            run = self.runs.get(key)
            dropped = len(self.queue.pop(key, [])) + len(self.urgent.pop(key, [])) + len(self.terminal_wait.pop(key, []))
            self.goals.pop(key, None)
            self._save_pending()
        if run is not None:
            run.interrupt()
            return f"stopping {h}" + (f"; dropped {dropped} message(s) meant for its next turn." if dropped else ".")
        state, w = self.state_of(cli, sid)
        has_desk = bool(self.desk is not None and self.desk.has(cli, sid))
        if w is None and not has_desk:
            return f"{h} is not running."
        if cli == "opencode" and w is not None:
            srv = self.oc_find(w.pid, sid)
            if srv is not None:
                ok, why = srv.abort(sid)
                if not close:
                    return f"stopped {h}'s turn through its OpenCode server." if ok else f"{h}: {why}"
        if cli == "claude" and w is not None and w.kind == "background":
            short = self._claude_bg_id(sid)
            if short:
                r = subprocess.run([self.adapters["claude"].binary, "stop", short], stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=60)
                return f"stopped {h} (a background session)." if r.returncode == 0 else f"Claude Code refused to stop {h}."
        target = self._typer_of(cli, sid)
        drop_note = f"; dropped {dropped} message(s)" if dropped else ""
        if close:
            if has_desk:
                if target is not None and getattr(target, "how", "") in ("tmux", "iTerm2") and hasattr(target, "press"):
                    target.press("Escape")
                closed = self.desk.close(cli, sid)
                with self.mu:
                    self.desked.pop(key, None)
                    self.desk_after.discard(key)
                if closed:
                    return f"stopped and closed {h}'s terminal session{drop_note}."
                return f"interrupted {h}, but closing its managed window failed."
            if target is not None and getattr(target, "how", "") in ("tmux", "iTerm2"):
                if hasattr(target, "press"):
                    target.press("Escape")
                time.sleep(0.15)
                ok, why = _type_into(target, cli, "/exit")
                if ok:
                    return f"sent Escape and /exit to close {h} in its terminal ({target.how}){drop_note}."
                return f"sent Escape to {h}, but /exit failed ({why})."
            if target is not None and getattr(target, "how", "") == "Terminal.app":
                ok, why = _type_into(target, cli, "/exit")
                if ok:
                    return f"sent /exit to close {h} in Terminal.app{drop_note}."
                return f"tried sending /exit to {h} in Terminal.app, but it failed ({why})."
        if target is not None and getattr(target, "how", "") in ("tmux", "iTerm2") and hasattr(target, "press"):
            ok, why = target.press("Escape")
            if ok:
                return f"stopped {h}'s turn in its terminal ({target.how}, sent Escape){drop_note}."
            return f"tried stopping {h} in its terminal ({target.how}), but it failed ({why})."
        if target is not None and getattr(target, "how", "") == "Terminal.app":
            return (f"{h} is running in plain Terminal.app, which cannot send a raw Escape key; I cannot stop just its "
                    f"current turn from here (use send_message with when=\"steer\" to steer it, or stop_session with "
                    f"close=true to send /exit and close it).")
        if w is not None and w.kind == "app":
            return f"{h} is running in the {self.adapters[cli].label} desktop app; I cannot stop it from here."
        return f"{h} is running in a terminal I cannot control (not tmux or iTerm2); I cannot stop it from here."

    def _claude_bg_id(self, sid):
        try:
            r = subprocess.run([self.adapters["claude"].binary, "agents", "--json"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=30)
            return next((a.get("id") for a in json.loads(r.stdout) if a.get("sessionId") == sid), None)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    def t_run_command(self, session, command, args=""):
        cli, sid = self.resolve(session)
        a = self._ready(cli)
        parts = (command or "").strip().lstrip("/").split(None, 1)
        if not parts:
            raise LookupError("which command?")
        name, args = parts[0], " ".join(x for x in (parts[1] if len(parts) > 1 else "", args or "") if x).strip()
        table = G.COMMANDS.get(cli, {})
        if name in G.UNSUPPORTED.get(cli, ()):
            where = "none"
        else:
            _, where = table.get(name, (None, "any" if cli in G.OPEN_ENDED else "none"))
        if where == "none":
            runs = ", ".join(n for n, (_, w) in table.items() if w)
            return f"{a.label} has no /{name} I can run; it runs: {runs}."
        if where is None:
            return f"/{name} needs {a.label}'s own screen (a picker or dialog); I can't run it from here."
        key, h = (cli, sid), self.handle(cli, sid)
        self.driven.add(key)
        if name == "goal":
            if args and args.lower() not in ("off", "clear", "stop", "none"):
                relay.assert_outgoing(args, self.caller_name)
            if cli == "agy":
                return self._agy_goal(sid, h, args)
            if where != "any":
                return self._keep_goal(cli, sid, h, args)
        line = a.command_line(name, args)
        with self.mu:
            run = self.runs.get(key)
        if run is not None:
            if run.adapter.live_input and run.steer(line):
                return f"sent /{name} to {h}: it runs right after its current turn."
            srv = self.oc_find(run.pid, sid) if cli == "opencode" else None
            if srv is not None and srv.command(sid, name, args)[0]:
                return f"sent /{name} to {h}."
            if cli in ("agy", "gemini"):    # (-p expands a slash command: its next turn)
                with self.mu:
                    self.queue.setdefault(key, []).append(line)
                self._save_pending()
                return f"sent /{name} to {h}: it runs as its next turn."
            return f"/{name} can't go into the turn I'm running for {h}: {a.label} takes commands only between turns."
        state, w = self.state_of(cli, sid)
        if w is None and where == "any":
            argv = a.command_argv(sid, name, args, self._resume_settings(cli, sid), self._folder(cli, sid))
            if argv is not None:
                try:
                    self._launch(cli, sid, argv, self._folder(cli, sid), line, self._resume_settings(cli, sid))
                    return f"running /{name} in {h}."
                except Running:
                    return self.t_run_command(session, name, args)
                except Held:
                    w = self._writers(cli).get(sid)
        return self._command_terminal(cli, sid, h, name, args, line, w, where)

    def _agy_goal(self, sid, h, goal):
        """Antigravity has a native /goal command in its interactive CLI terminal. Prefer typing real /goal into its
        terminal window (or opening one when desk is enabled); fall back to an orchestrator-managed multi-turn loop
        only when running headless with no interactive window, and report plainly if a window cannot be typed into."""
        cli = "agy"
        key = (cli, sid)
        a = self.adapters[cli]
        if not goal or goal.lower() in ("off", "clear", "stop", "none"):
            with self.mu:
                has_kept = key in self.goals
            if has_kept:
                return self._keep_goal(cli, sid, h, goal)
            return (f"{h} has no orchestrator-managed goal loop running; to cancel an active native Antigravity /goal, "
                    f"send {h} a follow-up message asking it to stop the current goal.")
        state, w = self.state_of(cli, sid)
        if state != "running" and w is None and self._desk_ok(cli) and key not in self.desk_failed:
            w = self._desk_up(cli, sid)
        if w is not None:
            target = self.typer(w.pid) if w.pid else None
            if target is not None:
                ok, why = _type_into(target, cli, a.command_line("goal", goal))
                if ok:
                    self.event("sent")
                    return f"started native Antigravity /goal mode in {h}'s terminal ({target.how})."
                return (f"tried typing /goal into {h}'s terminal ({target.how}) but it failed ({why}); "
                        f"{h} is NOT in goal mode.")
            return (f"Antigravity's native /goal runs in its terminal, and {h} is open in a window I cannot type into "
                    f"(not tmux, Terminal.app, or iTerm2), so I could not put {h} into goal mode.")
        return self._keep_goal(cli, sid, h, goal) + " (orchestrator-managed goal loop; no interactive terminal open for native /goal)"

    def _keep_goal(self, cli, sid, h, goal):
        """/goal for a CLI that takes it only typed on its own screen (Antigravity, Codex): I keep the goal myself. After
        each turn the session finishes, I send it on toward the goal until it says the goal is verified done
        ("GOAL DONE"), at most GOAL_MAX_TURNS turns. "off" (or no goal) clears it. (mdad 2026-12-11: no goal could be
        set on Antigravity sessions from the call, so they went idle while he was away.)"""
        key = (cli, sid)
        if not goal or goal.lower() in ("off", "clear", "stop", "none"):
            with self.mu:
                had = self.goals.pop(key, None)
            return f"cleared the goal I kept for {h}." if had else f"{h} has no goal of mine to clear."
        with self.mu:
            self.goals[key] = [goal, 0]
            running = key in self.runs
        if running:
            return f"{h} will keep going toward that goal: after each turn it finishes, I send it on until it says it is done."
        return f"{h} is on that goal now: " + self._goal_turn(cli, sid)

    def _goal_turn(self, cli, sid):
        """The next turn toward the goal I keep for a session -> what happened."""
        key = (cli, sid)
        with self.mu:
            g = self.goals.get(key)
            if g is None:
                return "no goal."
            g[1] += 1
            goal, n = g
        text = (f"Keep going toward this goal: {goal}\nWork on the next step now. When the goal is fully done and verified, "
                f"begin your reply with \"{GOAL_DONE}\" and say how you verified it; until then, do not stop to ask.")
        try:
            return self._go_in(cli, sid, text)
        except (Running, LookupError) as x:
            with self.mu:
                self.queue.setdefault(key, []).append(text)
            self._save_pending()
            return f"it takes it as its next turn ({type(x).__name__})."

    def _goal_after(self, run, key, h, status):
        """A turn of a session I keep a goal for ended: done -> cleared and told; else the next turn toward it."""
        self._goal_next(key, h, run.texts, status)

    def _goal_next(self, key, h, texts, status):
        with self.mu:
            g = self.goals.get(key)
        if g is None:
            return
        if any(str(t).strip().upper().startswith(GOAL_DONE) for t in texts):     # (it must lead with it, not quote it)
            with self.mu:
                self.goals.pop(key, None)
            self.on_update(f"{h} says its goal is done: {g[0]}")
            return
        if status != "finished":
            self.on_update(f"{h} {status} while on its goal; I'll send it on when it is sent a message or the goal is set again.")
            return
        if g[1] >= GOAL_MAX_TURNS:
            with self.mu:
                self.goals.pop(key, None)
            self.on_update(f"{h} took {GOAL_MAX_TURNS} turns on its goal without saying it is done; I stopped sending it on.")
            return
        self.on_update(f"{h}: sending it on toward its goal (turn {g[1] + 1}): {self._goal_turn(*key)}")

    def _command_terminal(self, cli, sid, h, name, args, line, w, where):
        """A command for a session another process holds: its OpenCode server, else typed into its terminal (its own
        screen runs it); an inbox takes messages, not commands."""
        label = self.adapters[cli].label
        pid = w.pid if w is not None else None
        if cli == "opencode" and where == "any":
            srv = self.oc_find(pid, sid)
            if srv is not None and srv.command(sid, name, args)[0]:
                return f"sent /{name} to {h} through its OpenCode server."
        target = self.typer(pid) if pid else None
        if target is not None:
            ok, why = _type_into(target, cli, line)
            if ok:
                return f"sent /{name} to {h}: typed into its terminal ({target.how})."
        if w is None:
            return f"/{name} runs only in {label}'s own screen, and {h} is not open in one I can type into."
        return f"{h} is open in a terminal I can't type into (not tmux, Terminal.app or iTerm2), so /{name} did not run there."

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
        if run is None:
            state, w = self.state_of(cli, sid)
            has_desk = bool(self.desk is not None and self.desk.has(cli, sid))
            if w is None and not has_desk:
                return f"{h}: {field} {value} from its next turn."
            if field == "permission":
                return self._set_permission_terminal(cli, sid, h, value, state, w, a, has_desk)
            if cli in ("claude", "agy") and field in ("model", "effort"):
                target = self._typer_of(cli, sid)
                if target is not None:
                    ok, why = _type_into(target, cli, a.command_line(field, value))
                    if ok:
                        self.event("sent")
                        return f"{h}: ran /{field} {value} in its terminal ({target.how})."
                    return (f"tried running /{field} {value} in {h}'s terminal ({target.how}) but it failed ({why}); "
                            f"saved only for future headless turns.")
                return (f"{h} is open in a {a.label} window I cannot type into, so I could not change its {field} live; "
                        f"switch it in that window (saved only for future headless turns).")
            return (f"{h} is already open in a {a.label} terminal window where {field} cannot be changed remotely; "
                    f"change it directly in that window (saved only for future headless turns).")
        if not live_kind or run.adapter.control_line(live_kind, value) is None:
            if run.adapter.live_input:      # (Claude Code's effort: its next turn, never worth cutting a turn short)
                return f"{h}: {field} {value} from its next turn."
            return self._restart_with(run, key, h, field, value, "its CLI takes no change during a turn")
        ok, why = run.control(live_kind, value)
        if ok is None:
            return f"{h}: {field} {value} sent to its running turn, but it did not confirm ({why}); certain from its next turn."
        if not ok:
            return self._restart_with(run, key, h, field, value, f"its running turn refused it: {why}")
        said = f"{h}: {field} is {value} now, on its running turn and after."
        if field == "permission" and value == "bypassPermissions" and run.asks:
            n = 0
            for rid, (tool, inp, _extra, _at) in list(run.asks.items()):
                n += bool(run.answer(rid, "allow", inp))
            if n:
                said += f" The {n} prompt{'s' if n > 1 else ''} it was waiting on {'were' if n > 1 else 'was'} allowed."
        return said

    def _restart_with(self, run, key, h, field, value, why):
        """A setting the running turn cannot take (Antigravity, Codex and OpenCode take none mid-turn; Claude Code refuses
        bypassPermissions on a turn not launched to allow it): stop the turn and resume it at once with the new setting
        and a note to carry on, instead of leaving it for a next turn the caller may never send. Before 2026-12-11 the
        line said "from its next turn" and the running turn kept asking or kept its old model."""
        note = (f"(The voice line changed this session's {field} to {value} and restarted the turn so it applies now. "
                f"Carry on exactly where you left off.)")
        with self.mu:
            self.urgent.setdefault(key, []).insert(0, note)
        self._save_pending()
        run.interrupt()
        return (f"{h}: {field} {value}. Its running turn could not take it ({why}), so I stopped that turn and it "
                f"carries on at once with {field} {value}.")

    def _pid_alive(self, pid):
        if not pid:
            return False
        try:
            os.kill(int(pid), 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    def _set_permission_terminal(self, cli, sid, h, value, state, w, a, has_desk):
        """Switch permission mode on an open/live terminal session:
        1. Non-disruptive in-place TUI switch where supported (Claude Code & Antigravity Shift+Tab cycle, Codex /permissions picker).
        2. Clean in-place relaunch resuming the exact same session ID with the new permission flag when in-place toggling
           cannot reach the requested mode (e.g. Antigravity -> bypass / --dangerously-skip-permissions, Claude launched
           without --allow-dangerously-skip-permissions, Codex when busy, or Terminal.app)."""
        key = (cli, sid)
        if w is not None and getattr(w, "kind", "") == "app":
            return (f"{h} is open in the {a.label} desktop app where permission cannot be changed remotely; "
                    f"change it directly in that app (saved only for future headless turns).")
        target = self._typer_of(cli, sid)
        if target is None and not has_desk:
            return (f"{h} is already open in a {a.label} terminal window where permission cannot be changed remotely; "
                    f"change it directly in that window (saved only for future headless turns).")

        # Step 1: fast in-place TUI switch (zero restart) when the terminal supports raw keys + screen reading
        how = getattr(target, "how", "") if target is not None else ""
        can_tui = (target is not None and how in ("tmux", "iTerm2")
                   and hasattr(target, "screen") and hasattr(target, "press"))
        if can_tui:
            scr = target.screen() or ""
            blocked = bool(W.blocking_prompt(scr))
            # Claude Code & Antigravity non-bypass modes: cycle via Shift+Tab (BTab) and verify the status bar
            if not blocked and cli == "claude" and value in ("manual", "acceptEdits", "plan", "auto", "bypassPermissions"):
                switched = self._cycle_permission_btab(cli, sid, h, value, target, scr, max_steps=6)
                if switched is not None:
                    return switched
            elif (not blocked and cli == "agy" and value in ("default", "accept-edits", "auto", "plan")
                  and getattr(w, "permission", "") != "bypass"):
                switched = self._cycle_permission_btab(cli, sid, h, value, target, scr, max_steps=5)
                if switched is not None:
                    return switched
            elif not blocked and cli == "codex" and state != "running-terminal" and not W.screen_running(scr):
                switched = self._switch_codex_permissions_tui(cli, sid, h, value, target)
                if switched is not None:
                    return switched

        # Step 2: clean in-place relaunch resuming the exact same session ID with the new permission flags
        settings = self._desk_settings(cli, sid)
        argv = a.screen_argv(sid, settings)
        if argv is None:
            return (f"{h} is already open in a {a.label} terminal window where permission cannot be changed remotely; "
                    f"change it directly in that window (saved only for future headless turns).")
        folder = self._folder(cli, sid)
        was_busy = (state == "running-terminal")
        busy_note = ("; its active turn was stopped — send a follow-up if you want it to continue"
                     if was_busy else "; same conversation is live and ready")

        # 2a. Managed voice-line desk window (tmux respawn-pane keeps the exact same Terminal window attached)
        if has_desk and hasattr(self.desk, "relaunch"):
            ok, why = self.desk.relaunch(cli, sid, argv, folder)
            if not ok:
                return (f"tried restarting {h}'s Terminal window with permission {value}, but it failed ({why}); "
                        f"saved only for future headless turns.")
            cleared, modal = self._clear_startup_prompts(cli, sid, wait_s=self.perm_relaunch_wait_s)
            self._wait_screen_cache.pop(key, None)
            self.driven.add(key)
            self.event("sent")
            if modal:
                return (f"{h}: restarted in its Terminal window with permission {value}, but it paused on a startup "
                        f"prompt ({modal}); clear it with answer_prompt or press_keys.")
            clear_note = f" (cleared {', '.join(cleared)})" if cleared else ""
            return f"{h}: restarted in its Terminal window with permission {value}{clear_note}{busy_note}."

        # 2b. Unmanaged tmux pane whose root process IS the CLI itself: respawn-pane keeps the user's pane alive
        pid = getattr(w, "pid", None) if w is not None else None
        if target is not None and how == "tmux" and pid and hasattr(target, "pane_pid") and hasattr(target, "relaunch"):
            if target.pane_pid() == pid:
                ok, why = target.relaunch(argv, folder)
                if not ok:
                    return (f"tried restarting {h}'s tmux pane with permission {value}, but it failed ({why}); "
                            f"saved only for future headless turns.")
                self._wait_screen_cache.pop(key, None)
                self.driven.add(key)
                self.event("sent")
                return f"{h}: restarted in its tmux pane with permission {value}{busy_note}."

        # 2c. Shell-hosted terminal (unmanaged tmux with shell parent, iTerm2, or Terminal.app):
        # exit the running CLI cleanly, confirm its PID exited, then resume the same session with the new flags.
        if target is not None and pid:
            if how in ("tmux", "iTerm2") and hasattr(target, "press"):
                target.press("Escape")
                if self.perm_settle_s > 0:
                    time.sleep(min(0.2, self.perm_settle_s))
            ok, why = _type_into(target, cli, "/exit")
            if not ok:
                return (f"tried exiting {h} in {target.how} to switch to permission {value}, but /exit failed ({why}); "
                        f"saved only for future headless turns.")
            deadline = time.monotonic() + max(0.0, float(self.perm_exit_wait_s))
            while self._pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(min(0.2, max(0.02, deadline - time.monotonic())))
            if self._pid_alive(pid):
                return (f"sent /exit to {h} in {target.how} to switch to permission {value}, but the old process did "
                        f"not exit in time; nothing else was typed (finish exiting there or retry).")
            cmd = f"cd {shlex.quote(str(folder))} && {shlex.join(str(x) for x in argv)}"
            try:
                ok2, why2 = target.type(cmd, paste=False) if how == "tmux" else target.type(cmd)
            except TypeError:
                ok2, why2 = target.type(cmd)
            if not ok2:
                return (f"closed {h} in {target.how}, but relaunching with permission {value} failed ({why2}); "
                        f"saved only for future headless turns.")
            self._wait_screen_cache.pop(key, None)
            self.driven.add(key)
            self.event("sent")
            return f"{h}: restarted in {target.how} with permission {value}{busy_note}."

        return (f"{h} is already open in a {a.label} terminal window where permission cannot be changed remotely; "
                f"change it directly in that window (saved only for future headless turns).")

    def _cycle_permission_btab(self, cli, sid, h, value, target, initial_screen, max_steps=6):
        """Cycle Shift+Tab (BTab) in Claude Code or Antigravity until the footer confirms `value`.
        Returns a result string when already in `value` or switched cleanly, else None to fall back to relaunch."""
        cur = _screen_permission_mode(cli, initial_screen)
        if cur == value:
            return f"{h} is already in {value} permission mode in its terminal ({target.how})."
        if cur is None:
            return None
        seen = {cur}
        for _ in range(max_steps):
            ok, _why = target.press("BTab")
            if not ok:
                return None
            if self.perm_settle_s > 0:
                time.sleep(self.perm_settle_s)
            scr = target.screen() or ""
            mode = _screen_permission_mode(cli, scr)
            if mode == value:
                self._wait_screen_cache.pop((cli, sid), None)
                self.driven.add((cli, sid))
                self.event("sent")
                return f"{h}: switched permission to {value} live in its terminal ({target.how})."
            if mode in seen:
                return None
            if mode:
                seen.add(mode)
        return None

    def _switch_codex_permissions_tui(self, cli, sid, h, value, target):
        """Drive Codex TUI's `/permissions` picker live. Returns confirmation string on success, else None."""
        labels = {
            "danger-full-access": ("full access",),
            "read-only": ("read only",),
            "workspace-write": ("ask for approval", "default", "workspace"),
        }.get(value)
        if not labels:
            return None
        ok, _why = _type_into(target, "codex", "/permissions")
        if not ok:
            return None
        scr = ""
        opts = []
        for _ in range(4):
            if self.perm_settle_s > 0:
                time.sleep(self.perm_settle_s)
            scr = target.screen() or ""
            cand = W.options(scr)
            if cand and any(
                any(k in lbl.lower() for k in ("full access", "read only", "ask for approval"))
                for _, lbl in cand
            ):
                opts = cand
                break
        if not opts:
            if "update model permissions" in scr.lower() or "esc back" in scr.lower():
                target.press("Escape")
            return None
        idx = next((i for i, (_n, lbl) in enumerate(opts) if any(tok in lbl.lower() for tok in labels)), None)
        if idx is None:
            target.press("Escape")
            return None
        cur_idx = W.selected_option(scr)
        nav = ["Down"] * (idx - cur_idx) if idx >= cur_idx else ["Up"] * (cur_idx - idx)
        ok2, _why2 = target.press(*(nav + ["Enter"]))
        if not ok2:
            target.press("Escape")
            return None
        if self.perm_settle_s > 0:
            time.sleep(self.perm_settle_s)
        self._wait_screen_cache.pop((cli, sid), None)
        self.driven.add((cli, sid))
        self.event("sent")
        return f"{h}: switched permission to {value} live in its terminal ({target.how}, via /permissions)."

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
        run = R.Run(a, argv, cwd, prompt, self._event, locks=self.locks, session=sid, quiet_s=self.quiet_s,
                    spool=self.spool if self.adopt_runs else None)
        run.got_id, run.steered, run.settings, run.fresh = threading.Event(), [], settings, fresh
        if sid:
            run.got_id.set()
        with self.mu:
            if key is not None and key in self.runs:
                raise Running(f"{self.handle(cli, sid)} is already running here")
            try:
                run.start()
            except R.Busy:
                raise Held(f"{self.handle(cli, sid)} is run by another process on this machine") from None
            except OSError as x:
                raise LookupError(f"{a.label} did not start: {type(x).__name__}") from None
            if key is not None:
                self.runs[key] = run
            else:
                self.pending.add(run)
        self._reg_save()
        self.on_busy()
        return run

    # ------------------------------------------------------------------------- runs that outlive a restart
    def _reg_save(self):
        """runs.json <- every spooled run now (its pid, its output files, its session)."""
        if not self.adopt_runs:
            return
        with self.mu:
            runs = [r for r in list(self.runs.values()) + list(self.pending) if getattr(r, "out_path", None)]
        entries = [r.entry() for r in runs]
        with self._reg_mu:
            try:
                self.state.mkdir(parents=True, exist_ok=True)
                tmp = self.runs_file.with_suffix(".tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(entries, f)
                os.replace(tmp, self.runs_file)
            except OSError:
                pass

    def adopt(self):
        """At the line's start: the runs an earlier life of the line left running (runs.json) are followed again; those
        that ended while it was down are told as ended (their result, from their output). -> how many were picked up."""
        try:
            entries = json.loads(self.runs_file.read_text())
        except (OSError, ValueError):
            entries = []
        n = 0
        for e in entries if isinstance(entries, list) else []:
            a = self.adapters.get(e.get("cli"))
            if a is None or not e.get("out") or not os.path.exists(e["out"]):
                continue
            run = R.Adopted(a, e, self._event, locks=self.locks, quiet_s=self.quiet_s)
            run.got_id, run.steered, run.settings, run.fresh = threading.Event(), [], C.Settings(), False
            run.got_id.set()
            run.where_shown = True
            alive = run.alive
            run._offset = run.replay()      # (what it wrote while the line was down: its id, texts, tools, end)
            sid = run.session_id
            key = (run.adapter.name, sid) if sid else None
            with self.mu:
                if key is not None and key in self.runs:
                    continue
                if key is not None:
                    self.runs[key] = run
                else:
                    self.pending.add(run)
            try:
                run.start()                 # (follows it on; a dead one ends at once, told through _done)
            except R.Busy:                  # (another process holds the session: not this line's to follow)
                with self.mu:
                    self.pending.discard(run)
                    if key is not None and self.runs.get(key) is run:
                        del self.runs[key]
                continue
            if alive:
                n += 1
                h = self.handle(run.adapter.name, sid) if sid else f"a new {a.label} session"
                self.on_update(f"{h}: the line restarted while it worked; I follow its turn again (it takes no new "
                               f"message until this turn ends: what is sent to it now goes in then).")
        self._reg_save()
        if n:
            self.on_busy()
        return n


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
            if getattr(run, "out_path", None):
                self._reg_save()
            run.got_id.set()
            if not getattr(run, "where_shown", False):
                run.where_shown = True
                self._show_where(cli, ev[1])
                if self.follow is not None:     # (its window shows this turn from its start)
                    self.follow.turn(cli, ev[1], self.handle(cli, ev[1]), self.title_of(f"{cli}:{ev[1]}") or run.adapter.label,
                                     run.prompt)
            return
        if kind == "tool":                  # (the session it drives: under the orb on the call page)
            self._emit_tool(ev[1], ev[2] if len(ev) > 2 else {}, cli=cli, sid=run.session_id)
            if self.follow is not None and run.session_id:
                for _, line in PS.tool_lines(ev[1], ev[2] if len(ev) > 2 else {}) or [("", ev[1])]:
                    self.follow.tool(cli, run.session_id, line)
            return
        if self.follow is not None and run.session_id:
            if kind == "text":
                self.follow.text(cli, run.session_id, ev[1])
            elif kind == "ask":
                self.follow.ask(cli, run.session_id, ev[2])
            elif kind == "done":
                self.follow.done(cli, run.session_id, ev[1], ev[2] or "")
        h = self.handle(cli, run.session_id) if run.session_id else f"a new {run.adapter.label} session"
        if kind == "text":
            text = " ".join(ev[1].split())
            more = "" if len(text) <= S.TEXT_CUT else f" … ({len(text)} characters; read_session {h} for the rest)"
            self.on_update(f"{h} wrote: {text[:S.TEXT_CUT]}{more}")
            self._freshness((cli, run.session_id), text)
        elif kind == "ask":
            w = self._run_wait(ev[1], ev[2], ev[3], ev[4], time.time())
            self.on_update(f"{h} is {w.line(self.clock())}. (answer_prompt {h} on the caller's word)")
            self.event("needs_you")
        elif kind == "ask_cancel":
            self.on_update(f"{h} no longer waits for that answer.")
        elif kind == "done":
            self._done(run, h, ev[1], ev[2])

    def _done(self, run, h, status, detail):
        cli, sid = run.adapter.name, run.session_id
        key = (cli, sid)
        with self.mu:
            self.pending.discard(run)
            if self.runs.get(key) is run:
                del self.runs[key]
            # (what was written into a Claude Code run's input is the CLI's own: it took it in that process)
            # what was steered by interrupting goes alone, at once; the rest is the turn after that one
            nxt = (self.urgent.pop(key, None) or self.queue.pop(key, [])) if sid else []
        self._save_pending()
        if getattr(run, "out_path", None):
            self._reg_save()
            run.drop_spool()
        tools = f", {run.tools} tool calls" if run.tools else ""
        if getattr(run, "adopted", False):
            tools += " (a run picked back up after the line restarted)"
        word = {"finished": "finished its turn", "stopped": "stopped", "failed": "failed"}.get(status, status)
        self.on_update(f"{h} {word}{tools}" + (f": {detail}" if detail else "") + ".")
        found = [t for t in run.texts if DG.VERDICT.search(t or "")]
        if found and status == "finished":  # (its result, not the replies to the line's own nudges after it)
            summary = X.clean_summary(found[-1], max(S.TEXT_CUT, DG.RESULT_SUMMARY_CHARS))
            trunc = f" (truncated: call read_session {h} turns=1 before summarizing)" if summary.endswith("…") else ""
            self.on_update(f"{h} finished WITH A RESULT: «{summary}»{trunc} (tell the caller now, before other news)")
        if status in ("finished", "failed"):
            self.event("finished" if status == "finished" else "error")
        if cli == "agy" and sid:
            log = self.stores["agy"].own_log.setdefault(sid, [])
            log.append({"user": run.prompt, "said": list(run.texts), "tools": run.tools})
        run.got_id.set()
        self.on_busy()
        if (sid and status != "failed" and self._desk_ok(cli) and key not in self.desk_failed
                and (key in self.desk_after or key not in self.desked)):
            self._desk_up(cli, sid)         # (the session goes on in its real window; what waits goes in there)
        if nxt and status != "failed":
            try:
                said = self._go_in(cli, sid, "\n\n".join(nxt))
                self.on_update(f"{h}: your {len(nxt)} message(s) for its next turn: {said}")
            except Running:
                with self.mu:
                    self.queue.setdefault(key, [])[:0] = nxt
                self._save_pending()
            except LookupError as x:
                self.on_update(f"{h}: your {len(nxt)} message(s) could not go in: {x}")
        elif nxt:
            with self.mu:
                self.queue.setdefault(key, [])[:0] = nxt
            self._save_pending()
            self.on_update(f"{h}: {len(nxt)} message(s) for its next turn kept (it failed); send again to retry.")
        if not nxt and sid:
            self._goal_after(run, key, h, status)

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
        """The line stops: its runs are interrupted, then killed; spooled runs (orchestra.adopt_runs) are left to finish
        their turn (their input closes with the line) and are picked back up by the next start (adopt)."""
        self._stop.set()
        with self.mu:
            runs = list(self.runs.values()) + list(self.pending)
        for r in runs:
            if self.adopt_runs and getattr(r, "out_path", None):
                continue
            r.stop()


_IDLE_HELPER_PROCS = re.compile(
    r"(?:^|/)(?:node_repl|codex-code-mode-host|browser_crashpad_handler|crashpad_handler|"
    r"SkyComputerUse\w*|caffeinate)\b|"
    r"\b(?:mcp[_-]server|language[_-]server|pyright-langserver|typescript-language-server|"
    r"rust-analyzer|voice_line\.orchestra\.mcp_server)\b",
    re.I,
)
_CMD_SKIP_TOKENS = {
    "sh", "bash", "zsh", "env", "cd", "set", "export", "echo", "true", "false", "exec", "eval",
    "run", "sudo", "nohup", "timeout", "time", "xargs", "cat", "head", "tail", "grep", "awk",
    "sed", "tee", "test", "printf", "sleep", "and", "for", "the", "with", "from", "import",
    "await", "load", "exec_command", "cmd",
}
_GENERIC_BINS = {
    "python", "python3", "node", "ruby", "perl", "java", "go", "git", "ssh", "curl",
    "uv", "npm", "npx", "pnpm", "yarn",
}


def _open_tool_for(evs, tool_id=""):
    ts = X.turns(evs)
    t = ts[-1] if ts and not ts[-1]["ended"] else None
    if not t:
        return None
    open_ = [e for e in t["tools"] if e["id"] not in t["results"]]
    if tool_id:
        for e in reversed(open_):
            if e.get("id") == tool_id:
                return e
    return open_[-1] if open_ else None


def _active_descendant_cmds(root_pid, parents, procs, max_depth=8):
    """Command lines of live descendant processes of `root_pid`, excluding persistent idle helper daemons."""
    children = {}
    for p, pp in (parents or {}).items():
        children.setdefault(pp, []).append(p)
    seen = {root_pid}
    frontier = [(root_pid, 0)]
    out = []
    while frontier:
        cur, depth = frontier.pop(0)
        if depth >= max_depth:
            continue
        for ch in children.get(cur, ()):
            if ch in seen:
                continue
            seen.add(ch)
            frontier.append((ch, depth + 1))
            cmd = (procs or {}).get(ch, "").strip()
            if cmd and not _IDLE_HELPER_PROCS.search(cmd):
                out.append(cmd)
    return out


def _cmd_tokens(raw):
    """Distinctive command tokens (preferring specific scripts/args/hosts over bare interpreter names)."""
    if not raw:
        return []
    tokens = []
    for m in re.finditer(r"[A-Za-z0-9_./:@+-]{3,}", str(raw)):
        tok = m.group(0).strip(".:@+-")
        if not tok or tok.startswith("-") or len(tok) < 3 or tok.isdigit():
            continue
        low = tok.lower()
        if low in _CMD_SKIP_TOKENS:
            continue
        if tok not in tokens:
            tokens.append(tok)
        if "/" in tok:
            base = os.path.basename(tok.rstrip("/"))
            if len(base) >= 3 and base.lower() not in _CMD_SKIP_TOKENS and base not in tokens:
                tokens.append(base)
    specific = [t for t in tokens if t.lower() not in _GENERIC_BINS]
    return specific or tokens


def _cmd_matches_proc(tokens, proc_cmd):
    """True when any distinctive command token appears in `proc_cmd` at a word/path boundary."""
    if not tokens or not proc_cmd:
        return False
    low = proc_cmd.lower()
    for tok in tokens:
        t = tok.lower()
        if re.search(rf"(?:^|[\s/\"'=:]){re.escape(t)}(?:$|[\s\"'=:;,])", low):
            return True
    return False


def _screen_looks_busy(screen):
    """True when the bottom of a CLI terminal screen visibly shows an active turn (spinner or interrupt hint)."""
    return W.screen_running(screen)


def _screen_looks_ready(screen):
    """True when a CLI screen has booted past startup dialogs into its interactive prompt or active work."""
    s = (screen or "").strip()
    if not s or W.blocking_prompt(s):
        return False
    if _screen_looks_busy(s):
        return True
    tail = "\n".join(ln.strip() for ln in s.splitlines()[-15:] if ln.strip())
    return bool(re.search(r'(?:^|\n)[❯›>](?:\s|$)|Try "|shift\+tab to cycle|Type your message', tail))


def _screen_permission_mode(cli, screen):
    """Detect the currently displayed permission mode from the bottom status bar of a live Claude Code or Antigravity
    terminal screen, or None if unreadable / not at the normal status bar."""
    lines = [ln.strip() for ln in (screen or "").splitlines() if ln.strip()]
    if not lines:
        return None
    tail = "\n".join(lines[-6:])
    low = tail.lower()
    if cli == "claude":
        if "bypass permissions on" in low:
            return "bypassPermissions"
        if "accept edits on" in low:
            return "acceptEdits"
        if "auto mode on" in low:
            return "auto"
        if "plan mode on" in low:
            return "plan"
        if "manual mode on" in low:
            return "manual"
        return None
    if cli == "agy":
        if "accept-edits mode:" in low or re.search(r"(?:^|[\s\t▸›>•·])accept-edits\s*[·•]", low):
            return "accept-edits"
        if "auto mode:" in low or re.search(r"(?:^|[\s\t▸›>•·])auto\s*[·•]", low):
            return "auto"
        if "plan mode:" in low or re.search(r"(?:^|[\s\t▸›>•·])plan\s*[·•]", low):
            return "plan"
        if W._at_chat_input(screen) and any("·" in ln or "•" in ln for ln in lines[-3:]):
            return "default"
        return None
    return None


def _text_still_in_input(screen, text):
    """True when the start of `text` still appears on the CLI's input prompt line (not yet submitted)."""
    snippet = " ".join(str(text or "").split())[:24].lower()
    if len(snippet) < 4:
        return False
    lines = [ln.strip() for ln in (screen or "").splitlines() if ln.strip()]
    for ln in lines[-12:]:
        if ln and ln[0] in ("❯", "›", ">") and snippet in " ".join(ln.split()).lower():
            return True
    return False
