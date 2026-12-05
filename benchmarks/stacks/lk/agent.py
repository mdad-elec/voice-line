"""LiveKit Agents 1.9.0, self-hosted, local only, for the comparison.

Framework defaults are kept except where a default would reach a hosted service:
  turn detection   inference.TurnDetector(version="v1-mini")  (LiveKit's open local model; the default for a self-hosted
                   agent run with `start`, pinned so it can never pick the hosted v1)
  VAD              the session's bundled local Silero VAD (default)
  interruption     mode "vad" (the "adaptive" detector is a hosted LiveKit Inference model; `start` mode also disables it)
  endpointing, preemptive generation, false-interruption resume: framework defaults
Ears and mouth: common/speech.py (the line's models) through LiveKit's STT and TTS plugin interfaces (non-streaming; the framework
wraps them with its own VAD StreamAdapter and sentence StreamAdapter, as for any non-streaming plugin).
Brain: common/stub_brain.py through LiveKit's LLM plugin interface (StubLLM). What the brain is handed is logged at conversation_item_added (user).
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys
import threading
import uuid

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "common"))
import speech  # noqa: E402
import stub_brain as SB  # noqa: E402

from livekit import rtc  # noqa: E402
from livekit.agents import (  # noqa: E402
    Agent, AgentServer, AgentSession, JobContext, JobProcess, TurnHandlingOptions, cli, inference, llm, stt, tts, utils,
)
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions  # noqa: E402

EARS, MOUTH = speech.Ears(), speech.Mouth()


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


class StubLLM(llm.LLM):
    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **kw):
        return _StubStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class _StubStream(llm.LLMStream):
    async def _run(self):
        has_user = any(getattr(i, "role", None) == "user" for i in self.chat_ctx.items)
        rid = uuid.uuid4().hex
        async for tok in SB.astream("turn" if has_user else "pickup"):
            self._event_ch.send_nowait(llm.ChatChunk(id=rid, delta=llm.ChoiceDelta(role="assistant", content=tok)))


class StubAgent(Agent):
    def __init__(self):
        super().__init__(instructions="(stub brain: no model)")

    async def on_enter(self):
        self.session.generate_reply()


def prewarm(proc: JobProcess):
    speech.warm(EARS, MOUTH)


server = AgentServer(setup_fnc=prewarm, num_idle_processes=1)


@server.rtc_session()
async def entrypoint(ctx: JobContext):
    session = AgentSession(
        stt=ParakeetSTT(), llm=StubLLM(), tts=PocketTTS(),
        turn_handling=TurnHandlingOptions(turn_detection=inference.TurnDetector(version="v1-mini"),
                                          interruption={"mode": "vad"}),
    )

    @session.on("conversation_item_added")
    def _added(ev):
        item = ev.item
        if getattr(item, "role", None) == "user":
            SB.log("turn", item.text_content or "", "lk")

    await session.start(agent=StubAgent(), room=ctx.room)
    SB.log("pickup", "", "lk")


if __name__ == "__main__":
    cli.run_app(server)
