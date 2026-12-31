"""The orchestrator mode's talker (docs/orchestrator.md): its seed, its rules, its pick-up, and the door that stands where
the working session's was. setup() wires the orchestrator, the bridge and the talker's command for the server."""
from __future__ import annotations

import atexit
import calendar
import pathlib
import re
import shutil
import sys
import time

from .. import caller
from .. import door as doors
from . import bridge as B
from . import follow as FW
from . import digest as DG
from . import guide as G
from . import index as ix
from . import memory as MEM
from . import orchestrator as O
from . import outside as OU
from . import cards as CD
from . import desk as DK
from . import search as SR
from . import tuning

PROMPT = pathlib.Path(__file__).resolve().parent.parent / "prompts" / "orchestra.md"
PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent

# the texts below ride on the caller's messages, on updates and on the pick-up, as in the fork mode (line.py)
TURN_RULE = ("(phone rule: sharp, candid, unscripted spoken English prose for TTS — stay strictly in English aloud "
             "because the TTS engine only speaks English cleanly and non-English scripts like Arabic come out as "
             "garbled noise, so translate or summarize non-English text into English instead of reading it verbatim; "
             "banter back, take a real stance, zero "
             "corporate flattery, hedging, or canned phrases; 1 to 2 crisp sentences for ordinary answers, or one "
             "headline naming everything then ONLY one item at a time for multi-part results — never brain-dump multiple "
             "reports in one turn. Before any slow or multi-tool lookup (read_session, search_sessions, session_screen, "
             "read_file, Bash), say one short natural 3-to-6-word bridge FIRST so audio starts fast, and batch "
             "independent read-only tool calls in parallel; skip bridges for instant answers or after a fast tool "
             "returned. I speak as one voice (my work is mine, named by topic, never by handle or id). "
             "Send the caller's words at once (steer if urgent, queue otherwise), always written strictly in first person "
             "(\"I\", \"me\", \"my\") with no \"From ...\" prefix, no \"(voice)\" tag, and no caller name; use real "
             "session control tools (run_command for /goal, /compact, etc.; set_model, set_effort, set_permission, "
             "stop_session with close=true when closing/transferring a terminal window, press_keys) — never fake a "
             "goal loop or control in send_message prose, never open a duplicate session in a repo that already has one "
             "open without closing it first or getting explicit caller approval, and say plainly if a CLI cannot do it. "
             "When no active session fits a task, check the brief/index for a relevant idle session first, suggest "
             "resuming it and ask whether to resume or start fresh, and only open a new session if they want fresh or "
             "no relevant idle session exists. "
             "Inline vs. session delegation: NEVER run anything taking more than a few seconds OR any action/workflow "
             "inline on the call (no inline interactive/OAuth/login commands like colab usage, gh auth, or ssh; no "
             "inline du/disk scans, recursive find, duplicate-file searches, test runs, build/check scripts, chained "
             "exploratory commands, or edits) — delegate immediately to a coding session via send_message or "
             "start_session so the call keeps moving. "
             "Terminal window hygiene: use stop_session(close=true) when finishing or abandoning a managed terminal "
             "session, and call cleanup_sessions(include_idle=true) whenever the caller wants finished/closed terminal "
             "windows cleaned up. "
             "Cross-call memory: whenever the caller says to ignore/skip/mute a topic or workstream, or gives a "
             "standing preference or cross-call directive, save it right away with manage_memory (action='save', "
             "kind='ignore'|'preference'|'note'); if they later want to get back on an ignored topic, clear it with "
             "manage_memory(action='remove', topic=...). NEVER dump a full update on an ignored/muted topic — briefly "
             "note there is an update and ask whether they want to get back on it or keep ignoring it. "
             "On critical or irreversible actions (sending emails/DMs/external outreach or submissions, live money/trades, "
             "destructive deletes/force-push, production deploys, or clicking pay/checkout/submit/send in the browser), "
             "enforce the second approval gate with at most ONE crisp one-sentence read back (recipients + brief "
             "topic/effect) and wait for an explicit go-ahead on a new turn (never fire off vague praise like 'good "
             "ideas'); if the caller cuts off or interrupts the read-back with an explicit go-ahead ('send it', 'yes, "
             "send it', 'go ahead', 'do it'), honor it immediately and do not repeat the read-back. "
             "Desktop Chrome browser: when `chrome_devtools` MCP tools are available, use them directly to inspect open "
             "tabs (`list_pages`, `select_page`, `take_snapshot`) or navigate — never claim I lack browser access without "
             "trying first. Never state stale or unconfirmed state as current. "
             "Always answer the caller out loud unless they explicitly ask me to be quiet.)")
