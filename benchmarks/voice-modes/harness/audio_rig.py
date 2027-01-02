"""macOS virtual audio device discovery, default-device switching, and loopback self-check (DESIGN.md §10.1).

Layout:
  Bench Mic     = BlackHole 2ch   (caller driver writes to it -> product reads it as its microphone)
  Bench Speaker = BlackHole 16ch  (product plays to it -> caller driver reads it to record ch1 & feed VAD/echo)
  Aggregate     = optional CoreAudio Aggregate Device joining both so one callback shares one sample clock

Usage:
  .venv/bin/python benchmarks/voice-modes/harness/audio_rig.py --status
  .venv/bin/python benchmarks/voice-modes/harness/audio_rig.py --selfcheck
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import shutil
import subprocess
import sys
import time

import numpy as np

RATE = 16000
DEFAULT_MIC_BUS = "BlackHole 2ch"
DEFAULT_SPK_BUS = "BlackHole 16ch"


def list_devices() -> list[dict]:
    import sounddevice as sd
    devs = []
    for idx, d in enumerate(sd.query_devices()):
        devs.append({
            "index": idx,
            "name": d["name"],
            "max_input_channels": int(d["max_input_channels"]),
            "max_output_channels": int(d["max_output_channels"]),
            "default_samplerate": float(d["default_samplerate"]),
        })
    return devs


def find_device(name_substr: str, *, need_input: bool = False, need_output: bool = False) -> dict | None:
    needle = name_substr.lower()
    for d in list_devices():
        if needle not in d["name"].lower():
            continue
        if need_input and d["max_input_channels"] < 1:
            continue
        if need_output and d["max_output_channels"] < 1:
            continue
        return d
    return None


def rig_status(mic_bus: str = DEFAULT_MIC_BUS, spk_bus: str = DEFAULT_SPK_BUS) -> dict:
    devs = list_devices()
    mic = find_device(mic_bus, need_input=True, need_output=True)
    spk = find_device(spk_bus, need_input=True, need_output=True)
    agg = find_device("Bench", need_input=True, need_output=True) or find_device("Aggregate", need_input=True, need_output=True)
    sas = shutil.which("SwitchAudioSource")
    return {
        "switch_audio_source": sas,
        "mic_bus_requested": mic_bus,
        "spk_bus_requested": spk_bus,
        "mic_bus": mic,
        "spk_bus": spk,
        "aggregate": agg,
        "ready": bool(mic and spk and sas),
        "all_devices": [d["name"] for d in devs],
    }


def current_defaults() -> tuple[str | None, str | None]:
    sas = shutil.which("SwitchAudioSource")
    if not sas:
        return None, None
    inp = subprocess.run([sas, "-c", "-t", "input"], capture_output=True, text=True).stdout.strip() or None
    out = subprocess.run([sas, "-c", "-t", "output"], capture_output=True, text=True).stdout.strip() or None
    return inp, out


def set_defaults(input_name: str | None = None, output_name: str | None = None) -> None:
    sas = shutil.which("SwitchAudioSource")
    if not sas:
        raise RuntimeError("SwitchAudioSource not installed (`brew install switchaudio-osx`)")
    if input_name:
        subprocess.run([sas, "-s", input_name, "-t", "input"], check=True, capture_output=True, text=True)
    if output_name:
        subprocess.run([sas, "-s", output_name, "-t", "output"], check=True, capture_output=True, text=True)


@contextlib.contextmanager
def switched_audio(input_name: str | None, output_name: str | None):
    """Switch macOS default input/output for a run and ALWAYS restore them on exit."""
    prev_in, prev_out = current_defaults()
    try:
        if input_name or output_name:
            set_defaults(input_name, output_name)
        yield {"prev_input": prev_in, "prev_output": prev_out, "input": input_name, "output": output_name}
    finally:
        try:
            if prev_in or prev_out:
                set_defaults(prev_in, prev_out)
        except Exception as exc:  # noqa: BLE001
            print(f"[audio_rig] warning: failed to restore audio devices ({prev_in}, {prev_out}): {exc}", file=sys.stderr)


def make_chirp(rate: int = RATE, dur_s: float = 0.25, f0: float = 300.0, f1: float = 3600.0) -> np.ndarray:
    """Linear-phase Hann-windowed log chirp for sub-millisecond loopback alignment checks."""
    n = int(round(dur_s * rate))
    t = np.arange(n, dtype=np.float64) / rate
    k = (f1 / f0) ** (1.0 / dur_s)
    phase = 2.0 * math.pi * f0 * ((k ** t - 1.0) / math.log(k))
    win = np.hanning(n)
    return (0.35 * np.sin(phase) * win).astype(np.float32)


def measure_lag_ms(sent: np.ndarray, recv: np.ndarray, rate: int = RATE) -> tuple[float, float]:
    """Cross-correlate `sent` against `recv` -> (lag_ms, normalized_peak_corr)."""
    a = np.asarray(sent, np.float64).reshape(-1)
    b = np.asarray(recv, np.float64).reshape(-1)
    n = 1 << int(math.ceil(math.log2(len(a) + len(b))))
    cc = np.fft.irfft(np.fft.rfft(b, n) * np.conj(np.fft.rfft(a, n)), n)
    # Search positive lags in [0, len(b) - 1]
    peak = int(np.argmax(cc[:len(b)]))
    denom = float(np.linalg.norm(a) * np.linalg.norm(b[peak:peak + len(a)]) + 1e-12)
    corr = float(cc[peak] / denom)
    return peak * 1000.0 / rate, corr


def selfcheck_bus(device_name: str = DEFAULT_MIC_BUS, rate: int = RATE) -> dict:
    """Play a chirp into a loopback bus (e.g. BlackHole 2ch) and capture it back to verify alignment & delay."""
    import sounddevice as sd
    dev = find_device(device_name, need_input=True, need_output=True)
    if not dev:
        return {"ok": False, "error": f"virtual loopback device {device_name!r} not found"}
    chirp = make_chirp(rate=rate)
    lead = int(0.30 * rate)
    tail = int(0.50 * rate)
    tx = np.concatenate([np.zeros(lead, np.float32), chirp, np.zeros(tail, np.float32)])
    rx = sd.playrec(tx.reshape(-1, 1), samplerate=rate, channels=1, dtype="float32", device=(dev["index"], dev["index"]))
    sd.wait()
    rx_mono = rx[:, 0]
    lag_ms, corr = measure_lag_ms(chirp, rx_mono, rate=rate)
    expected_ms = lead * 1000.0 / rate
    loop_delay_ms = lag_ms - expected_ms
    ok = corr >= 0.70 and abs(loop_delay_ms) < 80.0
    return {
        "ok": ok,
        "device": dev["name"],
        "loop_delay_ms": round(loop_delay_ms, 2),
        "correlation": round(corr, 3),
        "peak_rx_db": round(float(20.0 * np.log10(np.max(np.abs(rx_mono)) + 1e-12)), 1),
    }


def main():
    ap = argparse.ArgumentParser(description="Check virtual audio rig status or run loopback self-check.")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--device", default=DEFAULT_MIC_BUS)
    args = ap.parse_args()
    if args.selfcheck:
        res = selfcheck_bus(args.device)
        print(json.dumps(res, indent=2))
        sys.exit(0 if res.get("ok") else 1)
    print(json.dumps(rig_status(), indent=2))


if __name__ == "__main__":
    main()
