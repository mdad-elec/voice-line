"""The voice line's ears and mouth for the other stacks' plugins (thin wrappers, the same models and settings as the line).

    Ears   NVIDIA Parakeet TDT 0.6B v2, int8 ONNX, through onnx-asr, intra_op_num_threads 3: the reading the line hands to
           its copy. The line also runs Moonshine base as a second reading to cross-check; the other stacks get Parakeet
           only.
    Mouth  Kyutai Pocket TTS 4.0.1, voice alba, torch threads 4, streamed in ~80 ms chunks at 24 kHz, as the line does.

PARAKEET_DIR: the Parakeet folder (benchmarks/env.sh; by default where `voice-line fetch-models` puts it).
"""
from __future__ import annotations

import os
import pathlib
import threading

import numpy as np

PARAKEET_DIR = pathlib.Path(os.path.expanduser(os.environ.get("PARAKEET_DIR", "~/.local/share/voice-line/models/parakeet-v2")))
VOICE = os.environ.get("BENCH_VOICE", "alba")
TTS_THREADS = int(os.environ.get("BENCH_TTS_THREADS", "4"))


class Ears:
    def __init__(self):
        self.m = None
        self.lock = threading.Lock()

    def load(self):
        with self.lock:
            if self.m is None:
                import onnx_asr
                import onnxruntime as ort
                so = ort.SessionOptions()
                so.intra_op_num_threads = 3
                self.m = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v2", str(PARAKEET_DIR), quantization="int8",
                                             sess_options=so)
                self.m.recognize(np.zeros(16000, np.float32), sample_rate=16000)
        return self

    def text(self, x16k: np.ndarray) -> str:
        """Blocking: float32 mono at 16 kHz -> text."""
        self.load()
        with self.lock:
            r = self.m.recognize(np.asarray(x16k, np.float32), sample_rate=16000)
        return (r if isinstance(r, str) else getattr(r, "text", "") or "").strip()


class Mouth:
    rate = 24000

    def __init__(self):
        self.model, self.state = None, None
        self.lock = threading.Lock()

    def load(self):
        with self.lock:
            if self.model is None:
                import torch
                from pocket_tts import TTSModel
                torch.set_num_threads(TTS_THREADS)
                self.model = TTSModel.load_model()
                self.rate = int(self.model.sample_rate)
                self.state = self.model.get_state_for_audio_prompt(VOICE)
        return self

    def chunks(self, text: str, stop: threading.Event | None = None):
        """Blocking generator of float32 chunks at self.rate."""
        self.load()
        with self.lock:
            for ch in self.model.generate_audio_stream(self.state, text, stop=stop):
                if stop is not None and stop.is_set():
                    return
                yield ch.detach().cpu().numpy().astype(np.float32).reshape(-1)


def warm(ears: Ears, mouth: Mouth):
    ears.load()
    mouth.load()
    for _ in mouth.chunks("Ready."):
        pass