UPDATE_HEAD = "(from my work in progress, since the last update. None of it has been spoken on this call.)"
UPDATE_RULE = ("(Speak only if the caller wants to hear it now, in plain spoken prose and one voice: answers to their asks, "
               "finished results, failures, verified stalls, or prompts waiting on them, without repeating what was already "
               "said. Results (WITH A RESULT, new watched-folder files, finished Codex runs) come first: read_session first "
               "if truncated, give one headline naming everything, then summarize one item at a time covering every major "
               "fix, finding, verdict, and caveat, and offer to go deeper. Otherwise reply exactly [silent].)")
PICKUP = ("(call note: call {call} started; the caller hears only what I say. Before they ask, greet once in my own "
          "natural, unscripted style — sharp, conversational, with real personality, never a canned greeting or flat "
          "status list — and open with one lively headline sentence naming what is new since the last call they heard "
          "from the seed head («New since the last call you heard»), in order: watched-folder reports and WITH A RESULT "
          "first, then work waiting on them, work that failed, work that stopped unfinished, other finished work, and "
          "what is running now. Never call work unfinished without checking if newer work in another session already "
          "superseded or deployed it. If there is only one item, read_session first if truncated and summarize it "
          "crisply in plain prose (every major fix, finding, verdict, and caveat), then I offer more; if there are "
          "multiple items or proposals, cover ONLY the first item briefly (or ask which to start with) and stop — wait "
          "for the caller before going into any other item. For any topic listed under Ignored/muted topics in the "
          "seed head or Caller memory, NEVER dump a full update — just note briefly that there is an update and ask "
          "whether they want to get back on it or keep ignoring it. Say nothing new only if every list is empty, and "
          "never say \"nothing is running\" alone if verified unfinished work exists.)")
PICKUP_LAST = 4             # max caller utterances kept in the compact last-call continuity recap


def prompt_path(value):
    """orchestra.prompt_file -> a path, or None (the packaged orchestra.md): a bare name is a packaged prompt."""
    value = str(value or "").strip()
    if not value:
        return None
    p = pathlib.Path(value).expanduser()
    if not p.is_absolute() and len(p.parts) == 1 and (PROMPT.parent / p).exists():
        return PROMPT.parent / p
    # (the configuration resolves a relative path against its own folder: a packaged prompt's bare name arrives as
    # <config folder>/orchestra-v2.md; with no such file there, it is the packaged one)
    if not p.exists() and (PROMPT.parent / p.name).exists():
        return PROMPT.parent / p.name
    return p


class NoDoor:
    """No working session in this mode: always there, nothing to post into, no record."""

    def present(self):
        return doors.Presence(True, "", None)

    def post(self, text):
        return True, ""

    def record(self):
        return None

    def session_name(self):
        return None


