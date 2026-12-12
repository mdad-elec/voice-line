"""The orchestrator mode's talker (docs/orchestrator.md): its seed, its rules, its pick-up, and the door that stands where
the working session's was. setup() wires the orchestrator, the bridge and the talker's command for the server."""
from __future__ import annotations

import atexit
import pathlib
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
from . import orchestrator as O
from . import outside as OU
from . import cards as CD
from . import desk as DK
from . import search as SR
from . import tuning

PROMPT = pathlib.Path(__file__).resolve().parent.parent / "prompts" / "orchestra.md"
PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent

# the texts below ride on the caller's messages, on updates and on the pick-up, as in the fork mode (line.py)
TURN_RULE = ("(phone rule: I answer the caller in one short sentence, two at most, never more than three, and my first "
             "sentence comes before any slow tool call. I speak as one voice: my sessions' work is mine (\"I recommend\", "
             "\"working on it\", \"done\"), its questions are mine, asked straight, never a session, agent or "
             "orchestrator as someone else (no \"it's asking\", no \"I told it\"); I name a piece of work by what it is "
             "about, never by handle or id. For running work, urgent words (stop, a correction, an "
             "answer it waits for) go in now; the rest wait for its turn's end. I send the caller's words at once, as they "
             "said them; I read back only to start or fork a session, when I am truly unsure, or for something that cannot "
             "be undone that the caller did not say plainly. I reply exactly [silent] only when there is nothing to say, "
             "never to an ask.)")
UPDATE_HEAD = "(from my work in progress, since the last update. None of it has been spoken on this call.)"
UPDATE_RULE = ("(I speak only if the caller would want to hear it now, in my own voice: the answer to something they asked "
               "for, work finished, failed or stopped, or something they must answer; and only what my sentences on this "
               "call do not already hold. A result comes first, before any other news and unasked: an entry marked WITH A "
               "RESULT, a new file in a watched folder (a review's reply, a report), or an outside Codex run that ended; "
               "I give a faithful, accurate summary of EVERY major finding, fix, verdict, and caveat it concluded (not a "
               "thin cherry-picked fragment), and read its last turn with read_session first whenever the entry is "
               "truncated or shows only an opening. Otherwise I reply exactly [silent] and nothing else.)")
PICKUP = ("(call note: the call has started (call {call}). The caller is on the phone now and hears only what I say. "
          "Before they ask, I greet them and tell them what is new since the last call they heard, from the head of my "
          "seed («New since the last call you heard»), in its order: replies and reports written to the watched folders and "
          "work that finished WITH A RESULT first, then work waiting on them, work that failed, work that stopped "
          "unfinished (when it stopped and what was left), what else finished, then what is running now; naming each piece "
          "of work by what it is about, then I offer more. When multiple jobs finished, I open with ONE headline sentence "
          "naming ALL of them before going through each in turn, so none gets buried. For finished work WITH A RESULT: if "
          "its excerpt is marked truncated or ends with '…', I call read_session for its last turn FIRST, then give a "
          "crisp, faithful spoken summary in plain prose (no markdown bold, no bullets, no backticks; 2 to 4 sentences per "
          "job) covering every major fix, finding, verdict, and open caveat — never omit a finished job or reduce a "
          "multi-part report to a misleading fragment. Only when every list there says none do I say "
          "nothing new happened. \"Nothing is running\" never stands alone: if work stopped unfinished, I say so in the "
          "same breath.)")
PICKUP_LAST = 30            # lines of the last call record given at pick-up (what the caller heard)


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
    parts = [caller.with_name(prompt.read_text(), caller_name), G.guide(orch.adapters),
             "## The sessions now\n" + orch.index_text()]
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


def was_heard(path):
    """Did the caller hear anything of this call (a sentence of mine sounded)? A call that dropped before the pick-up
    sounded told him nothing: what is new is counted from the call before it."""
    try:
        with open(path, errors="replace") as f:
            return any("  I said: " in ln for ln in f)
    except OSError:
        return False


