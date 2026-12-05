"""Offline STT comparison with cached local models; aggregate output only.

Run one engine per process (peak RSS is per process), after all live calls end:
  python tools/stt_bench.py moonshine-base
  python tools/stt_bench.py parakeet-v2
  python tools/stt_bench.py moon-tiny-s --replay <folder of recorded calls>

Environment: TEST_VOICES (the labelled synthetic fixture folder with clips.json; or pass --fixtures),
models.parakeet_dir of the configuration (for parakeet-v2), MOONSHINE_STREAM_CACHE (the streaming models' cache,
default ~/.cache/moonshine_voice/download.moonshine.ai/model), BENCH_OLD_TREE (optional: a checkout of an older lab whose
live-call guard is reused; without it only a free-memory check runs).

The default synthetic corpus is the existing labelled E fixture set. A replay
folder must contain its existing call-*.wav and turns.json; historical 'real'
segments use their prior transcript as a proxy reference, not a human oracle.
The private audio, transcript, and per-clip outputs never leave this process.
Streaming timing models an already-fed stream (300 ms increments), not actual
live scheduling, acoustic AEC or endpoint latency.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import resource
import statistics
import sys
import time
import urllib.request
import wave

HERE = pathlib.Path(__file__).resolve().parent
LEGACY = pathlib.Path(os.environ["BENCH_OLD_TREE"]) if os.environ.get("BENCH_OLD_TREE") else None
STREAM_CACHE = pathlib.Path(os.environ.get("MOONSHINE_STREAM_CACHE") or pathlib.Path.home() / ".cache/moonshine_voice/download.moonshine.ai/model")


class MemoryGuard:
    """Without an older lab's guard: only refuse to run when little memory is free."""

    @staticmethod
    def check_memory_or_exit(name, need_gb):
        for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:") and int(line.split()[1]) / 1e6 < need_gb:
                sys.exit(f"{name}: under {need_gb} GB of memory available; not started")

sys.path.insert(0, str(HERE.parent))
from voice_line.hearing import normalized  # noqa: E402


def live_guard():
    """Reuse the live-lab guard, extending the probe to the line's state route."""
    if LEGACY is None:
        print("no live-call guard (BENCH_OLD_TREE unset): make sure no call is open on a live line", file=sys.stderr)
        return MemoryGuard()
    sys.path.insert(0, str(LEGACY / "tests"))
    import e_live_guard as guard
    other_labs = guard.live_call

    def live():
        if other_labs():
            return True
        try:
            token = (LEGACY.parent / ".token").read_text().strip()
            for port in (8798, 8799):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state?k={token}", timeout=2) as response:
                        if json.load(response).get("call"):
                            return True
                except Exception:
                    continue
            marker = LEGACY.parent / ".call-open.json"
            return marker.exists() and bool(json.loads(marker.read_text()).get("call"))
        except (OSError, ValueError):
            return False

    guard.live_call = live
    guard.check_memory_or_exit("the STT-only benchmark", need_gb=5)
    guard.guard("the STT-only benchmark")
    return guard


def samples(path):
    import numpy as np
    import soxr
    with wave.open(str(path)) as w:
        assert w.getsampwidth() == 2 and w.getnchannels() == 1, "expected PCM16 mono"
        rate = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
    return np.asarray(x if rate == 16000 else soxr.resample(x, rate, 16000), dtype=np.float32)


def fixtures(path):
    import numpy as np
    rng = np.random.default_rng(7)
    for name, m in json.loads((path / "clips.json").read_text()).items():
        x = samples(path / f"{name}_48k.wav")
        nz = np.flatnonzero(np.abs(x) > .01)
        if len(nz):
            x = x[max(0, nz[0] - 6400):nz[-1] + 3200]
        yield "synthetic_clean", m["text"], x
        noise = rng.standard_normal(len(x))
        noise = np.cumsum(noise) * .02 + noise * .3
        noise -= noise.mean()
        rms = np.sqrt(np.mean(x[np.abs(x) > .01] ** 2)) if len(nz) else .01
        noisy = x + noise / np.sqrt(np.mean(noise ** 2)) * rms / (10 ** .5)
        yield "synthetic_10dB", m["text"], np.clip(noisy, -1, 1).astype(np.float32)


def replays(path):
    files = list(path.glob("call-*.wav"))
    if len(files) != 1:
        raise ValueError("expected one existing recording in replay directory")
    x = samples(files[0])
    for turn in json.loads((path / "turns.json").read_text())["turns"]:
        if turn["real"] and turn["text"].strip():
            start, end = max(0, int(turn["start"] * 16000)), min(len(x), int(turn["end"] * 16000))
            if end > start:
                yield "historical_proxy", turn["text"], x[start:end]


def pin_native_threads(affinity):
    """Some native STT libraries set affinity on their own worker threads."""
    for task in pathlib.Path("/proc/self/task").iterdir():
        try:
            if not os.sched_getaffinity(int(task.name)).issubset(affinity):
                os.sched_setaffinity(int(task.name), affinity)
        except ProcessLookupError:
            pass


