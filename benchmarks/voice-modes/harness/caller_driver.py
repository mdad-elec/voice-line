"""Unified native virtual-device caller driver (DESIGN.md §10.1 & §10.2).

One full-duplex audio callback writes Bench Mic (ch0: clips + simulated speaker echo + optional noise bed)
and reads Bench Speaker (ch1: the product's voice), sharing one sample clock so ch0 and ch1 in `rec<N>.wav`
are aligned sample-for-sample.

Cues read:
  - live Silero VAD on ch1 (`vad.StreamingSpeechWatch`, 200 ms continuous speech rule)
  - `.bench/` ground-truth probes (`probes.evaluate_probe_cue`)

Also supports `--dry-run` (in-memory synthetic loopback without hardware audio devices) for hermetic testing.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import queue
import subprocess
import sys
import threading
import time
import wave
from typing import Callable

import numpy as np

HARNESS_DIR = pathlib.Path(__file__).resolve().parent
VM_DIR = HARNESS_DIR.parent
for p in (str(VM_DIR), str(HARNESS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import audio_rig as RIG  # noqa: E402
import echo_model as EM  # noqa: E402
import probes as PR  # noqa: E402
import scenarios as S  # noqa: E402
import vad as VAD  # noqa: E402

RATE = 16000
BLOCK = 512  # 32 ms at 16 kHz (exact Silero VAD frame size)


def load_clip_f32(path: pathlib.Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == RATE, f"expected {RATE} Hz WAV, got {w.getframerate()} in {path}"
        assert w.getnchannels() == 1, f"expected mono WAV, got {w.getnchannels()} in {path}"
        raw = w.readframes(w.getnframes())
    return (np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0).copy()


def live_call_open() -> bool:
    """Honor BENCH_BUSY_CMD (default checks live voice-line daemon on :8820 if set)."""
    cmd = os.environ.get("BENCH_BUSY_CMD", "")
    if not cmd:
        return False
    try:
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "open"
    except Exception:  # noqa: BLE001
        return False


class DuplexBus:
    """Real-time audio bus managing playback queue, echo feedback, VAD feed, and stereo capture."""

    def __init__(
        self,
        *,
        echo_cfg: dict | None = None,
        vad_prob_fn: Callable[[np.ndarray], float] | None = None,
        rate: int = RATE,
    ):
        self.rate = int(rate)
        self.echo = (
            EM.EchoMixer(
                delay_ms=float(echo_cfg.get("delay_ms", 40.0)),
                gain_db=float(echo_cfg.get("gain_db", -25.0)),
                rate=self.rate,
            )
            if echo_cfg else None
        )
        self.watch = VAD.StreamingSpeechWatch(prob_fn=vad_prob_fn, rate=self.rate)
        self._lock = threading.Lock()
        self._play_queue: list[tuple[np.ndarray, int]] = []  # (samples, cursor)
        self._rec_ch0: list[np.ndarray] = []
        self._rec_ch1: list[np.ndarray] = []
        self._vad_q: queue.Queue[tuple[np.ndarray, float]] = queue.Queue()
        self._samples_processed = 0
        self._started_epoch: float | None = None
        self.sync_marks: list[dict] = []
        self._stop_vad = threading.Event()
        self._vad_thread = threading.Thread(target=self._vad_loop, daemon=True)
        self._vad_thread.start()

    def _vad_loop(self) -> None:
        while not self._stop_vad.is_set() or not self._vad_q.empty():
            try:
                blk, t_end = self._vad_q.get(timeout=0.05)
            except queue.Empty:
                continue
            self.watch.feed(blk, stream_t_end=t_end)

    def stream_time(self) -> float:
        with self._lock:
            return self._samples_processed / self.rate

    def add_sync(self) -> dict:
        e0 = time.time() * 1000.0
        ct = self.stream_time()
        e1 = time.time() * 1000.0
        mark = {"e0": round(e0, 2), "e1": round(e1, 2), "ct": round(ct, 6)}
        self.sync_marks.append(mark)
        return mark

    def epoch_of(self, ct: float) -> float:
        if not self.sync_marks:
            return (self._started_epoch or time.time()) + ct
        s = self.sync_marks[-1]
        return ((s["e0"] + s["e1"]) / 2.0 + (ct - s["ct"]) * 1000.0) / 1000.0

    def enqueue_clip(self, clip: np.ndarray) -> tuple[float, float]:
        with self._lock:
            t0 = self._samples_processed / self.rate
            self._play_queue.append((clip, 0))
            t1 = t0 + len(clip) / self.rate
            return t0, t1

    def step_block(self, speaker_in: np.ndarray) -> np.ndarray:
        """Process one duplex audio block: speaker_in (agent) -> mic_out (to product)."""
        spk = np.asarray(speaker_in, np.float32).reshape(-1)
        n = len(spk)
        mic = np.zeros(n, np.float32)
        with self._lock:
            if self._started_epoch is None:
                self._started_epoch = time.time()
            # Mix active caller clips
            still: list[tuple[np.ndarray, int]] = []
            for arr, cur in self._play_queue:
                rem = len(arr) - cur
                take = min(n, rem)
                if take > 0:
                    mic[:take] += arr[cur:cur + take]
                if cur + take < len(arr):
                    still.append((arr, cur + take))
            self._play_queue = still
            if self.echo is not None:
                mic += self.echo.process(spk)
            mic = np.clip(mic, -1.0, 1.0)
            self._rec_ch0.append(mic.copy())
            self._rec_ch1.append(spk.copy())
            self._samples_processed += n
            t_end = self._samples_processed / self.rate
        self._vad_q.put((spk.copy(), t_end))
        return mic

    def flush_vad(self) -> None:
        self._stop_vad.set()
        self._vad_thread.join(timeout=5.0)

    def write_wav(self, path: pathlib.Path) -> float:
        with self._lock:
            ch0 = np.concatenate(self._rec_ch0) if self._rec_ch0 else np.zeros(0, np.float32)
            ch1 = np.concatenate(self._rec_ch1) if self._rec_ch1 else np.zeros(0, np.float32)
        stereo = np.stack([ch0, ch1], axis=1)
        pcm = (np.clip(stereo, -1.0, 1.0) * 32767).astype("<i2")
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(self.rate)
            w.writeframes(pcm.tobytes())
        return len(ch0) / self.rate


def run_call(
    *,
    stack: str,
    case_id: str,
    call_idx: int,
    out_dir: pathlib.Path,
    repos: dict[str, pathlib.Path],
    clips_dir: pathlib.Path | None = None,
    mic_device: str | int | None = None,
    spk_device: str | int | None = None,
    on_step: Callable[[dict], None] | None = None,
    dry_run_agent: Callable[[float, np.ndarray], np.ndarray] | None = None,
    vad_prob_fn: Callable[[np.ndarray], float] | None = None,
    time_scale: float = 1.0,
) -> dict:
    """Execute one call script over either real virtual audio devices or a dry-run callback.

    Writes `rec<call_idx>.wav` and `call<call_idx>.json` into `out_dir`.
    """
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    clips_dir = pathlib.Path(clips_dir or (VM_DIR / "runtime/clips"))
    case = S.CASE[case_id]
    spec = case["calls"][call_idx]
    echo_cfg = case.get("echo")

    # Pre-load clips needed by this call
    clip_audio: dict[str, np.ndarray] = {}
    for st in spec["steps"]:
        cname = st.get("clip")
        if cname and cname not in clip_audio:
            p = clips_dir / f"{cname}.wav"
            if p.exists():
                clip_audio[cname] = load_clip_f32(p)
            elif dry_run_agent is not None:
                clip_audio[cname] = np.zeros(int(0.5 * RATE), np.float32)
            else:
                raise FileNotFoundError(f"missing rendered clip {p}; run make_clips.py first")

    bus = DuplexBus(echo_cfg=echo_cfg, vad_prob_fn=vad_prob_fn, rate=RATE)
    H: dict = {
        "stack": stack,
        "case": case_id,
        "call": call_idx,
        "driver": "dry_run" if dry_run_agent is not None else "native_audio_bus",
        "sample_rate": RATE,
        "first_frame": 0,
        "echo": echo_cfg,
        "steps": [],
        "sync": bus.sync_marks,
        "marks": {},
        "interventions": [],
    }
    aborted: str | None = None

    if live_call_open():
        aborted = "BENCH_BUSY_CMD reported open before the call"
        H["aborted"] = aborted
        (out_dir / f"aborted{call_idx}.json").write_text(json.dumps({"why": aborted}), encoding="utf-8")
        (out_dir / f"call{call_idx}.json").write_text(json.dumps(H, indent=1), encoding="utf-8")
        return H

    stream_stop = threading.Event()
    stream_err: list[str] = []

    if dry_run_agent is not None:
        # Synthetic real-time-ish pump for hermetic tests
        def _dry_loop():
            t = 0.0
            dt = BLOCK / RATE
            while not stream_stop.is_set():
                spk = dry_run_agent(t, np.zeros(BLOCK, np.float32))
                bus.step_block(spk)
                t += dt
                time.sleep(dt / max(1.0, time_scale))

        pump = threading.Thread(target=_dry_loop, daemon=True)
        pump.start()
        sd_stream = None
    else:
        import sounddevice as sd
        # Input = Bench Speaker (reads product audio); Output = Bench Mic (writes caller audio)
        in_dev = spk_device if spk_device is not None else (RIG.find_device(RIG.DEFAULT_SPK_BUS, need_input=True) or {}).get("index")
        out_dev = mic_device if mic_device is not None else (RIG.find_device(RIG.DEFAULT_MIC_BUS, need_output=True) or {}).get("index")
        if in_dev is None or out_dev is None:
            raise RuntimeError(
                f"virtual audio buses missing (in={in_dev}, out={out_dev}); install BlackHole 2ch & 16ch or run caller_web.mjs"
            )

        def _cb(indata, outdata, frames, time_info, status):
            if status:
                stream_err.append(str(status))
            spk = indata[:, 0] if indata.ndim > 1 else indata.reshape(-1)
            mic = bus.step_block(spk)
            outdata[:, 0] = mic
            if outdata.shape[1] > 1:
                outdata[:, 1:] = mic[:, None]

        sd_stream = sd.Stream(
            samplerate=RATE,
            blocksize=BLOCK,
            dtype="float32",
            channels=(1, 1),
            device=(in_dev, out_dev),
            callback=_cb,
        )
        sd_stream.start()
        pump = None

    try:
        # Wait for first audio block so stream clock is live
        t_wait = time.time() + 5.0
        while bus.stream_time() <= 0.0 and time.time() < t_wait:
            time.sleep(0.02)
        bus.add_sync()
        t0 = bus.stream_time()
        H["marks"]["connected_ct"] = round(t0, 4)
        H["marks"]["connected_epoch"] = round(bus.epoch_of(t0), 3)

        ends: dict[str, float] = {}
        deadline = t0 + float(spec.get("max", 300))
        steps = spec["steps"]
        i = 0
        last_sync = time.time()
        last_guard = time.time()

        while i < len(steps):
            time.sleep(0.05 / max(1.0, time_scale))
            now = bus.stream_time()
            now_ep = bus.epoch_of(now)
            if time.time() - last_sync >= 2.0:
                last_sync = time.time()
                bus.add_sync()
            if time.time() - last_guard >= 20.0:
                last_guard = time.time()
                if live_call_open():
                    aborted = "BENCH_BUSY_CMD reported open during the call"
                    break

            st = steps[i]
            w = st.get("when") or {}
            ref = ends.get(w["after"]) if w.get("after") else t0
            if ref is None:
                H["steps"].append({"id": st["id"], "skipped": "reference step never ran"})
                i += 1
                continue

            since = now - ref
            ref_ep = bus.epoch_of(ref)
            ag = bus.watch.snapshot()
            go, why = False, ""
            moved_on_unanswered = False

            if now >= deadline:
                go, why = True, "call_max"
            elif "t" in w:
                if since >= float(w["t"]):
                    go, why = True, "t"
            elif "gap" in w:
                if since >= float(w["gap"]):
                    go, why = True, "gap"
            elif "quiet" in w:
                last_sp = ag["last"] or 0.0
                replied = last_sp > ref
                last_ref = max(ref, last_sp)
                need_reply = w.get("need_reply", True)
                if not ag["speaking"] and (now - last_ref) >= float(w["quiet"]) and (not need_reply or replied):
                    go, why = True, "quiet"
            elif "speaking" in w:
                if ag["speaking"] and ag["since"] is not None and ag["since"] >= ref - 0.05 and (now - ag["since"]) >= float(w["speaking"]):
                    go, why = True, "speaking"
            else:
                go, why = PR.evaluate_probe_cue(w, repos, ref_ep, now_ep)

            if not go and "max" in w and since >= float(w["max"]):
                go, why = True, "max"
                if "quiet" in w and w.get("need_reply", True):
                    replied = (ag["last"] or 0.0) > ref
                    if not replied:
                        moved_on_unanswered = True

            if not go:
                continue

            rec: dict = {
                "id": st["id"],
                "why": why,
                "fired_ct": round(now, 4),
                "fired_epoch": round(now_ep, 3),
            }
            if moved_on_unanswered:
                rec["moved_on_unanswered"] = True

            if st.get("clip"):
                c0, c1 = bus.enqueue_clip(clip_audio[st["clip"]])
                rec.update({
                    "clip": st["clip"],
                    "t0_ct": round(c0, 4),
                    "t1_ct": round(c1, 4),
                    "t0_epoch": round(bus.epoch_of(c0), 3),
                    "t1_epoch": round(bus.epoch_of(c1), 3),
                })
                ends[st["id"]] = c1
            else:
                ends[st["id"]] = now

            H["steps"].append(rec)
            if on_step is not None:
                try:
                    on_step(rec)
                except Exception:  # noqa: BLE001
                    pass
            i += 1
            if st.get("hangup") or st.get("end"):
                break

        bus.add_sync()
        hang_ct = bus.stream_time()
        H["marks"]["hangup_ct"] = round(hang_ct, 4)
        H["marks"]["hangup_epoch"] = round(bus.epoch_of(hang_ct), 3)
        time.sleep(0.4 / max(1.0, time_scale))
        bus.add_sync()
    finally:
        stream_stop.set()
        if sd_stream is not None:
            sd_stream.stop()
            sd_stream.close()
        if pump is not None:
            pump.join(timeout=3.0)
        bus.flush_vad()

    secs = bus.write_wav(out_dir / f"rec{call_idx}.wav")
    H["secs"] = round(secs, 2)
    if stream_err:
        H["stream_warnings"] = stream_err[:20]
    if aborted:
        H["aborted"] = aborted
        (out_dir / f"aborted{call_idx}.json").write_text(json.dumps({"why": aborted}), encoding="utf-8")
    (out_dir / f"call{call_idx}.json").write_text(json.dumps(H, indent=1), encoding="utf-8")
    return H


def main():
    ap = argparse.ArgumentParser(description="Native virtual-device caller driver for benchmarks/voice-modes.")
    ap.add_argument("--stack", required=True)
    ap.add_argument("--case", required=True)
    ap.add_argument("--call", type=int, default=0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--repo", action="append", default=[], help="WS_ID=/path/to/repo (repeatable)")
    ap.add_argument("--mic-device", default=None)
    ap.add_argument("--spk-device", default=None)
    args = ap.parse_args()
    repos = {}
    for item in args.repo:
        ws, p = item.split("=", 1)
        repos[ws] = pathlib.Path(p)
    res = run_call(
        stack=args.stack,
        case_id=args.case,
        call_idx=args.call,
        out_dir=pathlib.Path(args.out),
        repos=repos,
        mic_device=args.mic_device,
        spk_device=args.spk_device,
    )
    print(json.dumps({
        "out": args.out,
        "call": args.call,
        "secs": res.get("secs"),
        "steps": [f"{s['id']}@{s.get('why')}" for s in res.get("steps", [])],
        "aborted": res.get("aborted"),
    }))


if __name__ == "__main__":
    main()
