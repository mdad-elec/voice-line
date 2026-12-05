"""Offline check of Rival L's brain seam: fake think + fake session door, no audio, no room, no model, no Codex.

1. Drives the CodexLLM stream directly on a hand-built ChatContext (conversion + FunctionToolCall emission).
2. Runs the agent in LiveKit's text-only session (AgentSession without room, session.run(user_input=...), the
   documented testing path): greeting -> caller asks for work -> send_to_session runs as an async tool (ctx.update
   progress, final return) -> proactive generate_reply -> check_session. Prints the brain's inputs and the events.
"""
import asyncio
import json
import os
import pathlib
import sys

OUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else str(pathlib.Path(__file__).resolve().parents[2] / "runtime/offline/lk"))
OUT.mkdir(parents=True, exist_ok=True)
for f in OUT.glob("*.jsonl"):
    f.unlink()
os.environ["RUN"] = str(OUT)
os.environ.setdefault("LIVEKIT_INFERENCE_URL", "http://127.0.0.1:9")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import agent as A  # noqa: E402
from agent import RT, codex_brain, llm  # noqa: E402

CALLS = []


async def fake_think(instructions, turns, tools, model=None):
    CALLS.append({"turns": list(turns), "tools": [t["name"] for t in tools]})
    last = turns[-1] if turns else ("", "")
    if last[0] == "caller" and "files" in last[1] and tools:
        return {"say": "Passing that on.", "tool": {"name": "send_to_session", "args": {"message": "list the files in the project"}}, "secs": 0}
    if last[0] == "caller" and "doing" in last[1] and tools:
        return {"say": "", "tool": {"name": "check_session", "args": {}}, "secs": 0}
    return {"say": f"(reply to {last[0]})", "tool": None, "secs": 0}


def fake_send(message, follow_it=True):
    return "Passed on. The session is starting on it now."


async def fake_follow(message, **kw):
    await asyncio.sleep(0.3)
    yield "progress", "The session is running: ls"
    await asyncio.sleep(0.3)
    yield "final", "The session finished. Its final message: a.txt b.txt"


codex_brain.think = fake_think
RT.send, RT.follow, RT.check = fake_send, fake_follow, lambda: "The session is IDLE (not working)."


async def part1():
    ctx = llm.ChatContext()
    ctx.add_message(role="system", content=RT.INSTRUCTIONS)
    ctx.add_message(role="assistant", content="Hello.")
    ctx.add_message(role="user", content="please list the files")
    agent = A.RivalAgent()
    stream = A.CodexLLM().chat(chat_ctx=ctx, tools=list(agent.tools))
    chunks = [c async for c in stream]
    await stream.aclose()
    print("--- part 1: stream chunks")
    for c in chunks:
        print("   ", c.delta.content, [(t.name, t.arguments) for t in c.delta.tool_calls])
    print("    brain turns:", CALLS[-1]["turns"], "tools:", CALLS[-1]["tools"])


async def part2():
    from livekit.agents import AgentSession
    async with AgentSession(llm=A.CodexLLM()) as session:
        await session.start(A.RivalAgent())
        await asyncio.sleep(0.5)
        r = await session.run(user_input="please list the files")
        print("--- run 1 events:", [type(e).__name__ for e in r.events])
        await asyncio.sleep(3.0)
        A.ev("proactive", text="(test) The session finished work on: x. Its final message: done")
        session.generate_reply(instructions="The session finished work on: x. Its final message: done")
        await asyncio.sleep(1.0)
        r = await session.run(user_input="what is it doing")
        print("--- run 2 events:", [type(e).__name__ for e in r.events])
        await asyncio.sleep(1.0)
        print("--- history")
        for it in session.history.items:
            print("   ", it.type, getattr(it, "role", ""), (getattr(it, "text_content", None) or getattr(it, "output", None) or getattr(it, "arguments", ""))[:120])
    for i, c in enumerate(CALLS):
        print(f"--- brain call {i}: tools={c['tools']}")
        for r_, t in c["turns"]:
            print(f"    {r_}: {t[:150]}")
    print("--- events")
    for ln in (OUT / "agent-events.jsonl").read_text().splitlines():
        e = json.loads(ln)
        e.pop("t")
        print("   ", e)


asyncio.run(part1())
CALLS.clear()
asyncio.run(part2())
