"""Offline check of Rival P's brain seam: fake think + fake session door, no audio, no model, no Codex.

Drives [user aggregator, CodexLLM, Tap, assistant aggregator] in a real PipelineWorker: a caller message -> the brain
(fake) answers with say + send_to_session -> Pipecat runs the async tool -> progress (is_final=False) and final results
re-run the brain; then a proactive LLMMessagesAppendFrame; then check_session. Prints the brain's inputs and the events.
"""
import asyncio
import json
import os
import pathlib
import sys

OUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else str(pathlib.Path(__file__).resolve().parents[2] / "runtime/offline/pc"))
OUT.mkdir(parents=True, exist_ok=True)
for f in OUT.glob("*.jsonl"):
    f.unlink()
os.environ["RUN"] = str(OUT)
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import bot  # noqa: E402
from bot import RT, codex_brain  # noqa: E402

CALLS = []


async def fake_think(instructions, turns, tools, model=None):
    CALLS.append({"instr_tail": instructions[-80:], "turns": list(turns), "tools": [t["name"] for t in tools]})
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

from pipecat.frames.frames import LLMMessagesAppendFrame  # noqa: E402
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402


async def main():
    context = LLMContext(tools=bot.tools_schema())
    ua, aa = LLMContextAggregatorPair(context)
    worker = PipelineWorker(Pipeline([ua, bot.CodexLLM(), bot.Tap(), aa]), params=PipelineParams())
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    run = asyncio.create_task(runner.run())
    await asyncio.sleep(1.0)
    await worker.queue_frames([LLMMessagesAppendFrame([{"role": "user", "content": "please list the files"}], run_llm=True)])
    await asyncio.sleep(3.0)
    await worker.queue_frames([LLMMessagesAppendFrame([{"role": "system", "content": "The session finished work on: x. Its final message: done"}], run_llm=True)])
    await asyncio.sleep(1.5)
    await worker.queue_frames([LLMMessagesAppendFrame([{"role": "user", "content": "what is it doing"}], run_llm=True)])
    await asyncio.sleep(2.0)
    await runner.cancel()
    try:
        await asyncio.wait_for(run, 5)
    except Exception:
        pass
    for i, c in enumerate(CALLS):
        print(f"--- brain call {i}: tools={c['tools']} instr_tail={c['instr_tail']!r}")
        for r, t in c["turns"]:
            print(f"    {r}: {t[:150]}")
    print("--- events")
    for ln in (OUT / "agent-events.jsonl").read_text().splitlines():
        e = json.loads(ln)
        e.pop("t")
        print("   ", e)


asyncio.run(main())
