#!/usr/bin/env python3
"""Make the voice line's packaged state sounds (voice_line/sounds/*.ogg) from nothing.

Every sound is synthesised here: band-limited triangle, square and pulse waves built by additive synthesis with numpy, shaped
and filtered with scipy. No recording, sample or existing melody is used; the notes are plain major-pentatonic steps. The
synthesis is deterministic: the only random source, a small jitter of each partial's phase, is seeded per sound, so the
waveforms are the same on every run. ffmpeg (libopus, 96 kb/s) only encodes them, in its bit-exact mode with a fixed stream
number, so the same ffmpeg and libopus give the same files; another version can change the encoded bytes but not the
waveforms (tests/test_default_sounds.py compares the packaged files with a fresh synthesis).

Shape rules for all six: fundamentals between 330 and 1100 Hz (far above a voice's pitch, and kept by a phone's small
speaker), the partials rolled off and the whole sound low-passed at 1.9-2.4 kHz (warm, not shrill), a 4-14 ms raised-cosine
onset (no transient), a smooth decay to exactly zero, mono at 48 kHz, peak -3 dBFS in the file (the settings' level_db sets
the level played). The thinking sounds are lower, slower and softer than the tool sounds.

Needs numpy and scipy (pip install scipy) and ffmpeg with libopus on PATH.

  python tools/sounds/make_state_sounds.py                 # rewrite voice_line/sounds/*.ogg
  python tools/sounds/make_state_sounds.py --out DIR       # write them to DIR instead
"""
from __future__ import annotations

import argparse
import pathlib
import subprocess

import numpy as np
from scipy.signal import butter, sosfiltfilt

RATE = 48000
PEAK_DB = -3.0
ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
DEFAULT_OUT = ROOT / "voice_line" / "sounds"


# ------------------------------------------------------------------------------------------------------------ building blocks
def t_axis(dur):
    return np.arange(int(round(dur * RATE))) / RATE


def note(n):
    """Semitones from A5 (880 Hz) -> Hz."""
    return 880.0 * 2 ** (n / 12)


def osc(t, freq, wave, seed, duty=0.5, top=3200.0, roll=1.0):
    """A band-limited wave by additive synthesis (no aliasing, no edge), partials only up to `top` Hz.
    freq: scalar or array (a glide); wave: 'tri' | 'square' | 'pulse'; roll: extra 1/k**roll softening of the partials
    (0 = the true wave). Partial phases get a small seeded jitter so nothing is phase-aligned into a sharp corner."""
    rng = np.random.default_rng(seed)
    f = np.broadcast_to(np.asarray(freq, float), t.shape)
    ph = 2 * np.pi * np.cumsum(f) / RATE
    fmax = float(np.max(f))
    x = np.zeros_like(t)
    for k in range(1, 40):
        if k * fmax > top:
            break
        if wave == "tri":
            if k % 2 == 0:
                continue
            a = (1.0 / k ** 2) * (-1) ** ((k - 1) // 2)
        elif wave == "square":
            if k % 2 == 0:
                continue
            a = 1.0 / k
        else:   # pulse of width `duty`
            a = np.sin(np.pi * k * duty) / k
        a /= k ** roll if k > 1 else 1.0
        x += a * np.sin(k * ph + 0.25 * rng.standard_normal())
    return x / (np.max(np.abs(x)) or 1)


def env(n, attack, tau, hold=0.0):
    """Raised-cosine attack, optional hold, exponential decay with time constant tau."""
    t = np.arange(n) / RATE
    e = np.exp(-np.maximum(t - attack - hold, 0) / tau)
    a = max(1, int(attack * RATE))
    e[:a] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(a) / a)
    return e


def blip(dur, freq, wave, seed, attack=0.006, tau=0.04, hold=0.0, duty=0.5, top=3000.0, roll=1.0):
    t = t_axis(dur)
    return osc(t, np.asarray(freq, float), wave, seed, duty, top, roll) * env(len(t), attack, tau, hold)


def place(total_s, events):
    out = np.zeros(int(round(total_s * RATE)))
    for s, a in events:
        i = int(round(s * RATE))
        m = min(len(a), len(out) - i)
        out[i:i + m] += a[:m]
    return out


def finish(x, fade_out=0.03, lowpass=2800):
    """DC and sub-sonic out, warm low-pass, clean fades, both ends exactly 0, peak PEAK_DB."""
    x = sosfiltfilt(butter(2, 60, "highpass", fs=RATE, output="sos"), x)
    x = sosfiltfilt(butter(4, lowpass, "lowpass", fs=RATE, output="sos"), x)
    x = x - np.mean(x)
    a, b = int(0.002 * RATE), max(1, int(fade_out * RATE))
    x[:a] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(a) / a)
    x[-b:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(b) / b)
    x[0] = x[-1] = 0.0
    return (x / np.max(np.abs(x)) * 10 ** (PEAK_DB / 20)).astype(np.float32)


