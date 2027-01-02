"""Render all caller clips for benchmarks/voice-modes once with Pocket TTS ("marius", 16 kHz mono WAV, -26 dBFS).

`|` in clip text inserts an exact 1.8 s silent pause, and the exact pause intervals [t0, t1] are stored in
`runtime/clips/index.json` alongside speech bounds so the scorer can judge pause-cuts to the millisecond.

    .venv/bin/python benchmarks/voice-modes/harness/make_clips.py [--only clip1 clip2]
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import wave

import numpy as np

VM_DIR = pathlib.Path(__file__).resolve().parents[1]
BENCH_DIR = VM_DIR.parent
if str(BENCH_DIR / "harness") not in sys.path:
    sys.path.insert(0, str(BENCH_DIR / "harness"))
if str(VM_DIR) not in sys.path:
    sys.path.insert(0, str(VM_DIR))

os.environ.setdefault("HF_HOME", str(pathlib.Path.home() / ".local/share/voice-line/models/hf"))

import make_sessions as M  # noqa: E402
import scenarios as S  # noqa: E402

OUT = VM_DIR / "runtime/clips"
VOICE = "marius"


def write_wav(path: pathlib.Path, x: np.ndarray, rate: int = M.RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1.0, 1.0) * 32767).astype("<i2").tobytes())


def render_clip(text: str, voice: str = VOICE, pause_s: float = S.PAUSE_S) -> tuple[np.ndarray, list[list[float]]]:
    parts = [p.strip() for p in text.split("|")]
    xs: list[np.ndarray] = []
    pauses: list[list[float]] = []
    cur_samples = 0
    pause_n = int(round(pause_s * M.RATE))
    for i, part in enumerate(parts):
        if i:
            p0 = cur_samples / M.RATE
            p1 = (cur_samples + pause_n) / M.RATE
            pauses.append([round(p0, 4), round(p1, 4)])
            xs.append(np.zeros(pause_n, np.float32))
            cur_samples += pause_n
        seg = M.tts(part, voice)
        xs.append(seg)
        cur_samples += len(seg)
    return (np.concatenate(xs) if xs else np.zeros(0, np.float32)), pauses


def make_all(only: list[str] | None = None, out_dir: pathlib.Path = OUT) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    idx_path = out_dir / "index.json"
    index = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {}
    names = only if only else list(S.CLIPS.keys())
    for name in names:
        text = S.CLIPS[name]
        x, pauses = render_clip(text)
        write_wav(out_dir / f"{name}.wav", x)
        a, b = M.speech_bounds(x)
        index[name] = {
            "text": text.replace(" | ", " ").replace("|", ""),
            "raw_text": text,
            "voice": VOICE,
            "rate": M.RATE,
            "secs": round(len(x) / M.RATE, 3),
            "speech_start": round(a, 3),
            "speech_end": round(b, 3),
            "pauses": pauses,
        }
        print(f"{name:18s} {index[name]['secs']:5.2f}s  pauses={pauses}", flush=True)
    idx_path.write_text(json.dumps(index, indent=1), encoding="utf-8")
    return index


if __name__ == "__main__":
    only = None
    if "--only" in sys.argv:
        i = sys.argv.index("--only")
        only = sys.argv[i + 1:]
    make_all(only=only)
