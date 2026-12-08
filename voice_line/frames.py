"""The server's side of the microphone: what did we actually receive?

`CaptureReceiver` takes the page's frames (web/capture.js: 20-byte header + int16 PCM at 16 kHz), checks every header
and keeps the measurements a person needs to judge a call's audio: the speed it arrived at, lost or repeated frames,
holes, clipping, whether the page's resampler consumed as much device audio as it produced. `write_wav` keeps the last
call's audio for diagnosis (one file, mode 0600, overwritten by the next call).
"""
from __future__ import annotations

import collections
import os
import pathlib
import struct
import time
import wave

import numpy as np

MAGIC = 0xE1A5
HDR = 20
RATE = 16000
PATHS = {0: "worklet", 1: "script"}


class BadFrame(ValueError):
    pass


def parse(frame: bytes):
    """-> (path, seq, device_rate, in_total, ctx_ms, pcm bytes). Raises BadFrame."""
    if len(frame) < HDR + 2 or (len(frame) - HDR) % 2:
        raise BadFrame(f"length {len(frame)}")
    magic, ver, path, seq, in_rate, in_total, ctx_ms = struct.unpack_from("<HBBIIII", frame, 0)
    if magic != MAGIC or ver != 1 or path not in PATHS or not 4000 <= in_rate <= 384000:
        raise BadFrame(f"header magic={magic:#x} ver={ver} path={path} rate={in_rate}")
    return path, seq, in_rate, in_total, ctx_ms, frame[HDR:]


