"""Rival L: LiveKit Agents 1.9.0, self-hosted, local only, as an "eyes and hands" voice agent on a Codex working session.

Ears, mouth, turn-taking: unchanged from the earlier comparison (stacks/lk/agent.py): Parakeet through the STT plugin
interface, Pocket TTS through the TTS plugin interface, inference.TurnDetector(version="v1-mini"), the bundled Silero
VAD, interruption mode "vad", every other turn option at its default.

Brain: CodexLLM, an llm.LLM plugin. Each request's ChatContext is turned into the shared brain's `turns` and handed to
goal/common/codex_brain.think(rival_tools.INSTRUCTIONS, turns, tools); the reply's `say` is streamed as content and its
`tool` as one llm.FunctionToolCall (the framework executes it and runs the LLM again with the output, as for any LLM).
The tools offered to the brain are the shared rival_tools.TOOLS, minus all of them when the framework asks for
tool_choice="none" (as an OpenAI plugin would send it).

Tools, the documented LiveKit way (https://docs.livekit.io/agents/logic/tools/async/):
  send_to_session(message)  @function_tool with RunContext; ASYNC: posts the message, then the first
                            `await ctx.update(...)` ("Passed on ...") releases the LLM so the agent answers at once;
                            each progress item of rival_tools.follow() is another ctx.update() (added to the chat
                            context and voiced when the agent is idle); the final item is the return value (voiced as
                            a follow-up reply when next idle).
  check_session()           plain @function_tool returning rival_tools.check().
Proactive speech for session work no tool follows: rival_tools.watch_unclaimed(on_done) in a background task,
on_done -> session.generate_reply(instructions=text) (the framework's generic way to speak from outside a turn).
Greeting: on_enter -> session.generate_reply(instructions=GREET).

Events: $RUN/agent-events.jsonl (heard, tool_call, tool_result, progress, proactive, say, interrupted).
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import threading
import time
import uuid

import numpy as np

_HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[3] / "common"))      # voice-compare/common: speech.py
sys.path.insert(0, str(_HERE.parents[2] / "common"))      # voice-compare/goal/common: brain, tools, door
import speech  # noqa: E402
import codex_brain  # noqa: E402
import rival_tools as RT  # noqa: E402

from livekit import rtc  # noqa: E402
from livekit.agents import (  # noqa: E402
    Agent, AgentServer, AgentSession, JobContext, JobProcess, RunContext, TurnHandlingOptions, cli, function_tool,
    inference, llm, stt, tts,
)
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions  # noqa: E402

EARS, MOUTH = speech.Ears(), speech.Mouth()
GREET = "The call has started. Greet the caller once, in one short sentence, at the start of the call only; never greet again."
EVENTS = os.path.join(os.environ.get("RUN", str(_HERE.parent)), "agent-events.jsonl")


def ev(k, **kw):
    with open(EVENTS, "a") as f:
        f.write(json.dumps({"t": time.time(), "k": k, **kw}) + "\n")


# ---------------------------------------------------------------------------------------------- ears and mouth (as before)
class ParakeetSTT(stt.STT):
    def __init__(self):
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))

    async def _recognize_impl(self, buffer, *, language=NOT_GIVEN, conn_options: APIConnectOptions):
        frame = rtc.combine_audio_frames(buffer)
        x = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
        if frame.num_channels > 1:
            x = x.reshape(-1, frame.num_channels).mean(axis=1)
        if frame.sample_rate != 16000:
            import soxr
            x = soxr.resample(x, frame.sample_rate, 16000).astype(np.float32)
        text = await asyncio.get_running_loop().run_in_executor(None, EARS.text, x)
        return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT,
                               alternatives=[stt.SpeechData(language="en", text=text)])


class PocketTTS(tts.TTS):
    def __init__(self):
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=24000, num_channels=1)

    def synthesize(self, text, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS):
        return _PocketStream(tts=self, input_text=text, conn_options=conn_options)


class _PocketStream(tts.ChunkedStream):
    async def _run(self, output_emitter):
        output_emitter.initialize(request_id=uuid.uuid4().hex, sample_rate=24000, num_channels=1, mime_type="audio/pcm")
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        stop = threading.Event()

        def run():
            try:
                for ch in MOUTH.chunks(self._input_text, stop):
                    loop.call_soon_threadsafe(q.put_nowait, (np.clip(ch, -1, 1) * 32767).astype("<i2").tobytes())
            finally:
                loop.call_soon_threadsafe(q.put_nowait, None)

        loop.run_in_executor(None, run)
        try:
            while (b := await q.get()) is not None:
                output_emitter.push(b)
            output_emitter.flush()
        finally:
            stop.set()


# ---------------------------------------------------------------------------------------------- brain
def to_turns(chat_ctx: llm.ChatContext) -> list[tuple[str, str]]:
    """LiveKit chat items -> the shared brain's (role, text) turns. The agent's own instructions (the first system
    message) are dropped: the brain gets them as `instructions`. Any other system/developer message (generate_reply
    instructions, the framework's async-tool reply prompts) is a note."""
    own = RT.INSTRUCTIONS.strip()
    out = []
    for it in chat_ctx.items:
        if it.type == "message":
            text = (it.text_content or "").strip()
            if not text:
                continue
            if it.role in ("system", "developer"):
                if text != own:
                    out.append(("note", text))
            elif it.role == "user":
                out.append(("caller", text))
            elif it.role == "assistant":
                out.append(("me", text + (" [cut off by the caller]" if it.interrupted else "")))
        elif it.type == "function_call":
            out.append(("tool_call", f"{it.name}({it.arguments})"))
        elif it.type == "function_call_output":
            out.append(("tool_result", ("ERROR: " if it.is_error else "") + f"{it.name}: {it.output}"))
    return out


class CodexLLM(llm.LLM):
    @property
    def model(self) -> str:
        return codex_brain.MODEL

    @property
    def provider(self) -> str:
        return "codex-cli"

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, parallel_tool_calls=NOT_GIVEN,
             tool_choice=NOT_GIVEN, extra_kwargs=NOT_GIVEN):
        return _CodexStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options, tool_choice=tool_choice)