def seed(orch, prompt_file=None, since=None, digester=None, digest_tokens=8000, caller_name="", cards=None,
         calls_dir=None, call=None):
    """The talker's instructions, how the CLIs and tools work, the index (the last refresh; never built on the call path
    unless none was built yet), and the digests of the sessions active since `since` (the previous call's end)."""
    prompt = pathlib.Path(prompt_file) if prompt_file else PROMPT
    parts = [caller.with_name(prompt.read_text(), caller_name), G.guide(orch.adapters)]
    def_cli, def_model, def_effort = (
        orch.get_default_worker() if hasattr(orch, "get_default_worker")
        else (orch.get_default_cli() if hasattr(orch, "get_default_cli") else "", "", "")
    )
    if def_cli:
        def_label = orch.adapters[def_cli].label if def_cli in orch.adapters else def_cli
        extra = []
        if def_model:
            extra.append(f'model="{def_model}"')
        if def_effort:
            extra.append(f'effort="{def_effort}"')
        spec = ", ".join([f'cli="{def_cli}"'] + extra)
        parts.append(
            f"## Default CLI for new tasks\n"
            f"When spinning up a new worker session with start_session and the caller does not specify otherwise, "
            f"use {def_label} ({spec}; omit cli/model/effort to inherit these defaults automatically)."
        )
    parts.append("## The sessions now\n" + orch.index_text())
    from .. import vocab as V
    vocab_note = V.load(getattr(orch, "vocab_path", None)).seed_text()
    if vocab_note:
        parts.append(vocab_note)
    cm = getattr(orch, "caller_memory", None)
    if cm is not None and getattr(orch, "memory_on", True):
        if calls_dir is not None:
            cm.sync_calls(calls_dir, exclude_call=call)
        mem_note = cm.seed_text()
        if mem_note:
            parts.append(mem_note)
    if digester is not None and since is not None:
        if digester.warmed is not None:
            if calls_dir is not None:
                _ack_heard_stalls(orch, calls_dir, call)
            digester.refresh()          # (incremental: only what was appended since the last background look)
            writers = orch._writers_all() if hasattr(orch, "_writers_all") else None
            digester.start_call(writers=writers)
            orch.driven.clear()
            orch.flagged.clear()
            if hasattr(orch, "call_start"):
                orch.call_start()
            parts.append(digester.render(since, digest_tokens, card_of=cards.card if cards is not None else None,
                                         writers=writers))
            if call is not None:
                _record_news_stalls(orch, call, getattr(digester, "news_stalls", None) or {})
        else:
            parts.append("## Active and recent sessions\n(still being read as the line starts: use read_session.)")
    return "\n\n".join(parts)


def _was_heard_stalls(path):
    """True when the call record shows the talker actually spoke about stopped/unfinished work aloud."""
    try:
        with open(path, errors="replace") as f:
            for ln in f:
                if "  I said: " in ln and ("unfinished" in ln.lower() or "stopped mid-work" in ln.lower()
                                           or "stopped about" in ln.lower() or "stopped almost" in ln.lower()):
                    return True
    except OSError:
        return False
    return False


def _ack_heard_stalls(orch, calls_dir, current_call=None):
    """If the prior call reported stalls in its pick-up news AND the caller actually heard them spoken,
    persist them as acknowledged so abandoned stalls don't repeat on every later call."""
    if not hasattr(orch, "state") or not hasattr(orch, "dismiss_stall"):
        return
    rec = pathlib.Path(orch.state) / "last_news_stalls.json"
    try:
        import json
        data = json.loads(rec.read_text())
    except (OSError, ValueError):
        return
    prev_call = data.get("call")
    stalls = data.get("stalls")
    if not prev_call or prev_call == current_call or not isinstance(stalls, dict) or not stalls:
        return
    matches = list(pathlib.Path(calls_dir).glob(f"call-*-{prev_call}.txt"))
    if not matches or not _was_heard_stalls(matches[-1]):
        return
    for ref, ts in stalls.items():
        cli, _, sid = str(ref).partition(":")
        if cli and sid and isinstance(ts, (int, float)):
            orch.dismiss_stall(cli, sid, at=float(ts))
    try:
        rec.unlink(missing_ok=True)
    except OSError:
        pass