def glide(t, f0, f1, shape=1.0):
    u = np.clip(t / t[-1], 0, 1) ** shape
    return f0 * (f1 / f0) ** u


# -------------------------------------------------------------------------------------------------------------- the sounds
# Pitches are semitones from A5 = 880 Hz; the notes are a major-pentatonic set on C: C5 -9, D5 -7, E5 -5, G5 -2, A5 0,
# C6 3, D6 5, E6 7.

def hearing_tick():
    """Your words are being read: one mellow rounded square-wave tick at 880 Hz, like a soft menu select."""
    return finish(blip(0.10, note(0), "square", 301, attack=0.004, tau=0.018, top=2400, roll=1.2),
                  fade_out=0.04, lowpass=2200)


def tool_blip():
    """A tool call starts: a soft two-note triangle blip up a fourth (784 -> 1047 Hz), like a menu cursor."""
    a = blip(0.07, note(-2), "tri", 101, attack=0.005, tau=0.030, hold=0.015, top=2600)
    b = blip(0.12, note(3), "tri", 102, attack=0.005, tau=0.040, hold=0.010, top=2600)
    return finish(place(0.20, [(0.0, a), (0.065, 0.8 * b)]), fade_out=0.04, lowpass=2400)


def tool_end_chirp():
    """Tool calls that ran a while have all finished: a muted three-note pentatonic chirp up (659, 784, 1047 Hz)."""
    notes = [(-5, 0.000), (-2, 0.045), (3, 0.090)]
    events = [(s, (0.85 ** i) * blip(0.12, note(n), "pulse", 201 + i, attack=0.004, tau=0.035, duty=0.25, top=2600,
                                     roll=0.8)) for i, (n, s) in enumerate(notes)]
    return finish(place(0.22, events), fade_out=0.05, lowpass=2400)


def thinking_boop():
    """Thinking, repeating: a quiet round triangle boop on one low note (440 Hz) with a tiny fall at its end."""
    t = t_axis(0.24)
    f = note(-12) * (1 - 0.03 * np.clip((t - 0.08) / 0.16, 0, 1))
    x = osc(t, f, "tri", 611, top=2000) * env(len(t), 0.014, 0.065, 0.04)
    return finish(x, fade_out=0.08, lowpass=1900)


def thinking_bubble():
    """A longer think: an 8-bit bubble, a rounded triangle note gliding up (380 -> 760 Hz), and a small second bubble."""
    t = t_axis(0.15)
    a = osc(t, glide(t, 380, 760, 0.6), "tri", 511, top=2200) * env(len(t), 0.009, 0.045, 0.03)
    t2 = t_axis(0.10)
    b = osc(t2, glide(t2, 430, 820, 0.6), "tri", 512, top=2200) * env(len(t2), 0.008, 0.03, 0.01)
    return finish(place(0.30, [(0.0, a), (0.17, 0.45 * b)]), fade_out=0.06, lowpass=2000)


def thinking_arpeggio():
    """A long think: a soft four-note pulse-wave arpeggio going down (698, 523, 440, 349 Hz), 55 ms apart."""
    notes = [-4, -9, -12, -16]
    events = [(0.055 * i, (0.9 ** i) * blip(0.14, note(n), "pulse", 411 + i, attack=0.007, tau=0.04, duty=0.125,
                                             top=2200, roll=1.2)) for i, n in enumerate(notes)]
    return finish(place(0.36, events), fade_out=0.08, lowpass=2000)


# file name (without .ogg) -> its synthesis. The names are the ones settings use as builtin:<name>.
SOUNDS = {
    "hearing-tick": hearing_tick,
    "tool-blip": tool_blip,
    "tool-end-chirp": tool_end_chirp,
    "thinking-boop": thinking_boop,
    "thinking-bubble": thinking_bubble,
    "thinking-arpeggio": thinking_arpeggio,
}


def synthesise():
    """-> {name: float32 mono waveform at RATE} of every packaged sound."""
    return {name: make() for name, make in SOUNDS.items()}


def write_ogg(x, path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(RATE), "-ac", "1", "-i", "-",
                    "-c:a", "libopus", "-b:a", "96k", "-serial_offset", "1", "-fflags", "+bitexact", "-flags:a", "+bitexact",
                    str(path)], input=x.astype("<f4").tobytes(), check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT, help="folder to write the .ogg files to")
    out = ap.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    for name, x in synthesise().items():
        write_ogg(x, out / f"{name}.ogg")
        print(f"{name}.ogg  {len(x) / RATE:.2f} s")


if __name__ == "__main__":
    main()
