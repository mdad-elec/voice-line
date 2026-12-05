"""Pipecat 1.17.0, local only, for the comparison: SmallWebRTC transport (aiortc), one call at a time.

Framework defaults are kept: the user turn strategies' default (Silero VAD + LocalSmartTurnAnalyzerV3, the bundled
smart-turn v3.2 CPU model), default interruption handling, default VAD parameters.
Ears: common/speech.py Parakeet (the line's model) through Pipecat's SegmentedSTTService interface (the framework's way to run a
non-streaming local recogniser on its VAD segments).
Mouth: Pipecat's own PocketTTSService (the same Pocket TTS 4.0.1 model and alba voice as the line; torch threads 4 as the line).
Brain: common/stub_brain.py as a frame processor in the LLM's place. What the brain is handed is logged (STUB_LOG).
HTTP: POST /api/offer (SDP offer -> answer), GET /ready.
"""
from __future__ import annotations

import asyncio
import io
import os
import pathlib
import sys
import wave

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "common"))
import speech  # noqa: E402
import stub_brain as SB  # noqa: E402

import torch  # noqa: E402

torch.set_num_threads(speech.TTS_THREADS)

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    Frame, LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMRunFrame, LLMTextFrame, TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402
from pipecat.audio.vad.silero import SileroVADAnalyzer  # noqa: E402
from pipecat.services.pocket_tts.tts import PocketTTSService  # noqa: E402
from pipecat.services.stt_service import SegmentedSTTService  # noqa: E402
from pipecat.transports.base_transport import TransportParams  # noqa: E402
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection  # noqa: E402
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport  # noqa: E402
from pipecat.utils.time import time_now_iso8601  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

EARS = speech.Ears()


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


class StubBrain(FrameProcessor):
    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            users = [m for m in frame.context.get_messages() if isinstance(m, dict) and m.get("role") == "user"]
            kind = "turn" if users else "pickup"
            if users:
                c = users[-1].get("content")
                SB.log("turn", c if isinstance(c, str) else str(c), "pc")
            else:
                SB.log("pickup", "", "pc")
            await self.push_frame(LLMFullResponseStartFrame())
            async for tok in SB.astream(kind):
                await self.push_frame(LLMTextFrame(tok))
            await self.push_frame(LLMFullResponseEndFrame())
        else:
            await self.push_frame(frame, direction)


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


async def run_bot(conn: SmallWebRTCConnection):
    transport = SmallWebRTCTransport(webrtc_connection=conn,
                                     params=TransportParams(audio_in_enabled=True, audio_out_enabled=True))
    context = LLMContext()
    user_agg, assistant_agg = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()))
    pipeline = Pipeline([transport.input(), ParakeetSTT(sample_rate=16000), user_agg, StubBrain(), make_tts(), transport.output(),
                         assistant_agg])
    worker = PipelineWorker(pipeline, params=PipelineParams())
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_connected")
    async def _connected(t, c):
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def _gone(t, c):
        await runner.cancel()

    await runner.run()


app = FastAPI()
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
app.add_middleware(CORSMiddleware, allow_origins=[f"http://127.0.0.1:{os.environ.get('PAGES_PORT', '8890')}"], allow_methods=["*"], allow_headers=["*"])
CALLS: dict = {}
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