def last_call_end(calls_dir, call, fallback_s, now=None):
    """When the last call the caller heard ended: its record's last write (its end line). Calls in which nothing of
    mine sounded are skipped. None heard: `fallback_s` ago."""
    now = time.time() if now is None else now
    ps = sorted((p for p in pathlib.Path(calls_dir).glob("call-*.txt") if f"-{call}." not in p.name),
                key=lambda p: p.stat().st_mtime, reverse=True)
    end = next((p.stat().st_mtime for p in ps if was_heard(p)), None)
    return end if end is not None else now - fallback_s


def pickup(call, calls_dir):
    parts = [PICKUP.format(call=call)]
    earlier = [p for p in sorted(pathlib.Path(calls_dir).glob("call-*.txt")) if f"-{call}." not in p.name and was_heard(p)]
    if earlier:
        heard = [ln for ln in earlier[-1].read_text().splitlines() if "  I heard:" in ln or "  I said:" in ln]
        if heard:
            parts.append("My last call with the caller, what was heard:\n" + "\n".join(heard[-PICKUP_LAST:]))
    return "\n\n".join(parts)


def mcp_argv(sock):
    return [sys.executable, "-m", "voice_line.orchestra.mcp_server", "--socket", str(sock)]


def mcp_env():
    """The MCP server imports this package from where the line runs it (an install or a checkout)."""
    return {"PYTHONPATH": str(PACKAGE_ROOT)}


def setup(cfg, state, provider, model, *, wake, on_update, log=lambda *a: None, prompt_file=None, inbox_post=None,
          in_call=lambda: False, on_tool=None, on_event=None):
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
                          attest=cfg.handoff.attest, on_event=on_event,
                          follow=(FW.Follow(pathlib.Path(state) / "orchestra" / "follow", log=log)
                                  if windows == "log" else None), desk=desk)
    orch.memory_on, orch.verify_on = cfg.orchestra.memory, cfg.orchestra.verify
    orch.adopt_runs = cfg.orchestra.adopt_runs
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
                  session_title=orch.title_of, pre_turn=orch.fresh_check if cfg.orchestra.verify else None)

    def text(call):
        t0 = time.monotonic()
        since = max(last_call_end(calls, call, hours * 3600), orch.clock() - hours * 3600)
        t = seed(orch, prompt_file, since, digester, cfg.orchestra.digest_tokens, caller_name=cfg.line.caller_name,
                 cards=seed_cards, calls_dir=calls, call=call)
        log(f"orchestra seed: {ix.tokens(t)} tokens, built in {time.monotonic() - t0:.2f} s")
        return t
    claude_tools = claude.ORCHESTRA_TOOLS if getattr(cfg.orchestra, "bash", True) else claude.READ_TOOLS

    def maker(prov, mdl):
        if prov == "codex":
            from ..providers import codex

            def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag):
                return codex.CodexForkTalker(None, mdl, text(call), on_sentence, on_end, log=lg, on_tool=on_tool,
                                             on_usage=on_usage, on_tag=on_tag, cwd=str(pathlib.Path.home()),
                                             extra=codex.mcp_config("sessions", argv, env))
            return make

        def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag):
            return claude.ForkTalker(claude.orchestra_command(mdl, text(call), argv, tools=claude_tools, env=env),
                                     on_sentence, on_end, log=lg, on_tool=on_tool, on_usage=on_usage, on_tag=on_tag)
        return make
    fallbacks = tuple((f"{p}:{m}", maker(p, m)) for p, m in fallback_talkers(cfg.copy.fallback, log))
    common.update(fallbacks=fallbacks, fallback_hold_s=cfg.copy.fallback_hold_s)
    if provider == "codex":
        return orch, br, claude.TalkerConfig(command=None, make=maker("codex", model), **common)
    return orch, br, claude.TalkerConfig(command=lambda call: claude.orchestra_command(model, text(call), argv,
                                                                                       tools=claude_tools, env=env),
                                         **common)


TALKER_PROVIDERS = ("claude", "codex")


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
