"""Rival P: Pipecat 1.17.0, local only, as an "eyes and hands" voice agent on a Codex working session.

Ears, mouth, turn-taking: unchanged from the earlier comparison (stacks/pc/bot.py): SmallWebRTC transport, Parakeet as a
SegmentedSTTService, Pipecat's PocketTTSService, the user turn strategies' default (Silero VAD + LocalSmartTurnAnalyzerV3),
default interruption handling. HTTP: POST /api/offer, GET /ready on 127.0.0.1:8870.

Brain: CodexLLM, an LLMService subclass (as services/openai/base_llm.py is built): on each LLMContextFrame it turns the
context's messages into the shared brain's `turns`, calls goal/common/codex_brain.think(system_instruction, turns, tools),
pushes LLMFullResponseStartFrame / LLMTextFrame(say) / LLMFullResponseEndFrame, and runs the tool call through
LLMService.run_function_calls. system_instruction is the service's composed instruction: rival_tools.INSTRUCTIONS plus
what Pipecat itself appends while an async tool is registered (AsyncToolLLMExtension's ASYNC_TOOL_INSTRUCTIONS), exactly
what Pipecat would send any LLM. Tools offered are rival_tools.TOOLS (none when the context's tool_choice is "none").

Tools, the documented Pipecat way (FunctionSchema with a handler, advertised in the LLMContext's ToolsSchema, auto-registered):
  send_to_session  @tool_options(cancel_on_interruption=False): an async function call (the conversation is not held).
                   Posts the message; reports "Passed on ..." and each progress item of rival_tools.follow() with
                   result_callback(x, properties=FunctionCallResultProperties(is_final=False)); the final item with
                   result_callback(text).
  check_session    plain (default options) handler: result_callback(rival_tools.check()).
Proactive speech: rival_tools.watch_unclaimed(on_done); on_done queues LLMMessagesAppendFrame([...], run_llm=True).
Greeting: at client connect a system message is added to the context and LLMRunFrame queued (Pipecat examples' pattern).

Events: $RUN/agent-events.jsonl (heard, tool_call, tool_result, progress, proactive, say, interrupted).
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import pathlib
import sys
import time
import uuid
import wave

import numpy as np

_HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(_HERE.parents[3] / "common"))      # voice-compare/common: speech.py
sys.path.insert(0, str(_HERE.parents[2] / "common"))      # voice-compare/goal/common: brain, tools, door
import speech  # noqa: E402
import codex_brain  # noqa: E402
import rival_tools as RT  # noqa: E402

import torch  # noqa: E402

torch.set_num_threads(int(os.environ.get("TTS_THREADS", "4")))

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema  # noqa: E402
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema  # noqa: E402
from pipecat.adapters.llm.schemas.direct_function import tool_options  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    BotStartedSpeakingFrame, BotStoppedSpeakingFrame, Frame, FunctionCallFromLLM, FunctionCallResultProperties,
    InterruptionFrame, LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMMessagesAppendFrame,
    LLMRunFrame, LLMTextFrame, TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402
from pipecat.audio.vad.silero import SileroVADAnalyzer  # noqa: E402
from pipecat.services.llm_service import FunctionCallParams, LLMService  # noqa: E402
from pipecat.services.settings import LLMSettings  # noqa: E402
from pipecat.services.pocket_tts.tts import PocketTTSService  # noqa: E402
from pipecat.services.stt_service import SegmentedSTTService  # noqa: E402
from pipecat.transports.base_transport import TransportParams  # noqa: E402
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection  # noqa: E402
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport  # noqa: E402
from pipecat.utils.time import time_now_iso8601  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

EARS = speech.Ears()
GREET = "The call has started. Greet the caller once, in one short sentence, at the start of the call only; never greet again."
EVENTS = os.path.join(os.environ.get("RUN", str(_HERE.parent)), "agent-events.jsonl")


def ev(k, **kw):
    with open(EVENTS, "a") as f:
        f.write(json.dumps({"t": time.time(), "k": k, **kw}) + "\n")


# ---------------------------------------------------------------------------------------------- ears and mouth (as before)
class ParakeetSTT(SegmentedSTTService):
    async def run_stt(self, audio: bytes):
        with wave.open(io.BytesIO(audio)) as w:
            rate, pcm = w.getframerate(), w.readframes(w.getnframes())
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if rate != 16000:
            import soxr
            x = soxr.resample(x, rate, 16000).astype(np.float32)
        text = await asyncio.get_running_loop().run_in_executor(None, EARS.text, x)
        if text:
            yield TranscriptionFrame(text, "caller", time_now_iso8601())


import pipecat.services.pocket_tts.tts as _ptts  # noqa: E402

_load_model, _MODELS = _ptts.TTSModel.load_model, {}


def _cached_load_model(**kw):
    """One Pocket TTS model per process (loaded at start-up), a fresh PocketTTSService per call."""
    key = repr(sorted(kw.items()))
    if key not in _MODELS:
        _MODELS[key] = _load_model(**kw)
    return _MODELS[key]


_ptts.TTSModel.load_model = staticmethod(_cached_load_model)


def make_tts():
    return PocketTTSService(settings=PocketTTSService.Settings(voice=speech.VOICE))


# ---------------------------------------------------------------------------------------------- brain
def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return "" if content is None else str(content)


def to_turns(messages) -> list[tuple[str, str]]:
    """Pipecat's universal (OpenAI-shaped) context messages -> the shared brain's (role, text) turns. Async-tool
    messages (role tool "started", role developer intermediate/final payloads) are passed as Pipecat wrote them."""
    names: dict[str, str] = {}
    out = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        text = _text(m.get("content")).strip()
        if role == "user" and text:
            out.append(("caller", text))
        elif role == "assistant":
            if text:
                out.append(("me", text))
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                names[tc.get("id", "")] = fn.get("name", "")
                out.append(("tool_call", f"{fn.get('name')}({fn.get('arguments', '{}')})"))
        elif role == "tool":
            out.append(("tool_result", f"{names.get(m.get('tool_call_id', ''), 'tool')}: {text}"))
        elif role in ("system", "developer") and text:
            out.append(("note", text))
    return out


class CodexLLM(LLMService):
    def __init__(self, **kw):
        super().__init__(settings=LLMSettings(
            model=codex_brain.MODEL, system_instruction=RT.INSTRUCTIONS, temperature=None, max_tokens=None, top_p=None,
            top_k=None, frequency_penalty=None, presence_penalty=None, seed=None, filter_incomplete_user_turns=False,
            user_turn_completion_config=None), **kw)
        self._heard = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            try:
                await self.push_frame(LLMFullResponseStartFrame())
                await self.start_processing_metrics()
                await self._process_context(frame.context)
            finally:
                await self.stop_processing_metrics()
                await self.push_frame(LLMFullResponseEndFrame())
        else:
            await self.push_frame(frame, direction)

    async def _process_context(self, context: LLMContext):
        messages = context.get_messages()
        users = [m for m in messages if isinstance(m, dict) and m.get("role") == "user"]
        for m in users[self._heard:]:
            ev("heard", text=_text(m.get("content")))
        self._heard = len(users)
        offered = set()
        ts = context.tools
        if isinstance(ts, ToolsSchema):
            offered = {t.name for t in ts.standard_tools}
        tools = [] if context.tool_choice == "none" else [t for t in RT.TOOLS if t["name"] in offered]
        r = await codex_brain.think(self._settings.system_instruction or RT.INSTRUCTIONS, to_turns(messages), tools)
        if r["say"]:
            await self._push_llm_text(r["say"])
        tl = r.get("tool")
        if tl and tl["name"] in {t["name"] for t in tools}:
            await self.run_function_calls([FunctionCallFromLLM(function_name=tl["name"], tool_call_id="call_" + uuid.uuid4().hex[:12],
                                                               arguments=tl["args"], context=context)])


class Tap(FrameProcessor):
    """Between the LLM and TTS: logs the text handed to TTS and interruptions of the bot's speech. Passes everything."""

    def __init__(self):
        super().__init__()
        self.bot_speaking = False
        self.buf: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMTextFrame):
            self.buf.append(frame.text)
        elif isinstance(frame, LLMFullResponseEndFrame) and self.buf:
            ev("say", text="".join(self.buf))
            self.buf = []
        elif isinstance(frame, BotStartedSpeakingFrame):
            self.bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self.bot_speaking = False
        elif isinstance(frame, InterruptionFrame) and self.bot_speaking:
            ev("interrupted")
        await self.push_frame(frame, direction)


