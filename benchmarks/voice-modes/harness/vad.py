"""Silero VAD speech detection for benchmarks/voice-modes (DESIGN.md §5).

Rule (DESIGN.md §5):
  "The agent is 'speaking' when a voice-activity detector holds speech for 200 ms (Silero, the detector this
  line already checks its own state sounds against), and a stretch counts as a reply only if the recogniser
  finds a word in it. Chimes, ticks and state sounds of any product are sounds, not speech."

Works both:
  1. Streaming (`StreamingSpeechWatch`): fed chunks in real time by caller_driver.py for `speaking`/`quiet` cues.
  2. Offline (`speech_stretches` / `sound_stretches`): used by score.py on `rec<N>.wav` ch1.
"""
from __future__ import annotations

import threading
from typing import Callable

import numpy as np

RATE = 16000
VAD_FRAME = 512                 # 32 ms at 16 kHz (Silero v5 native frame size)
VAD_ON = 0.5                    # Silero speech confidence threshold
HOLD_S = 0.20                   # continuous speech duration required to count as speaking (DESIGN.md §5)
HANGOVER_S = 0.30               # short trailing hangover for live cue stability
MERGE_GAP_S = 0.70              # silence >= 0.7 s ends a stretch of agent speech/sound (DESIGN.md §9)
SOUND_DB = -50.0                # any sound above -50 dBFS (includes chimes/ticks; DESIGN.md §9)

_SHARED_LOCK = threading.Lock()
_SHARED_VAD = None


def _load_silero():
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    vad = SileroVADAnalyzer(sample_rate=RATE)
    vad.set_sample_rate(RATE)
    return vad