class CaptureReceiver:
    def __init__(self, keep_secs=600):
        self.chunks = collections.deque()
        self._chunk_samples = 0
        self.samples = 0
        self.keep = keep_secs * RATE
        self.frames = 0
        self.bad = 0
        self.lost = 0            # frames missing by sequence number
        self.reordered = 0       # (kept for the reports: always 0, see `restarts`)
        self.restarts = []       # (arrival, sequence before, sequence after, seconds received before): the page's capture began again
        self.path = None
        self.path_changes = []
        self.in_rate = None
        self.rates = set()
        self._seq = None
        self._first = None       # (arrival, samples_before, in_total, ctx_ms) at the start of the current path
        self._g0 = None          # (samples before, ctx_ms) at the first change of the context clock on this path
        self._g1 = None          # the same at the latest change (frames of one callback share a clock value)
        self._ctx_seen = None
        self._grp = None         # (samples before, ctx_ms) at the start of the current callback's frames
        self.holes = []          # (arrival, missing ms): the page's audio clock moved on but the audio for it never came
        self.hole_ms = 0.0
        self._last = None
        self.clipped = 0
        self.max_gap_ms = 0.0    # longest wait between two frames' arrivals
        self._last_t = None
        self.windows = []        # (arrival second, samples) for the speed over time

    def feed(self, frame: bytes, t=None):
        """One binary message. Returns the PCM bytes (int16, 16 kHz) or None if the frame was refused."""
        t = time.monotonic() if t is None else t
        try:
            path, seq, in_rate, in_total, ctx_ms, pcm = parse(frame)
        except BadFrame:
            self.bad += 1
            return None
        if path != self.path or in_rate != self.in_rate:
            if self.path is not None:
                self.path_changes.append(f"{PATHS[self.path]}@{self.in_rate} -> {PATHS[path]}@{in_rate} after {self.samples / RATE:.1f} s")
            self.path, self.in_rate, self._seq, self._first = path, in_rate, None, None
            self.rates.add(in_rate)
        if self._seq is not None:
            d = (seq - self._seq) & 0xFFFFFFFF
            if d == 0 or d > 0x7FFFFFFF:
                # THE CAPTURE BEGAN AGAIN (2026-11-19, seen on a real phone call). Frames come over one ordered socket at a time,
                # so a sequence number can never arrive out of order; one that goes back is a NEW capture counting from its
                # own start: the page was reloaded or rebuilt its audio (iOS, after another app was in front) and rejoined
                # the call. Until this date such frames were counted "reordered" and refused: 5,931 frames, the line deaf
                # for the last 252 s of that call while the caller spoke. It is the same microphone on a new clock: taken, and
                # every clock anchor of the old capture is dropped.
                self.restarts.append((t, self._seq, seq, round(self.samples / RATE, 2)))
                del self.restarts[:-50]
                self._first = None
            else:
                self.lost += d - 1
        self._seq = seq
        n = len(pcm) // 2
        if self._first is None:
            self._first = (t, self.samples, in_total, ctx_ms, n)
            self._g0 = self._g1 = self._ctx_seen = self._grp = None
        if ctx_ms != self._ctx_seen:          # a new callback of the page's audio code: audio so far vs its clock
            if self._grp is not None:
                clock = ((ctx_ms - self._grp[1]) & 0xFFFFFFFF) / 1000.0
                got_secs = (self.samples - self._grp[0]) / RATE
                missing = clock - got_secs
                if 0.06 < missing < 30.0:     # the clock ran on by more than the audio that came: a block was lost
                    self.holes.append((t, round(missing * 1000)))
                    self.hole_ms += missing * 1000
                    del self.holes[:-500]
            self._grp = (self.samples, ctx_ms)
            if self._ctx_seen is not None:
                if self._g0 is None:
                    self._g0 = (self.samples, ctx_ms, in_total)
                self._g1 = (self.samples, ctx_ms, in_total)
            self._ctx_seen = ctx_ms
        self._last = (t, self.samples + n, in_total, ctx_ms)
        if self._last_t is not None:
            self.max_gap_ms = max(self.max_gap_ms, (t - self._last_t) * 1000)
        self._last_t = t
        a = np.frombuffer(pcm, dtype="<i2")
        self.clipped += int((np.abs(a.astype(np.int32)) >= 32700).sum())
        self.frames += 1
        self.samples += n
        if self.keep > 0:
            self.chunks.append(pcm)
            self._chunk_samples += n
            while self._chunk_samples > self.keep and len(self.chunks) > 1:
                dropped = self.chunks.popleft()
                self._chunk_samples -= len(dropped) // 2
        if self.keep > 0:
            self.windows.append((t, n))
            if len(self.windows) > 15000:
                del self.windows[:-15000]
        return pcm

    # ------------------------------------------------------------------ measurements
    def holes_between(self, t0, t1):
        """Milliseconds of audio that went missing inside the page (blocks never captured) for frames that arrived in
        [t0, t1] on the caller's clock."""
        return sum(ms for at, ms in self.holes if t0 <= at <= t1)

    def audio(self):
        return np.frombuffer(b"".join(self.chunks), dtype="<i2")

    def audio_float(self):
        return self.audio().astype(np.float32) / 32768.0

    def report(self):
        """The plain facts of this call's audio so far."""
        out = {"frames": self.frames, "secs": round(self.samples / RATE, 2), "path": PATHS.get(self.path), "device_rate": self.in_rate,
               "bad_frames": self.bad, "lost_frames": self.lost, "reordered": self.reordered, "capture_restarts": len(self.restarts),
               "path_changes": self.path_changes,
               "clipped_pct": round(100.0 * self.clipped / max(1, self.samples), 3), "max_arrival_gap_ms": round(self.max_gap_ms),
               "holes": len(self.holes), "missing_ms": round(self.hole_ms)}
        if self._first and self._last and self._last[0] > self._first[0]:
            t0, s0, in0, c0, n0 = self._first
            t1, s1, in1, c1 = self._last
            wall = t1 - t0
            got = s1 - s0 - n0                         # samples that arrived after the first frame
            out["wall_rate_hz"] = round(got / wall) if wall > 1.0 else None      # rough: frames arrive in bursts
            if self._g0 and self._g1 and ((self._g1[1] - self._g0[1]) & 0xFFFFFFFF) >= 2000:
                # samples produced per second of the page's audio clock: 16000 = every block of device audio was
                # captured; less = blocks went missing inside the page (immune to network bursts)
                out["audio_rate_hz"] = round((self._g1[0] - self._g0[0]) / (((self._g1[1] - self._g0[1]) & 0xFFFFFFFF) / 1000.0))
            out["resampler_ratio_error_pct"] = None
            if self._g0 and self._g1 and self._g1[0] - self._g0[0] >= 2 * RATE:
                # the resampler's own bookkeeping, between two callbacks: device samples consumed per sample produced
                # must be device_rate/16000
                din = (self._g1[2] - self._g0[2]) & 0xFFFFFFFF
                out["resampler_ratio_error_pct"] = round(100.0 * (din / (self._g1[0] - self._g0[0]) / (self.in_rate / RATE) - 1.0), 2)
            dctx = ((c1 - c0) & 0xFFFFFFFF) / 1000.0
            # the audio clock against the wall clock: a context that stalls or runs at another speed shows here
            out["ctx_clock_ratio"] = round(dctx / wall, 3) if wall > 1.0 else None
        return out

    def problems(self):
        """Reasons this audio should not be trusted, as short sentences (empty = looks sound)."""
        r, out = self.report(), []
        if r.get("audio_rate_hz") is not None and abs(r["audio_rate_hz"] - RATE) > 0.03 * RATE:
            out.append(f"the page captured {r['audio_rate_hz']} samples per second of its audio clock, not 16000 (blocks are missing or the speed is wrong)")
        if r.get("ctx_clock_ratio") is not None and r["secs"] >= 15 and abs(r["ctx_clock_ratio"] - 1.0) > 0.05:
            out.append(f"the page's audio clock ran at {r['ctx_clock_ratio']} of real time (the audio stalled or arrived late)")
        if r["lost_frames"]:
            out.append(f"{r['lost_frames']} frame(s) never arrived")
        if r["missing_ms"] > max(200, 0.02 * r["secs"] * 1000):
            out.append(f"{r['missing_ms']} ms of audio went missing inside the page in {r['holes']} hole(s)")
        if r["bad_frames"]:
            out.append(f"{r['bad_frames']} malformed frame(s)")
        if r.get("resampler_ratio_error_pct") is not None and r["secs"] >= 10 and abs(r["resampler_ratio_error_pct"]) > 2.0:
            out.append(f"the page's resampler is off by {r['resampler_ratio_error_pct']} %")
        if r["clipped_pct"] > 1.0:
            out.append(f"{r['clipped_pct']} % of samples are clipped")
        return out

    def write_wav(self, path):
        """The call's audio as a 16 kHz WAV, mode 0600, replacing the previous call's file."""
        path = pathlib.Path(path)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            with wave.open(f, "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
                w.writeframes(b"".join(self.chunks)[-self.keep * 2:])
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        return path


def zero_runs_ms(pcm: bytes, min_ms=10, max_ms=400):
    """Milliseconds of exact digital silence INSIDE a stretch of audio: runs of zero samples at least `min_ms` long with
    sound on both sides (longer than `max_ms` is a muted mic, not a lost block). A microphone never gives exact zeros while someone is talking; a broken capture path does."""
    a = np.frombuffer(pcm, dtype="<i2")
    if len(a) == 0:
        return 0.0
    quiet = np.abs(a.astype(np.int32)) <= 1
    edges = np.flatnonzero(np.diff(np.concatenate(([0], quiet.view(np.int8), [0]))))
    total = 0
    for s, e in zip(edges[::2], edges[1::2]):
        if s > 0 and e < len(a) and RATE * min_ms // 1000 <= (e - s) <= RATE * max_ms // 1000:
            total += e - s
    return 1000.0 * total / RATE