def engine(name, affinity):
    cores = len(affinity)
    if name == "moonshine-base":
        from voice_line.moonshine import Moonshine
        model = Moonshine("base", threads=cores).load()
        return lambda x: model.transcribe(x)[0], None
    if name == "parakeet-v2":
        import onnx_asr
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = cores
        from voice_line import config
        parakeet = config.load().models.parakeet_dir
        if not pathlib.Path(parakeet).exists():
            sys.exit("models.parakeet_dir does not exist (voice-line fetch-models fetches the models)")
        model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v2", parakeet,
                                    quantization="int8", sess_options=so)
        return lambda x: model.recognize(x, sample_rate=16000), None
    from moonshine_voice import ModelArch
    from moonshine_voice.transcriber import Transcriber
    size = name.split("-")[1]
    arch = getattr(ModelArch, f"{size.upper()}_STREAMING")
    path = STREAM_CACHE / f"{size}-streaming-en/quantized_26_11_02"
    if not path.is_dir():
        raise FileNotFoundError("cached streaming model unavailable; no download attempted")
    model = Transcriber(path, arch)
    pin_native_threads(affinity)

    def words(result):
        return " ".join(line.text.strip() for line in result.lines if line.text.strip())

    def stream(x):
        s = model.create_stream(update_interval=0.0)
        s.start()
        pin_native_threads(affinity)
        costs = []
        try:
            for i in range(0, len(x), 4800):
                t = time.monotonic()
                s.add_audio(x[i:i + 4800].tolist(), 16000)
                s.update_transcription(Transcriber.MOONSHINE_FLAG_FORCE_UPDATE)
                costs.append(time.monotonic() - t)
            t = time.monotonic()
            s.stop()
            result = s.update_transcription(Transcriber.MOONSHINE_FLAG_FORCE_UPDATE)
            return words(result), time.monotonic() - t + costs[-1], costs
        finally:
            s.close()

    return lambda x: words(model.transcribe_without_streaming(x.tolist(), 16000)), stream


def word_errors(ref, hyp):
    r, h = normalized(ref), normalized(hyp)
    d = list(range(len(h) + 1))
    for i, ref_word in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hyp_word in enumerate(h, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (ref_word != hyp_word))
    return d[-1], len(r)


def summary(rows):
    def latency(values):
        if not values:
            return None
        return {"median_ms": round(statistics.median(values) * 1000, 1), "max_ms": round(max(values) * 1000, 1)}
    errors = sum(r[0] for r in rows)
    words = sum(r[1] for r in rows)
    result = {"clips": len(rows), "wer": round(errors / max(1, words), 4), "whole": latency([r[2] for r in rows])}
    if rows[0][3] is not None:
        result.update(stream_wer=round(sum(r[3] for r in rows) / max(1, words), 4),
                      stream_final=latency([r[4] for r in rows]), stream_partial=latency([x for r in rows for x in r[5]]))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("engine", choices=["moonshine-base", "parakeet-v2", "moon-tiny-s", "moon-small-s", "moon-medium-s"])
    p.add_argument("--fixtures", type=pathlib.Path, default=os.environ.get("TEST_VOICES"),
                   help="the labelled synthetic fixture folder (default: TEST_VOICES)")
    p.add_argument("--replay", action="append", type=pathlib.Path, default=[])
    p.add_argument("--cores", type=int, default=4)
    p.add_argument("--limit", type=int, default=0, help="limit each corpus group, 0 for all")
    a = p.parse_args()
    if not sys.platform.startswith("linux"):
        # (it pins cores with sched_setaffinity and reads /proc, and ru_maxrss is in KiB only on Linux: its numbers are Linux's)
        sys.exit("stt_bench: Linux only (core pinning and /proc); not started")
    if a.fixtures is None:
        p.error("no fixture folder: pass --fixtures or set TEST_VOICES")
    if a.cores < 1 or a.limit < 0:
        p.error("positive cores and nonnegative limit required")
    guard = live_guard()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", OMP_NUM_THREADS=str(a.cores), OPENBLAS_NUM_THREADS=str(a.cores))
    affinity = set(sorted(os.sched_getaffinity(0))[:a.cores])
    os.sched_setaffinity(0, affinity)
    t = time.monotonic()
    whole, stream = engine(a.engine, affinity)
    pin_native_threads(affinity)
    load_ms = round((time.monotonic() - t) * 1000)
    import itertools
    import numpy as np
    whole(np.zeros(16000, dtype=np.float32))  # warm, excluded from timing
    pin_native_threads(affinity)
    datasets = itertools.chain(fixtures(a.fixtures), *(replays(d) for d in a.replay))
    groups = {}
    for group, ref, x in datasets:
        rows = groups.setdefault(group, [])
        if a.limit and len(rows) >= a.limit:
            continue
        guard.check_memory_or_exit("the STT-only benchmark", need_gb=3)
        t = time.monotonic()
        hyp = whole(x)
        dt = time.monotonic() - t
        errors, n = word_errors(ref, hyp)
        final_errors, final, parts = None, None, []
        if stream:
            text, final, parts = stream(x)
            final_errors, _ = word_errors(ref, text)
        rows.append((errors, n, dt, final_errors, final, parts))
    print(json.dumps({"engine": a.engine, "cpu_cores": len(affinity), "load_ms": load_ms,
                      "peak_rss_MiB": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
                      "groups": {name: summary(rows) for name, rows in groups.items() if rows}}, indent=2))


if __name__ == "__main__":
    main()