# ---------------------------------------------------------------------------------------------- tools
@tool_options(cancel_on_interruption=False)
async def send_to_session(params: FunctionCallParams):
    message = str(params.arguments.get("message", ""))
    ev("tool_call", name="send_to_session", args={"message": message})
    res = await asyncio.to_thread(RT.send, message)
    if res.startswith("Could not"):
        ev("tool_result", name="send_to_session", text=res)
        await params.result_callback(res)
        return
    ev("progress", text=res, first=True)
    await params.result_callback(res, properties=FunctionCallResultProperties(is_final=False))
    async for kind, text in RT.follow(message):
        if kind == "progress":
            ev("progress", text=text)
            await params.result_callback(text, properties=FunctionCallResultProperties(is_final=False))
        else:
            ev("tool_result", name="send_to_session", text=text)
            await params.result_callback(text)
            return


async def check_session(params: FunctionCallParams):
    ev("tool_call", name="check_session", args={})
    text = await asyncio.to_thread(RT.check)
    ev("tool_result", name="check_session", text=text)
    await params.result_callback(text)


HANDLERS = {"send_to_session": send_to_session, "check_session": check_session}


def tools_schema() -> ToolsSchema:
    return ToolsSchema(standard_tools=[
        FunctionSchema(name=t["name"], description=t["description"], properties=t["parameters"]["properties"],
                       required=t["parameters"].get("required", []), handler=HANDLERS[t["name"]]) for t in RT.TOOLS])


