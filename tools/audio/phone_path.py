"""A simulated phone between the line and its caller: what comes back into the line's microphone.

SIMULATION ONLY. No recording of any person is used or made. "The caller's" voice is the existing synthetic fixture set
(a folder of labelled synthetic fixture voices, TEST_VOICES; Kokoro TTS voices); the line's own voice is its own text-to-speech.

Downlink: the line's 48 kHz output -> 16 kHz -> Opus (libopus, voip) -> the phone plays it.
Room/phone: the played voice comes back to the phone's microphone after the loop delay D (downlink + phone jitter buffer +
  device output/input + uplink), attenuated to what the phone's own echo canceller leaves: `steady_db` most of the time,
  `burst_db` for `burst_s` after each playback onset that follows >= 0.25 s of quiet (measured on an iPhone on
  2026-11-14: steady -58..-92 dB, onset bursts -18..-48 dB, gate docstring), through a short room reverb.
  D drifts slowly (a random walk of `drift_ms`) and may step (`step_ms`), as a phone's adaptive jitter buffer does.
Uplink: mic = echo + the caller's voice + noise floor -> Opus -> 48 kHz -> 16 kHz (as the WebRTC leg does), packet loss filled with
  near-silence (as the leg does for gaps in the phone's timestamps).
"""
from __future__ import annotations

import dataclasses

import av
import numpy as np
import soxr
from scipy.signal import fftconvolve

RATE = 16000


@dataclasses.dataclass
class PathConfig:
    delay_ms: float = 250.0         # total loop delay D as seen by the line (stamps are arrival times)
    steady_db: float = -60.0
    burst_db: float = -25.0
    burst_s: float = 0.5
    rt60: float = 0.3
    drift_ms: float = 15.0
    step_ms: float = 0.0
    loss: float = 0.0               # uplink packet loss (20 ms packets)
    noise_db: float = -70.0         # noise floor at the mic, dBFS
    opus: bool = True
    seed: int = 1

    def label(self):
        return (f"D={self.delay_ms:.0f}ms steady={self.steady_db:.0f}dB burst={self.burst_db:.0f}dB "
                f"rt60={self.rt60}s loss={self.loss:.0%}")


class Opus:
    """One direction of Opus at 16 kHz in, 16 kHz out (libopus decodes at 48 kHz; resampled as the leg does)."""

    def __init__(self, bitrate):
        self.enc = av.CodecContext.create("libopus", "w")
        self.enc.sample_rate, self.enc.layout, self.enc.format = RATE, "mono", "s16"
        self.enc.bit_rate = bitrate
        self.enc.options = {"application": "voip"}
        self.dec = av.CodecContext.create("libopus", "r")
        self.rs = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        self.pending = np.zeros(0, np.int16)
        self.out = np.zeros(0, np.int16)
        self.pts = 0

    def run(self, x: np.ndarray, drop=lambda: False) -> np.ndarray:
        """int16 in, the same number of int16 out (delayed by the codec; the first call returns leading silence)."""
        self.pending = np.concatenate([self.pending, x])
        while len(self.pending) >= 320:
            blk, self.pending = self.pending[:320], self.pending[320:]
            f = av.AudioFrame.from_ndarray(blk.reshape(1, -1), format="s16", layout="mono")
            f.sample_rate, f.pts = RATE, self.pts
            self.pts += 320
            for p in self.enc.encode(f):
                if drop():
                    self.out = np.concatenate([self.out, np.random.randint(-4, 5, 320).astype(np.int16)])
                    continue
                for g in self.dec.decode(p):
                    for h in self.rs.resample(g):
                        self.out = np.concatenate([self.out, h.to_ndarray().reshape(-1).astype(np.int16)])
        n = len(x)
        if len(self.out) < n:
            self.out = np.concatenate([np.zeros(n - len(self.out), np.int16), self.out])
        y, self.out = self.out[:n], self.out[n:]
        return y


class PhonePath:
    def __init__(self, cfg: PathConfig):
        self.cfg = cfg
        self.rng = np.random.default_rng(cfg.seed)
        self.down = Opus(64000) if cfg.opus else None
        self.up = Opus(32000) if cfg.opus else None
        self.played = np.zeros(RATE * 600, np.float32)     # what the phone played, 16 kHz, index = line track clock
        self.n_played = 0
        n = int(cfg.rt60 * RATE)
        tail = self.rng.standard_normal(n) * np.exp(-6.9 * np.arange(n) / max(1, n))
        tail *= 0.5 / np.sqrt(np.sum(tail ** 2) + 1e-12)
        self.ir = np.concatenate([[1.0], np.zeros(int(0.003 * RATE))]).astype(np.float64)
        self.ir = np.concatenate([self.ir, tail])
        self.rev_tail = np.zeros(len(self.ir) - 1)
        self.d = cfg.delay_ms
        self.quiet = RATE                                    # samples of quiet before the current position (delayed source)
        self.burst_left = 0

    # --------------------------------------------------------------------------------------------------- downlink
    def play(self, out16: np.ndarray):
        """The line's output for the next stretch of its track clock (int16 at 16 kHz)."""
        y = self.down.run(out16) if self.down is not None else out16
        n = len(y)
        self.played[self.n_played:self.n_played + n] = y.astype(np.float32) / 32768
        self.n_played += n

    # --------------------------------------------------------------------------------------------------- the mic
    def mic(self, start: int, n: int, caller: np.ndarray | None) -> np.ndarray:
        """The 16 kHz samples the line receives for track positions [start, start + n): the echo of what was played D
        earlier, the caller's voice (already aligned to these positions, float), the noise floor; through the uplink."""
        c = self.cfg
        self.d += self.rng.normal(0, c.drift_ms / 10)
        self.d = float(np.clip(self.d, c.delay_ms - 3 * c.drift_ms, c.delay_ms + 3 * c.drift_ms))
        if c.step_ms and self.rng.random() < 0.004:
            self.d += c.step_ms * (1 if self.rng.random() < .5 else -1)
        lag = int(self.d * RATE / 1000)
        a = start - lag
        src = np.zeros(n, np.float32)
        lo, hi = max(a, 0), max(min(a + n, self.n_played), 0)
        if hi > lo:
            src[lo - a:hi - a] = self.played[lo:hi]
        # the phone's echo canceller: steady leftover, or a burst at a playback onset after quiet
        gain = np.empty(n, np.float32)
        for k in range(0, n, 160):
            seg = src[k:k + 160]
            loud = float(np.sqrt(np.mean(seg ** 2))) > 10 ** (-50 / 20)
            if loud and self.quiet >= int(0.25 * RATE):
                self.burst_left = int(c.burst_s * RATE)
            self.quiet = 0 if loud else self.quiet + len(seg)
            db = c.burst_db if self.burst_left > 0 else c.steady_db
            self.burst_left = max(0, self.burst_left - len(seg))
            gain[k:k + 160] = 10 ** (db / 20)
        echo = fftconvolve(src * gain, self.ir)
        echo[:len(self.rev_tail)] += self.rev_tail
        self.rev_tail = echo[n:].copy()
        x = echo[:n] + self.rng.standard_normal(n) * 10 ** (c.noise_db / 20)
        if caller is not None:
            x = x + caller
        x16 = (np.clip(x, -1, 1) * 32767).astype(np.int16)
        return self.up.run(x16, drop=lambda: self.rng.random() < c.loss) if self.up is not None else x16
