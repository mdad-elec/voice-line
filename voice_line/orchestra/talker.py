"""The orchestrator mode's talker (docs/orchestrator.md): its seed, its rules, its pick-up, and the door that stands where
the working session's was. setup() wires the orchestrator, the bridge and the talker's command for the server."""
from __future__ import annotations

import atexit
import pathlib
import sys
import time

from .. import caller
from .. import door as doors
from . import bridge as B
from . import digest as DG
from . import guide as G
from . import index as ix
from . import orchestrator as O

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
               "call do not already hold. Otherwise I reply exactly [silent] and nothing else.)")
PICKUP = ("(call note: the call has started (call {call}). The caller is on the phone now and hears only what I say. "
          "Before they ask, I greet them and tell them what my work did since the last call, from my digests of the "
          "active and recent sessions: the most important first (something finished, failed, opened a PR or was committed "
          "or deployed, background work that came back, work waiting for the caller, what is running now), in two or "
          "three short spoken sentences, naming each piece of work by what it is about; then I offer more. If nothing "
          "happened since then, I say so in a few words.)")
PICKUP_LAST = 30            # lines of the last call record given at pick-up (what the caller heard)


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


def seed(orch, prompt_file=None, since=None, digester=None, digest_tokens=8000, caller_name=""):
    """The talker's instructions, how the CLIs and tools work, the index (the last refresh; never built on the call path
    unless none was built yet), and the digests of the sessions active since `since` (the previous call's end)."""
    prompt = pathlib.Path(prompt_file) if prompt_file else PROMPT
    parts = [caller.with_name(prompt.read_text(), caller_name), G.guide(orch.adapters),
             "## The sessions now\n" + orch.index_text()]
    if digester is not None and since is not None:
        if digester.warmed is not None:
            digester.refresh()          # (incremental: only what was appended since the last background look)
            digester.start_call()
            orch.driven.clear()
            orch.flagged.clear()
            parts.append(digester.render(since, digest_tokens))
        else:
            parts.append("## Active and recent sessions\n(still being read as the line starts: use read_session.)")
    return "\n\n".join(parts)


def last_call_end(calls_dir, call, fallback_s, now=None):
    """When the call before this one ended: its record's last write (its end line); only the files' times are read.
    No earlier call: `fallback_s` ago."""
    now = time.time() if now is None else now
    ends = [p.stat().st_mtime for p in pathlib.Path(calls_dir).glob("call-*.txt") if f"-{call}." not in p.name]
    return max(ends) if ends else now - fallback_s


def pickup(call, calls_dir):
    parts = [PICKUP.format(call=call)]
    earlier = sorted(p for p in pathlib.Path(calls_dir).glob("call-*.txt") if f"-{call}." not in p.name)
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
    orch = O.Orchestrator(pathlib.Path(state) / "orchestra", clis=tuple(cfg.orchestra.clis), on_update=on_update,
                          on_busy=wake, read_turns=cfg.orchestra.read_turns, index_tokens=cfg.orchestra.index_tokens,
                          recent_days=cfg.orchestra.recent_days, quiet_s=cfg.copy.silent_turn_s, inbox_post=inbox_post,
                          attest=cfg.handoff.attest, on_event=on_event)
    sock = pathlib.Path(state) / "orchestra" / "tools.sock"
    br = B.Bridge(orch, sock).start()
    orch.start_refresh()
    hours = cfg.orchestra.digest_hours
    digester = DG.Digester(orch, hours, cfg.orchestra.active_tokens)
    orch.digester = digester
    if on_tool is not None:
        orch.on_tool = on_tool
    warm = DG.Warm(digester, on_update, in_call, watch_s=cfg.orchestra.watch_s, on_tool=orch.on_tool).start()
    atexit.register(warm.close)
    atexit.register(orch.close)          # (the line stops: its runs are interrupted, then killed)
    atexit.register(br.close)
    argv, env = mcp_argv(sock), mcp_env()
    calls = pathlib.Path(state) / "calls"
    common = dict(calls_dir=calls, wake=wake, turn_rule=TURN_RULE, pickup=lambda call: pickup(call, calls),
                  update_head=UPDATE_HEAD, update_rule=UPDATE_RULE, work_busy=orch.busy, show_own_tools=True,
                  session_title=orch.title_of)

    def text(call):
        t0 = time.monotonic()
        since = max(last_call_end(calls, call, hours * 3600), orch.clock() - hours * 3600)
        t = seed(orch, prompt_file, since, digester, cfg.orchestra.digest_tokens, caller_name=cfg.line.caller_name)
        log(f"orchestra seed: {ix.tokens(t)} tokens, built in {time.monotonic() - t0:.2f} s")
        return t
    if provider == "codex":
        from ..providers import codex

        def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag):
            return codex.CodexForkTalker(None, model, text(call), on_sentence, on_end, log=lg, on_tool=on_tool,
                                         on_usage=on_usage, on_tag=on_tag, cwd=str(pathlib.Path.home()),
                                         extra=codex.mcp_config("sessions", argv, env))
        return orch, br, claude.TalkerConfig(command=None, make=make, **common)
    return orch, br, claude.TalkerConfig(command=lambda call: claude.orchestra_command(model, text(call), argv, env=env),
                                         **common)
