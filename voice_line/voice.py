"""The line's own voice, made and taken back out: Kyutai Pocket TTS (`Mouth`, one generation at a time) and the echo
reference (`Echo`): the microphone with the line's voice removed by the WebRTC AEC3 canceller (echo.py), its reference
placed on the page's own audio clock. The audio shell (audio.py) and the streaming voice (speech.py) use both."""
from __future__ import annotations

import pathlib
import threading
import time

import numpy as np

from . import config

HERE = pathlib.Path(__file__).resolve().parent
# voices whose recordings allow business use: voice-donations = CC0 (marius, javert), alba = CC BY 4.0, VCTK = CC BY 4.0.
# NOT offered: jean (EARS) and cosette (Expresso) are CC BY-NC: non-commercial only (kyutai/tts-voices README, read 2026-11-12).
VOICES = ("marius", "javert", "alba", "fantine", "eponine", "azelma", "anna", "vera", "charles", "paul", "george", "mary", "jane")
TTS_THREADS = config.settings().speech.threads
TTS_TEMP = config.settings().speech.temp
TTS_DECODE_STEPS = config.settings().speech.sampler_decode_steps
SECOND_MODEL_DIR = pathlib.Path(config.settings().models.parakeet_dir)


# ---------------------------------------------------------------------------------------------------------- the mouth
class Mouth:
    """Kyutai Pocket TTS (MIT code, CC-BY 4.0 weights) on this machine's CPU. One generation at a time."""

    def __init__(self):
        self.model = None
        self.states = {}
        self.lock = threading.Lock()
        self.cache = {}             # (voice, text) -> float32 at self.rate: fixed lines made once
        self.rate = 24000

    def load(self, voice):
        with self.lock:
            if self.model is None:
                import torch
                from pocket_tts import TTSModel
                torch.set_num_threads(TTS_THREADS)
                self.model = TTSModel.load_model(temp=TTS_TEMP, sampler_decode_steps=TTS_DECODE_STEPS)
                self.rate = int(self.model.sample_rate)
            if voice not in self.states:
                self.states[voice] = self.model.get_state_for_audio_prompt(voice)
        return self

    def generate(self, text, voice, stop=None):
        """Blocking generator of float32 chunks (~80 ms each)."""
        self.load(voice)
        with self.lock:
            for ch in self.model.generate_audio_stream(self.states[voice], text, stop=stop):
                yield ch.detach().cpu().numpy().astype(np.float32).reshape(-1)

    def whole(self, text, voice):
        return np.concatenate(list(self.generate(text, voice)))

    def touch(self, voice, nonblocking=False):
        """Synthesize a single ~80 ms chunk to keep loaded TTS weights paged into RAM; returns True if run."""
        if self.model is None or voice not in self.states:
            return False
        if not self.lock.acquire(blocking=not nonblocking):
            return False
        try:
            stop = threading.Event()
            for _ in self.model.generate_audio_stream(self.states[voice], "Ok.", stop=stop):
                stop.set()
                break
            return True
        finally:
            self.lock.release()


MOUTH = Mouth()


# ---------------------------------------------------------------------------------------------------------- the echo
class Echo:
    """The mic with our own voice removed. The reference is a timeline on the PAGE's audio clock: the page reports when
    each chunk is scheduled to play (`place`), and every mic frame carries the same clock, so the reference for a moment
    is in place before that moment's mic audio is processed (one ordered socket)."""

    N = 16000 * 120

    def __init__(self):
        from . import echo
        self.c = echo.Canceller()
        self.far = np.zeros(self.N, dtype=np.float32)
        self.pos = None             # mic position in samples on the page's clock
        self.next = {}              # pid -> where its next chunk goes
        self.far_end = 0
        self.e_in = self.e_out = 0.0
        self.active_frames = 0
        self.cost = 0.0
        self.frames = 0

    def place(self, pid, at_ms, ref):
        idx = int(at_ms * 16)
        nxt = self.next.get(pid)
        if nxt is not None and abs(idx - nxt) <= 240:
            idx = nxt               # chunks of one line are played back to back
        n = len(ref)
        if self.pos is not None and idx + n <= self.pos:
            return                  # the mic is already past it
        a = idx % self.N
        if a + n <= self.N:
            self.far[a:a + n] = ref
        else:
            k = self.N - a
            self.far[a:], self.far[:n - k] = ref[:k], ref[k:]
        self.next[pid] = idx + n
        self.far_end = max(self.far_end, idx + n)

    def cut(self, at_ms):
        """Playback was stopped at this moment on the page's clock: nothing of ours sounds after it."""
        idx = int(at_ms * 16)
        n = min(self.N, self.far_end - idx)
        if n > 0:
            a = idx % self.N
            if a + n <= self.N:
                self.far[a:a + n] = 0
            else:
                self.far[a:] = 0
                self.far[:n - (self.N - a)] = 0
        self.far_end = min(self.far_end, idx)
        self.next.clear()

    def process(self, ctx_ms, pcm: bytes) -> bytes:
        t0 = time.perf_counter()
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        n = len(x) - len(x) % 160
        est = int(ctx_ms * 16) - len(x)
        if self.pos is None or est > self.pos + 1600 or est < self.pos - 16000:
            if self.pos is not None and est > self.pos:
                skip = min(est - self.pos, self.N)
                if skip >= self.N:
                    self.far[:] = 0
                else:
                    a = self.pos % self.N
                    if a + skip <= self.N:
                        self.far[a:a + skip] = 0
                    else:
                        self.far[a:] = 0
                        self.far[:skip - (self.N - a)] = 0
            self.pos = est          # first frame, a hole, or the clock was reset
        out = x.copy()
        for k in range(0, n, 160):
            a = (self.pos + k) % self.N
            if a + 160 <= self.N:
                f = self.far[a:a + 160].copy()
                self.far[a:a + 160] = 0
            else:
                f = np.concatenate([self.far[a:], self.far[:160 - (self.N - a)]])
                self.far[a:] = 0
                self.far[:160 - (self.N - a)] = 0
            self.c.far(f)
            out[k:k + 160] = self.c.near(x[k:k + 160])
            if float(np.abs(f).max()) > 0.01:
                self.e_in += float(np.sum(x[k:k + 160] ** 2))
                self.e_out += float(np.sum(out[k:k + 160] ** 2))
                self.active_frames += 1
        self.pos += len(x)
        self.frames += 1
        self.cost += time.perf_counter() - t0
        return (np.clip(out, -1, 1) * 32767).astype("<i2").tobytes()

    def report(self):
        erle = 10 * np.log10(self.e_in / self.e_out) if self.e_in > 0 and self.e_out > 0 else None
        return {"voice_removed_db": None if erle is None else round(float(erle), 1), "secs_voice_playing": round(self.active_frames / 100, 1),
                "cpu_ms_per_40ms_frame": round(self.cost / max(1, self.frames) * 1000, 2)}
