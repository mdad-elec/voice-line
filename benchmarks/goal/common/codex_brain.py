"""The rivals' language model: the same model family and the same local CLI path as our line's copy (Codex CLI,
`codex exec`, smallest model by default), behind a plain "chat -> reply + tool call" interface that LiveKit's and
Pipecat's LLM plugin seams wrap.

Same call shape as our line's Codex copy (voice_line.providers.codex.turn_config): `--ignore-user-config`, read-only
sandbox, the model's default reasoning, run in the working session's folder (so it can read the project, as our copy
can). Differences, because a framework LLM is stateless per request: `--ephemeral` (nothing saved), the whole chat
rendered as one prompt, and `--output-schema` so the reply comes back as {say, tool}. Codex returns whole messages, not
deltas, exactly as for our copy.

    reply = await think(instructions, turns, tools)       # -> {"say": str, "tool": {"name", "args"} | None, ...}
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import time

import session_door as door

MODEL = os.environ.get("GOAL_MODEL", "gpt-6-luna")
WORKDIR = os.environ.get("WS_DIR") or str(door.GOAL)
LOG = os.environ.get("BRAIN_LOG")
SCHEMA_FILE = door.GOAL / "runtime/brain_schema.json"
SCHEMA = {
    "type": "object",
    "properties": {
        "say": {"type": "string", "description": "What you speak to the caller now. May be empty."},
        "tool": {"anyOf": [{"type": "null"}, {
            "type": "object",
            "properties": {"name": {"type": "string"}, "args_json": {"type": "string", "description": "the tool's arguments as a JSON object"}},
            "required": ["name", "args_json"], "additionalProperties": False}]},
    },
    "required": ["say", "tool"], "additionalProperties": False,
}
if not SCHEMA_FILE.exists():
    SCHEMA_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_FILE.write_text(json.dumps(SCHEMA))


def render(instructions, turns, tools):
    """turns: list of (role, text) with role in caller | me | tool_call | tool_result | note."""
    t = [instructions.strip(), "", "## Tools you can call (one per reply, or none)",
         "These tools are connected and working on this call. You use one by putting it in the `tool` field of your JSON "
         "reply; the call system runs it at once and brings you its result. They are not shell commands and are not in "
         "your own tool list. Never tell the caller a tool is unavailable."]
    for tl in tools:
        props = tl.get("parameters", {}).get("properties", {})
        sig = ", ".join(f"{k}: {v.get('type', 'string')}" for k, v in props.items())
        eg = json.dumps({k: "..." for k in props})
        t.append(f"- {tl['name']}({sig}): {tl.get('description', '')} args_json example: {eg}")
    t += ["", "## The call so far (oldest first)"]
    label = {"caller": "Caller (speech recognition, may be misheard)", "me": "Me (spoken)", "tool_call": "My tool call",
             "tool_result": "Tool result", "note": "Note"}
    for role, text in turns:
        t.append(f"{label.get(role, role)}: {text}")
    t += ["", "## Now", "Reply with JSON only: `say` = the words to speak now (one or two short sentences, or empty), "
          "`tool` = the one tool to call now with args_json, or null. A tool is called by naming it in the `tool` field: the "
          "call system runs it for you right after you reply and gives you its result. You cannot change files yourself; "
          "the session does the work. Do not run shell commands for this reply unless a quick read of the project answers "
          "the caller better."]
    return "\n".join(t)


async def think(instructions, turns, tools, model=None):
    prompt = render(instructions, turns, tools)
    argv = [door.CODEX, "exec", "--ephemeral", "--json", "-m", model or MODEL, "--skip-git-repo-check", "--ignore-user-config",
            "-c", 'sandbox_mode="read-only"', "--output-schema", str(SCHEMA_FILE), "-"]
    t0 = time.time()
    p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.DEVNULL, cwd=WORKDIR, env=door.env(),
                                             start_new_session=True)
    try:
        out, _ = await p.communicate(prompt.encode())
    except asyncio.CancelledError:
        try:
            p.kill()
        except ProcessLookupError:
            pass
        raise
    text, usage = None, None
    for ln in out.decode(errors="replace").splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        it = e.get("item") or {}
        if e.get("type") == "item.completed" and it.get("type") == "agent_message":
            text = it.get("text")
        elif e.get("type") == "turn.completed":
            usage = e.get("usage")
    reply = {"say": "", "tool": None}
    if text:
        try:
            j = json.loads(text)
            reply["say"] = (j.get("say") or "").strip()
            tl = j.get("tool")
            if isinstance(tl, dict) and tl.get("name"):
                try:
                    args = json.loads(tl.get("args_json") or "{}")
                except ValueError:
                    args = {"message": tl.get("args_json")}
                reply["tool"] = {"name": tl["name"], "args": args if isinstance(args, dict) else {"value": args}}
        except ValueError:
            reply["say"] = text.strip()
    reply["secs"] = round(time.time() - t0, 2)
    reply["usage"] = usage
    if LOG:
        with open(LOG, "a") as f:
            f.write(json.dumps({"t": t0, "secs": reply["secs"], "turns": len(turns), "say": reply["say"],
                                "tool": reply["tool"], "usage": usage, "offered": [t["name"] for t in tools]}) + "\n")
    return reply
