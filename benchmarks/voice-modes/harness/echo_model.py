"""Streaming simulated-speaker echo mixer (DESIGN.md §10.2).

Mixes the product's output (Bench Speaker) back into its microphone (Bench Mic):
  - Propagation delay: 40 ms
  - Attenuation: -25 dB (`soft`: laptop on a desk) or -10 dB (`loud`: phone on loudspeaker)
  - Short room impulse response modeled after `tools/audio/phone_path.py` (direct impulse + 3 ms gap +
    exponentially decaying RT60 = 0.25 s diffuse tail, deterministic seed).

The echo enters at the microphone BEFORE whatever echo canceller the product runs, giving every stack
its fair chance to cancel its own playback.
"""
from __future__ import annotations

import numpy as np
from scipy.signal import fftconvolve

RATE = 16000


def room_ir(rate: int = RATE, rt60: float = 0.25, seed: int = 7) -> np.ndarray:
    """Deterministic short room impulse response matching `tools/audio/phone_path.py`'s model."""
    rng = np.random.default_rng(seed)
    n = max(1, int(round(rt60 * rate)))
    tail = rng.standard_normal(n) * np.exp(-6.9 * np.arange(n) / n)
    tail *= 0.5 / (float(np.sqrt(np.sum(tail ** 2))) + 1e-12)
    ir = np.concatenate([[1.0], np.zeros(int(round(0.003 * rate))), tail]).astype(np.float32)
    # Normalize total energy so gain_db controls RMS echo level predictably
    ir /= float(np.sqrt(np.sum(ir ** 2))) + 1e-12
    return ir


class EchoMixer:
    """Block-streaming causal delay + room-IR echo generator."""

    def __init__(
        self,
        *,
        delay_ms: float = 40.0,
        gain_db: float = -25.0,
        rate: int = RATE,
        rt60: float = 0.25,
        seed: int = 7,
    ):
        self.delay_ms = float(delay_ms)
        self.gain_db = float(gain_db)
        self.gain = float(10.0 ** (self.gain_db / 20.0))
        self.rate = int(rate)
        self.delay_samples = max(0, int(round(self.delay_ms * self.rate / 1000.0)))
        self.ir = room_ir(rate=self.rate, rt60=rt60, seed=seed)
        self._delay_buf = np.zeros(self.delay_samples, np.float32)
        self._overlap = np.zeros(len(self.ir) - 1, np.float32)

    def process(self, speaker_block: np.ndarray) -> np.ndarray:
        """Transform a mono float32 speaker block into the echo block to add to the microphone bus."""
        x = np.asarray(speaker_block, np.float32).reshape(-1)
        n = len(x)
        if n == 0:
            return x
        if self.delay_samples > 0:
            cat = np.concatenate([self._delay_buf, x])
            delayed = cat[:n]
            self._delay_buf = cat[n:n + self.delay_samples].copy()
        else:
            delayed = x
        conv = fftconvolve(delayed * self.gain, self.ir).astype(np.float32)
        acc = np.zeros(max(len(conv), len(self._overlap)), np.float32)
        acc[:len(conv)] = conv
        acc[:len(self._overlap)] += self._overlap
        out = acc[:n].copy()
        self._overlap = acc[n:].copy()
        return out

    def reset(self) -> None:
        self._delay_buf.fill(0.0)
        self._overlap.fill(0.0)