def make_silero_prob_fn() -> Callable[[np.ndarray], float]:
    """Return a stateful function(frame_512_float32) -> speech confidence [0, 1] backed by Silero VAD."""
    vad = _load_silero()

    def _prob(frame_f32: np.ndarray) -> float:
        pcm = (np.clip(frame_f32, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        return float(np.asarray(vad.voice_confidence(pcm)).reshape(-1)[0])

    def _reset() -> None:
        if hasattr(vad, "reset_states"):
            vad.reset_states()

    _prob.reset = _reset  # type: ignore[attr-defined]
    return _prob


class StreamingSpeechWatch:
    """Real-time Silero speech state tracker for the native caller driver.

    Tracks:
      speaking: bool          True once Silero confidence >= threshold continuously for >= hold_s (200 ms)
      since: float | None     clock time (s) when the current speaking run began (backdated by hold_s)
      last: float | None      clock time (s) of the latest confirmed speech frame
      last_sound: float | None  clock time (s) of any sound > -50 dBFS (includes tones/chimes)
    """

    def __init__(
        self,
        prob_fn: Callable[[np.ndarray], float] | None = None,
        *,
        threshold: float = VAD_ON,
        hold_s: float = HOLD_S,
        hangover_s: float = HANGOVER_S,
        rate: int = RATE,
    ):
        self.prob_fn = prob_fn or make_silero_prob_fn()
        self.threshold = float(threshold)
        self.hold_s = float(hold_s)
        self.hangover_s = float(hangover_s)
        self.rate = int(rate)
        self._buf = np.zeros(0, np.float32)
        self._sample_cursor = 0
        self._run_frames = 0
        self._hold_frames = max(1, int(np.ceil(self.hold_s / (VAD_FRAME / self.rate))))
        self.speaking = False
        self.since: float | None = None
        self.last: float | None = None
        self.last_sound: float | None = None
        self.conf = 0.0

    def feed(self, samples_16k: np.ndarray, stream_t_end: float | None = None) -> None:
        """Feed float32 mono 16 kHz samples. `stream_t_end` is the stream clock at the end of `samples_16k`."""
        x = np.asarray(samples_16k, np.float32).reshape(-1)
        if not len(x):
            return
        self._buf = np.concatenate([self._buf, x]) if len(self._buf) else x.copy()
        n_frames = len(self._buf) // VAD_FRAME
        if not n_frames:
            return
        total_consumed = n_frames * VAD_FRAME
        base_t = (stream_t_end - len(self._buf) / self.rate) if stream_t_end is not None else (self._sample_cursor / self.rate)
        for k in range(n_frames):
            frame = self._buf[k * VAD_FRAME:(k + 1) * VAD_FRAME]
            t_frame_end = base_t + (k + 1) * VAD_FRAME / self.rate
            rms_db = float(20.0 * np.log10(np.sqrt(np.mean(frame ** 2)) + 1e-12))
            if rms_db > SOUND_DB:
                self.last_sound = t_frame_end
            conf = float(self.prob_fn(frame))
            self.conf = conf
            if conf >= self.threshold:
                self._run_frames += 1
                if self._run_frames >= self._hold_frames:
                    if not self.speaking:
                        self.speaking = True
                        self.since = max(0.0, t_frame_end - self._run_frames * (VAD_FRAME / self.rate))
                    self.last = t_frame_end
            else:
                self._run_frames = 0
                if self.speaking and self.last is not None and (t_frame_end - self.last) >= self.hangover_s:
                    self.speaking = False
        self._buf = self._buf[total_consumed:]
        self._sample_cursor += total_consumed

    def snapshot(self) -> dict:
        return {
            "speaking": self.speaking,
            "since": self.since,
            "last": self.last,
            "last_sound": self.last_sound,
            "conf": round(self.conf, 3),
        }


def sound_stretches(
    x_16k: np.ndarray,
    *,
    db_thresh: float = SOUND_DB,
    merge_gap_s: float = MERGE_GAP_S,
    min_run_s: float = 0.08,
    rate: int = RATE,
) -> list[tuple[int, int]]:
    """Sample ranges [(a, b), ...] of ANY sound above `db_thresh` (chimes, ticks, speech)."""
    fr = int(rate * 0.01)  # 10 ms frames
    n = len(x_16k) // fr
    if n <= 0:
        return []
    e = 10.0 * np.log10(np.mean(x_16k[:n * fr].reshape(n, fr) ** 2, axis=1) + 1e-12)
    on = e > db_thresh
    gap_f = int(round(merge_gap_s / 0.01))
    min_f = int(round(min_run_s / 0.01))
    out: list[tuple[int, int]] = []
    start, last = None, None
    for i, v in enumerate(on):
        if v:
            if start is None:
                start = i
            elif (i - last) >= gap_f:
                out.append((start, last + 1))
                start = i
            last = i
    if start is not None:
        out.append((start, last + 1))
    return [(a * fr, b * fr) for a, b in out if (b - a) >= min_f]


def speech_stretches(
    x_16k: np.ndarray,
    *,
    prob_fn: Callable[[np.ndarray], float] | None = None,
    threshold: float = VAD_ON,
    hold_s: float = HOLD_S,
    merge_gap_s: float = MERGE_GAP_S,
    pad_s: float = 0.06,
    rate: int = RATE,
) -> list[tuple[int, int]]:
    """Sample ranges [(a, b), ...] where Silero VAD holds speech continuously for >= hold_s (200 ms),
    merged across silences shorter than `merge_gap_s` (0.7 s).

    Unlike simple RMS energy thresholding, this cleanly rejects chimes, ticks, and working sounds.
    """
    x = np.asarray(x_16k, np.float32).reshape(-1)
    n_frames = len(x) // VAD_FRAME
    if n_frames <= 0:
        return []
    fn = prob_fn or make_silero_prob_fn()
    probs = np.empty(n_frames, np.float32)
    for i in range(n_frames):
        probs[i] = fn(x[i * VAD_FRAME:(i + 1) * VAD_FRAME])

    # Keep only contiguous runs of speech frames lasting >= hold_s (200 ms)
    hold_frames = max(1, int(np.ceil(hold_s / (VAD_FRAME / rate))))
    active = probs >= threshold
    valid = np.zeros(n_frames, dtype=bool)
    i = 0
    while i < n_frames:
        if not active[i]:
            i += 1
            continue
        j = i
        while j < n_frames and active[j]:
            j += 1
        if (j - i) >= hold_frames:
            valid[i:j] = True
        i = j

    # Merge validated speech runs across pauses < merge_gap_s
    idx = np.flatnonzero(valid)
    if not len(idx):
        return []
    gap_frames = max(1, int(round(merge_gap_s / (VAD_FRAME / rate))))
    runs: list[tuple[int, int]] = []
    s, e = int(idx[0]), int(idx[0]) + 1
    for k in idx[1:]:
        k = int(k)
        if (k - e) < gap_frames:
            e = k + 1
        else:
            runs.append((s, e))
            s, e = k, k + 1
    runs.append((s, e))

    pad = int(round(pad_s * rate))
    n_tot = len(x)
    return [(max(0, a * VAD_FRAME - pad), min(n_tot, b * VAD_FRAME + pad)) for a, b in runs]


def silences_inside(
    x_16k: np.ndarray,
    a: int,
    b: int,
    *,
    prob_fn: Callable[[np.ndarray], float] | None = None,
    threshold: float = VAD_ON,
    rate: int = RATE,
) -> list[float]:
    """Durations (s) of silent gaps inside sample range [a, b) according to Silero VAD."""
    seg = np.asarray(x_16k[a:b], np.float32)
    n_frames = len(seg) // VAD_FRAME
    if n_frames <= 0:
        return []
    fn = prob_fn or make_silero_prob_fn()
    on = [fn(seg[i * VAD_FRAME:(i + 1) * VAD_FRAME]) >= threshold for i in range(n_frames)]
    gaps: list[float] = []
    seen_speech = False
    cur = 0
    for v in on:
        if v:
            if seen_speech and cur:
                gaps.append(cur * (VAD_FRAME / rate))
            seen_speech = True
            cur = 0
        elif seen_speech:
            cur += 1
    return gaps