# ---------------------------------------------------------------------------------------------- one call
async def run_bot(conn: SmallWebRTCConnection):
    transport = SmallWebRTCTransport(webrtc_connection=conn,
                                     params=TransportParams(audio_in_enabled=True, audio_out_enabled=True))
    context = LLMContext(tools=tools_schema())
    user_agg, assistant_agg = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()))
    pipeline = Pipeline([transport.input(), ParakeetSTT(sample_rate=16000), user_agg, CodexLLM(), Tap(), make_tts(),
                         transport.output(), assistant_agg])
    worker = PipelineWorker(pipeline, params=PipelineParams())
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    watcher: list[asyncio.Task] = []

    async def on_done(text):
        ev("proactive", text=text)
        await worker.queue_frames([LLMMessagesAppendFrame([{"role": "system", "content": text}], run_llm=True)])

    @transport.event_handler("on_client_connected")
    async def _connected(t, c):
        context.add_message({"role": "system", "content": GREET})
        await worker.queue_frames([LLMRunFrame()])
        watcher.append(asyncio.create_task(RT.watch_unclaimed(on_done), name="watch_unclaimed"))

    @transport.event_handler("on_client_disconnected")
    async def _gone(t, c):
        for w in watcher:
            w.cancel()
        await runner.cancel()

    await runner.run()


app = FastAPI()
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
app.add_middleware(CORSMiddleware, allow_origins=["http://127.0.0.1:8890"], allow_methods=["*"], allow_headers=["*"])
READY = asyncio.Event()


@app.get("/ready")
async def ready():
    return {"ready": READY.is_set()}


@app.post("/api/offer")
async def offer(request: Request):
    j = await request.json()
    conn = SmallWebRTCConnection()
    await conn.initialize(sdp=j["sdp"], type=j["type"])
    asyncio.ensure_future(run_bot(conn))
    return conn.get_answer()


@app.on_event("startup")
async def _startup():
    def load():
        EARS.load()
        tts = make_tts()
        list(tts._model.generate_audio_stream(tts._voice_state, "Ready.", copy_state=True))
    await asyncio.get_running_loop().run_in_executor(None, load)
    READY.set()


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PC_PORT", "8870")), log_level="warning")