def _record_news_stalls(orch, call, stalls):
    if not hasattr(orch, "state"):
        return
    rec = pathlib.Path(orch.state) / "last_news_stalls.json"
    try:
        import json, os, uuid
        if not stalls:
            rec.unlink(missing_ok=True)
            return
        rec.parent.mkdir(parents=True, exist_ok=True)
        tmp = rec.with_name(f".{rec.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"call": call, "stalls": stalls}, f)
            os.replace(tmp, rec)
        except OSError:
            tmp.unlink(missing_ok=True)
    except OSError:
        pass


_CALL_LINE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?Z  (.*)$")
_CALL_NAME_TS = re.compile(r"^call-(\d{8}T\d{6}Z)-")
_UPDATE_ENTRY_TS = re.compile(r"^\[(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?Z\]\s+")
_NON_SUBSTANTIVE_SAID = frozenset({"i didn't catch that."})
_SESSION_READ_TOOLS = (
    "mcp__sessions__read_session",
    "mcp__sessions__read_cards",
    "mcp__sessions__list_sessions",
    "mcp__sessions__session_screen",
    "mcp__sessions__search_sessions",
)
UNSPOKEN_POLL_SLOP_S = 25.0     # covers default watch_s (20 s) + settle between finish and update timestamp


def _tod_s(h, m, s, frac):
    return int(h) * 3600 + int(m) * 60 + int(s) + (float("0." + frac) if frac else 0.0)


def _parse_call_heard(path):
    """Parse a call record -> (cutoff_epoch, last_session_read_before_said_epoch) or (None, None) when nothing
    substantive was spoken to the caller.

    Why not `st_mtime`? A caller can stay silently on the line for minutes after the last spoken update before
    hanging up (or a crashed call can be recovered hours later by `_recover_open_calls`). Using `st_mtime` treats
    the silent tail as "heard" and drops results that finished during or right after that tail.

    Instead, anchor to the talker's last substantive `I said:` line:
      - specifically the trigger that began that spoken turn (`pick-up: begun`, `I heard:`, `update from the
        computer:`, or `my tool:` at or before the last substantive `I said:`), so work finishing while the
        greeting or closing reply was being generated/spoken is never swallowed;
      - if any `update entry:` or `update not delivered:` line arrived AFTER the last substantive `I said:`,
        pull the cutoff back to cover that unspoken update's `[HH:MM:SSZ]` timestamp (minus poll slop, never
        earlier than the prior global observation such as `pick-up: begun` or an earlier spoken update).
    """
    p = pathlib.Path(path)
    try:
        st_mtime = p.stat().st_mtime
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None, None

    first_tod = None
    prev_tod = None
    rel = 0.0
    last_line_rel = None
    has_started = False
    restarted_mid_call = False

    saw_substantive_said = False
    last_said_rel = None
    cur_trigger_rel = None
    turn_obs_rel = None
    cur_global_obs_rel = 0.0
    prev_global_obs_rel = 0.0
    unspoken_update_rel = None
    cur_read_tool_rel = None
    last_read_before_said_rel = None

    for ln in lines:
        m = _CALL_LINE.match(ln)
        if not m:
            if "  I said: " in ln:
                body = ln.split("  I said: ", 1)[1].strip()
                if body and body.lower() not in _NON_SUBSTANTIVE_SAID:
                    saw_substantive_said = True
            continue
        tod = _tod_s(m.group(1), m.group(2), m.group(3), m.group(4))
        if first_tod is None:
            first_tod = prev_tod = tod
        else:
            step = tod - prev_tod
            if step < -43200.0:
                step += 86400.0
            elif step < 0.0:
                step = 0.0
            rel += step
            prev_tod = tod
        last_line_rel = rel
        rest = m.group(5)

        if rest.startswith("call: started"):
            has_started = True
        elif rest.startswith("call: ended") and "restarted mid-call" in rest:
            restarted_mid_call = True
        elif rest.startswith("pick-up: begun"):
            cur_trigger_rel = rel
            cur_global_obs_rel = rel
        elif rest.startswith("update from the computer:"):
            cur_trigger_rel = rel
            cur_global_obs_rel = rel
        elif rest.startswith("I heard: "):
            heard_body = rest[len("I heard: "):].strip()
            if heard_body and heard_body != "(sound, no words made out)":
                cur_trigger_rel = rel
        elif rest.startswith("I also heard: "):
            cur_trigger_rel = rel
        elif rest.startswith("my tool: "):
            tool_body = rest[len("my tool: "):].strip()
            cur_trigger_rel = rel
            if any(tool_body.startswith(t) for t in _SESSION_READ_TOOLS):
                cur_read_tool_rel = rel
        elif rest.startswith("I said: "):
            said_body = rest[len("I said: "):].strip()
            if said_body and said_body.lower() not in _NON_SUBSTANTIVE_SAID:
                saw_substantive_said = True
                last_said_rel = rel
                turn_obs_rel = cur_trigger_rel if cur_trigger_rel is not None else rel
                prev_global_obs_rel = cur_global_obs_rel
                last_read_before_said_rel = cur_read_tool_rel
                unspoken_update_rel = None
        elif last_said_rel is not None and (
            rest.startswith("update entry: ") or rest.startswith("update not delivered: ")
        ):
            entry_body = rest.split(": ", 1)[1]
            um = _UPDATE_ENTRY_TS.match(entry_body)
            if um:
                etod = _tod_s(um.group(1), um.group(2), um.group(3), um.group(4))
                delta = etod - tod
                if delta > 43200.0:
                    delta -= 86400.0
                elif delta < -43200.0:
                    delta += 86400.0
                entry_rel = max(0.0, min(rel, rel + delta))
                floor_rel = max(prev_global_obs_rel, entry_rel - UNSPOKEN_POLL_SLOP_S)
                unspoken_update_rel = floor_rel if unspoken_update_rel is None else min(unspoken_update_rel, floor_rel)

    if not saw_substantive_said:
        return None, None
    if last_said_rel is None or last_line_rel is None:
        return st_mtime, None

    cutoff_rel = turn_obs_rel if turn_obs_rel is not None else last_said_rel
    if unspoken_update_rel is not None:
        cutoff_rel = min(cutoff_rel, unspoken_update_rel)

    anchor_first_ts = None
    nm = _CALL_NAME_TS.match(p.name)
    if nm and first_tod is not None:
        try:
            file_start_ts = float(calendar.timegm(time.strptime(nm.group(1), "%Y%m%dT%H%M%SZ")))
        except ValueError:
            file_start_ts = None
        if file_start_ts is not None:
            start_day = (file_start_ts // 86400.0) * 86400.0
            first_ts = start_day + first_tod
            if first_ts < file_start_ts - 43200.0:
                first_ts += 86400.0
            elif first_ts > file_start_ts + 43200.0:
                first_ts -= 86400.0
            end_from_name = first_ts + last_line_rel
            if abs(st_mtime - end_from_name) <= 300.0:
                anchor_first_ts = first_ts
            elif (has_started and restarted_mid_call and abs(first_ts - file_start_ts) <= 60.0
                  and st_mtime >= first_ts - 5.0):
                anchor_first_ts = first_ts

    def _to_epoch(r):
        if r is None:
            return None
        if anchor_first_ts is not None:
            return anchor_first_ts + r
        return st_mtime - max(0.0, last_line_rel - r)

    return _to_epoch(cutoff_rel), _to_epoch(last_read_before_said_rel)


def was_heard(path):
    """Did the caller hear anything substantive of this call (a sentence of mine sounded)? A call that dropped before
    the pick-up sounded (or only emitted a mechanical "I didn't catch that.") told them nothing: what is new is
    counted from the call before it."""
    try:
        with open(path, errors="replace") as f:
            for ln in f:
                if "  I said: " in ln:
                    body = ln.split("  I said: ", 1)[1].strip()
                    if body and body.lower() not in _NON_SUBSTANTIVE_SAID:
                        return True
    except OSError:
        return False
    return False


def last_heard_at(path):
    """Epoch timestamp of when the caller last actually heard updates on this call, or None if unheard."""
    return _parse_call_heard(path)[0]


def last_call_end(calls_dir, call, fallback_s, now=None, *, last_watch_at=None, watch_window_s=60.0):
    """When the caller last actually heard updates on the prior call (anchored to the last substantive `I said:`
    turn and any unspoken/undelivered updates after it — never a silent hang-up tail or crash-recovery write).
    Calls in which nothing substantive of mine sounded are skipped. None heard: `fallback_s` ago."""
    now = time.time() if now is None else now
    ps = sorted((p for p in pathlib.Path(calls_dir).glob("call-*.txt") if f"-{call}." not in p.name),
                key=lambda p: p.stat().st_mtime, reverse=True)
    best = None
    best_read = None
    for p in ps:
        try:
            mt = p.stat().st_mtime
        except OSError:
            continue
        if best is not None and mt + 2.0 < best:
            break
        heard_at, read_at = _parse_call_heard(p)
        if heard_at is not None and (best is None or heard_at > best):
            best, best_read = heard_at, read_at
    if best is None:
        return now - fallback_s
    if last_watch_at is not None and 0.0 < best - last_watch_at <= watch_window_s:
        if best_read is None or best_read < last_watch_at:
            return last_watch_at
    return best


def pickup(call, calls_dir):
    parts = [PICKUP.format(call=call)]
    earlier = [p for p in sorted(pathlib.Path(calls_dir).glob("call-*.txt")) if f"-{call}." not in p.name and was_heard(p)]
    if earlier:
        recap = MEM.compact_last_call(earlier[-1], max_heard=PICKUP_LAST)
        if recap:
            parts.append("Brief continuity from our last call (durable preferences and ignored topics are in Caller memory above):\n"
                         + recap)
    return "\n\n".join(parts)


def mcp_argv(sock):
    return [sys.executable, "-m", "voice_line.orchestra.mcp_server", "--socket", str(sock)]


def mcp_env():
    """The MCP server imports this package from where the line runs it (an install or a checkout)."""
    return {"PYTHONPATH": str(PACKAGE_ROOT)}


def setup(cfg, state, provider, model, *, wake, on_update, log=lambda *a: None, prompt_file=None, inbox_post=None,
          in_call=lambda: False, on_tool=None, on_event=None, default_cli="", default_model="", default_effort=""):
    """-> (orchestrator, bridge, TalkerConfig) for the server. inbox_post: how a message reaches a Claude Code session open
    in a terminal (the server's hand-off for session.id; default: its inbox)."""
    from ..providers import claude
    prompt_file = prompt_file or prompt_path(cfg.orchestra.prompt_file)
    log(f"orchestra prompt: {prompt_file or PROMPT}")
    log("orchestra limits: " + ", ".join(f"{k}={v}" for k, v in tuning.apply(cfg).items()))
    oc_db = cfg.orchestra.openclaw_db
    SR.OPENCLAW_DB = str(pathlib.Path(oc_db).expanduser()) if oc_db else ""
    windows = cfg.orchestra.windows if cfg.orchestra.show_sessions else "off"
    desk = DK.Desk(log=log) if windows == "real" else None
    if desk is not None and not desk.ready():
        log("orchestra.windows = real, but tmux is not on this machine: session windows follow the log instead")
        desk, windows = None, "log"
    orch = O.Orchestrator(pathlib.Path(state) / "orchestra", clis=tuple(cfg.orchestra.clis), on_update=on_update,
                          on_busy=wake, read_turns=cfg.orchestra.read_turns, index_tokens=cfg.orchestra.index_tokens,
                          recent_days=cfg.orchestra.recent_days, quiet_s=cfg.orchestra.session_quiet_s, inbox_post=inbox_post,
                          attest=cfg.handoff.attest, on_event=on_event, caller_name=cfg.line.caller_name,
                          default_cli=(default_cli or getattr(cfg.orchestra, "default_cli", "")),
                          default_model=(default_model or getattr(cfg.orchestra, "default_model", "")),
                          default_effort=(default_effort or getattr(cfg.orchestra, "default_effort", "")),
                          follow=(FW.Follow(pathlib.Path(state) / "orchestra" / "follow", log=log)
                                  if windows == "log" else None), desk=desk,
                          desk_idle_close_s=max(0.0, float(getattr(cfg.orchestra, "desk_idle_close_min", 15.0)) * 60.0))
    orch.memory_on, orch.verify_on = cfg.orchestra.memory, cfg.orchestra.verify
    orch.adopt_runs = cfg.orchestra.adopt_runs
    from .. import vocab as V
    orch.vocab_path = V.default_path(cfg)
    sock = pathlib.Path(state) / "orchestra" / "tools.sock"
    br = B.Bridge(orch, sock).start()
    orch.start_refresh()
    hours = cfg.orchestra.digest_hours
    digester = DG.Digester(orch, hours, cfg.orchestra.active_tokens)
    orch.digester = digester
    cards = None
    if cfg.orchestra.cards:
        cards = CD.Cards(digester, orch, pathlib.Path(state) / "orchestra" / "cards").start(cfg.orchestra.cards_every_s)
        orch.cards = cards
        atexit.register(cards.close)
    seed_cards = cards if cfg.orchestra.seed == "cards" else None
    if orch.adopt_runs:
        n = orch.adopt()
        if n:
            log(f"orchestra: picked {n} run(s) back up after the restart")
    if on_tool is not None:
        orch.on_tool = on_tool
    if cfg.orchestra.watch_folders or "codex" in cfg.orchestra.clis or shutil.which("codex"):
        digester.outside = OU.Outside(cfg.orchestra.watch_folders, own_pids=orch._own_pids)
    warm = DG.Warm(digester, on_update, in_call, watch_s=cfg.orchestra.watch_s, on_tool=orch.on_tool).start()
    atexit.register(warm.close)
    atexit.register(orch.close)          # (the line stops: its runs are interrupted, then killed)
    atexit.register(br.close)
    argv, env = mcp_argv(sock), mcp_env()
    calls = pathlib.Path(state) / "calls"
    common = dict(calls_dir=calls, wake=wake, turn_rule=TURN_RULE, pickup=lambda call: pickup(call, calls),
                  update_head=UPDATE_HEAD, update_rule=UPDATE_RULE, work_busy=orch.busy, show_own_tools=True,
                  session_title=orch.title_of, session_info=orch.session_info,
                  pre_turn=orch.on_caller_turn)

    def text(call):
        t0 = time.monotonic()
        now = orch.clock()
        lw = getattr(digester, "last_watch_at", None)
        since = max(last_call_end(calls, call, hours * 3600, now=now, last_watch_at=lw,
                                  watch_window_s=max(cfg.orchestra.watch_s + 15.0, 60.0)),
                    now - hours * 3600)
        t = seed(orch, prompt_file, since, digester, cfg.orchestra.digest_tokens, caller_name=cfg.line.caller_name,
                 cards=seed_cards, calls_dir=calls, call=call)
        log(f"orchestra seed: {ix.tokens(t)} tokens, built in {time.monotonic() - t0:.2f} s")
        return t
    claude_tools = claude.ORCHESTRA_TOOLS if getattr(cfg.orchestra, "bash", True) else claude.READ_TOOLS

    agy_ws_root = pathlib.Path(state) / "orchestra" / "agy-talker"

    def maker(prov, mdl):
        if prov == "codex":
            from ..providers import codex

            def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag, on_text=None, on_thinking=None):
                return codex.CodexForkTalker(None, mdl, text(call), on_sentence, on_end, log=lg, on_tool=on_tool,
                                             on_usage=on_usage, on_tag=on_tag, cwd=str(pathlib.Path.home()),
                                             extra=codex.mcp_config("sessions", argv, env))
            return make
        if prov == "agy":
            from ..providers import agy

            def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag, on_text=None, on_thinking=None):
                return agy.AgyTalker(mdl, text(call), on_sentence, on_end, mcp_argv=argv, mcp_env=env,
                                     workspace_root=agy_ws_root, call_id=call, log=lg, on_tool=on_tool,
                                     on_usage=on_usage, on_text=on_text, on_tag=on_tag, on_thinking=on_thinking,
                                     on_session_id=lambda sid: orch.ignore_talker_session("agy", sid),
                                     enable_browser=getattr(cfg.orchestra, "browser", True),
                                     enable_bash=getattr(cfg.orchestra, "bash", True))
            return make

        def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag, on_text=None, on_thinking=None):
            return claude.ForkTalker(claude.orchestra_command(mdl, text(call), argv, tools=claude_tools, env=env),
                                     on_sentence, on_end, log=lg, on_tool=on_tool, on_usage=on_usage,
                                     on_text=on_text, on_tag=on_tag, on_thinking=on_thinking)
        return make
    fallbacks = tuple((f"{p}:{m}", maker(p, m)) for p, m in fallback_talkers(cfg.copy.fallback, log))
    common.update(fallbacks=fallbacks, fallback_hold_s=cfg.copy.fallback_hold_s,
                  provider=provider, model=model, make_for=maker)
    if provider in ("codex", "agy"):
        return orch, br, claude.TalkerConfig(command=None, make=maker(provider, model), **common)
    return orch, br, claude.TalkerConfig(command=lambda call: claude.orchestra_command(model, text(call), argv,
                                                                                       tools=claude_tools, env=env),
                                         **common)


TALKER_PROVIDERS = ("claude", "codex", "agy")


def fallback_talkers(entries, log=lambda *a: None):
    """copy.fallback -> [(provider, model)]: each "provider:model" whose provider can be a talker and whose CLI is on
    this machine; the others are said in the log and left out."""
    import shutil
    out = []
    for e in entries or ():
        prov, _, mdl = str(e).partition(":")
        prov, mdl = prov.strip(), mdl.strip()
        if prov not in TALKER_PROVIDERS or not mdl:
            log(f"copy.fallback: {e!r} is not provider:model with provider {' or '.join(TALKER_PROVIDERS)}; left out")
        elif shutil.which(prov) is None:
            log(f"copy.fallback: {e!r} left out: the {prov} CLI is not on this machine's PATH")
        else:
            out.append((prov, mdl))
    return out