class _CodexStream(llm.LLMStream):
    def __init__(self, llm_, *, tool_choice=NOT_GIVEN, **kw):
        super().__init__(llm_, **kw)
        self._tool_choice = tool_choice

    async def _run(self):
        offered = set(llm.ToolContext(self.tools).function_tools.keys()) if self.tools else set()
        tools = [] if self._tool_choice == "none" else [t for t in RT.TOOLS if t["name"] in offered]
        r = await codex_brain.think(RT.INSTRUCTIONS, to_turns(self.chat_ctx), tools)
        rid = uuid.uuid4().hex
        if r["say"]:
            self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", content=r["say"])))
        tl = r.get("tool")
        if tl and tl["name"] in {t["name"] for t in tools}:
            self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", tool_calls=[
                llm.FunctionToolCall(name=tl["name"], arguments=json.dumps(tl["args"]), call_id="call_" + uuid.uuid4().hex[:12])])))


# ---------------------------------------------------------------------------------------------- the agent and its tools
class RivalAgent(Agent):
    def __init__(self):
        super().__init__(instructions=RT.INSTRUCTIONS)

    async def on_enter(self):
        self.session.generate_reply(instructions=GREET)

    async def tts_node(self, text, model_settings):
        """Pass-through to the default TTS node; logs the text handed to TTS."""
        parts: list[str] = []

        async def tee():
            async for t in text:
                parts.append(t)
                yield t
            if parts:
                ev("say", text="".join(parts))

        async for frame in Agent.default.tts_node(self, tee(), model_settings):
            yield frame

    @function_tool(name="send_to_session", description=RT.TOOLS[0]["description"])
    async def send_to_session(self, context: RunContext, message: str) -> str:
        """Pass the caller's request to the coding session.

        Args:
            message: the request in clear words
        """
        ev("tool_call", name="send_to_session", args={"message": message})
        res = await asyncio.to_thread(RT.send, message)
        if res.startswith("Could not"):
            ev("tool_result", name="send_to_session", text=res)
            return res
        ev("progress", text=res, first=True)
        await context.update(res)                       # releases the LLM: the agent answers now
        async for kind, text in RT.follow(message):
            if kind == "progress":
                ev("progress", text=text)
                await context.update(text)              # added to chat context, voiced when idle
            else:
                ev("tool_result", name="send_to_session", text=text)
                return text                             # voiced as a follow-up reply when idle
        return "No result from the session."

    @function_tool(name="check_session", description=RT.TOOLS[1]["description"])
    async def check_session(self, context: RunContext) -> str:
        ev("tool_call", name="check_session", args={})
        text = await asyncio.to_thread(RT.check)
        ev("tool_result", name="check_session", text=text)
        return text


def prewarm(proc: JobProcess):
    speech.warm(EARS, MOUTH)


server = AgentServer(setup_fnc=prewarm, num_idle_processes=1)


@server.rtc_session()
async def entrypoint(ctx: JobContext):
    session = AgentSession(
        stt=ParakeetSTT(), llm=CodexLLM(), tts=PocketTTS(),
        turn_handling=TurnHandlingOptions(turn_detection=inference.TurnDetector(version="v1-mini"),
                                          interruption={"mode": "vad"}),
    )

    @session.on("conversation_item_added")
    def _added(e):
        item = e.item
        if getattr(item, "type", None) != "message":
            return
        if item.role == "user":
            ev("heard", text=item.text_content or "")
        elif item.role == "assistant" and item.interrupted:
            ev("interrupted", text=item.text_content or "")

    await session.start(agent=RivalAgent(), room=ctx.room)

    async def on_done(text):
        ev("proactive", text=text)
        session.generate_reply(instructions=text)

    watcher = asyncio.create_task(RT.watch_unclaimed(on_done), name="watch_unclaimed")

    async def _stop():
        watcher.cancel()

    ctx.add_shutdown_callback(_stop)


if __name__ == "__main__":
    cli.run_app(server)
