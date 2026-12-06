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


# ---- retro: the event sounds, in the same 8-bit style as the six above
def retro_sent():
    """A message went in: a quick square-wave hop up a fifth (784 -> 1175 Hz), shorter than the tool blip."""
    a = blip(0.05, note(-2), "square", 121, attack=0.004, tau=0.02, top=2400, roll=1.2)
    b = blip(0.10, note(5), "square", 122, attack=0.004, tau=0.03, top=2400, roll=1.2)
    return finish(place(0.16, [(0.0, a), (0.045, 0.8 * b)]), fade_out=0.04, lowpass=2300)


def retro_finished():
    """A session finished its turn: a four-note triangle run up the pentatonic scale (523, 659, 784, 1047 Hz)."""
    notes = [-9, -5, -2, 3]
    events = [(0.06 * i, (0.9 ** i) * blip(0.16 if i == 3 else 0.09, note(n), "tri", 131 + i, attack=0.005,
                                            tau=0.07 if i == 3 else 0.03, top=2600)) for i, n in enumerate(notes)]
    return finish(place(0.42, events), fade_out=0.08, lowpass=2400)


def retro_needs_you():
    """Something waits for you: a pulse-wave call, high, low, high (880, 659, 880 Hz)."""
    notes = [(0, 0.0), (-5, 0.11), (0, 0.22)]
    events = [(s, blip(0.10, note(n), "pulse", 141 + i, attack=0.005, tau=0.035, hold=0.02, duty=0.25, top=2400,
                       roll=1.0)) for i, (n, s) in enumerate(notes)]
    return finish(place(0.40, events), fade_out=0.06, lowpass=2300)


def retro_held():
    """A session holds a message: two soft pulse notes on one pitch (659 Hz), the second a touch lower, like a hum."""
    t = t_axis(0.12)
    a = osc(t, note(-5), "pulse", 151, duty=0.125, top=2200, roll=1.2) * env(len(t), 0.008, 0.04, 0.03)
    b = osc(t, note(-5) * (1 - 0.04 * t / t[-1]), "pulse", 152, duty=0.125, top=2200, roll=1.2) * env(len(t), 0.008,
                                                                                                    0.045, 0.03)
    return finish(place(0.30, [(0.0, a), (0.15, 0.8 * b)]), fade_out=0.06, lowpass=2100)


def retro_error():
    """Something failed: a square-wave drop down the scale (784, 587, 440 Hz), the last note gliding a little lower."""
    t = t_axis(0.16)
    last = osc(t, glide(t, note(-12), note(-14), 1.0), "square", 163, top=2200, roll=1.3) * env(len(t), 0.005, 0.06, 0.03)
    events = [(0.0, blip(0.08, note(-2), "square", 161, attack=0.004, tau=0.03, top=2200, roll=1.3)),
              (0.07, 0.9 * blip(0.08, note(-7), "square", 162, attack=0.004, tau=0.03, top=2200, roll=1.3)),
              (0.14, 0.85 * last)]
    return finish(place(0.34, events), fade_out=0.07, lowpass=2100)


# ---- minimal: pure sine tones (only the fundamental), short and quiet
def sine(dur, freq, seed, attack=0.006, tau=0.03, hold=0.0):
    t = t_axis(dur)
    f = np.asarray(freq, float)
    return osc(t, f, "tri", seed, top=1.5 * float(np.max(f))) * env(len(t), attack, tau, hold)


def minimal_set():
    s = {}
    s["hearing"] = finish(sine(0.06, note(0), 701, attack=0.004, tau=0.012), fade_out=0.02, lowpass=2000)
    s["tool"] = finish(sine(0.08, note(3), 702, attack=0.004, tau=0.018), fade_out=0.03, lowpass=2000)
    s["tool_end"] = finish(place(0.16, [(0.0, sine(0.07, note(-2), 703, tau=0.02)),
                                        (0.06, 0.8 * sine(0.10, note(3), 704, tau=0.03))]), fade_out=0.04, lowpass=2000)
    s["thinking"] = finish(sine(0.16, note(-9), 705, attack=0.012, tau=0.05, hold=0.02), fade_out=0.06, lowpass=1900)
    t = t_axis(0.18)
    s["thinking_1"] = finish(osc(t, glide(t, note(-9), note(-7), 1.0), "tri", 706, top=1.5 * note(-7))
                             * env(len(t), 0.012, 0.05, 0.03), fade_out=0.06, lowpass=1900)
    s["thinking_2"] = finish(place(0.30, [(0.0, sine(0.14, note(-9), 707, attack=0.01, tau=0.045)),
                                          (0.12, 0.85 * sine(0.16, note(-12), 708, attack=0.01, tau=0.05))]),
                             fade_out=0.07, lowpass=1900)
    t = t_axis(0.10)
    s["sent"] = finish(osc(t, glide(t, note(-5), note(2), 0.7), "tri", 709, top=1.5 * note(2))
                       * env(len(t), 0.005, 0.03, 0.02), fade_out=0.03, lowpass=2000)
    s["finished"] = finish(place(0.34, [(0.0, sine(0.10, note(-2), 710, tau=0.03)),
                                        (0.09, 0.9 * sine(0.24, note(3), 711, tau=0.08))]), fade_out=0.08, lowpass=2000)
    s["needs_you"] = finish(place(0.36, [(0.12 * i, (0.9 ** i) * sine(0.08, note(0), 712 + i, tau=0.025))
                                         for i in range(3)]), fade_out=0.05, lowpass=2000)
    s["held"] = finish(place(0.28, [(0.0, sine(0.11, note(-5), 716, attack=0.01, tau=0.04)),
                                    (0.14, 0.8 * sine(0.11, note(-5), 717, attack=0.01, tau=0.04))]),
                       fade_out=0.06, lowpass=1900)
    t = t_axis(0.22)
    s["error"] = finish(osc(t, glide(t, note(-7), note(-16), 1.0), "tri", 718, top=1.5 * note(-7))
                        * env(len(t), 0.006, 0.07, 0.04), fade_out=0.07, lowpass=1900)
    return s


# ---- warm: soft mallet tones: a sine with a quickly fading partial four times above it, lower notes, rounder ends
def mallet(dur, freq, seed, tau=0.09, attack=0.006):
    t = t_axis(dur)
    f = float(freq)
    body = osc(t, f, "tri", seed, top=1.5 * f) * env(len(t), attack, tau)
    shine = osc(t, 4 * f, "tri", seed + 1000, top=6 * f) * env(len(t), attack, 0.012)
    return body + 0.3 * shine


def warm_set():
    s = {}
    s["hearing"] = finish(mallet(0.10, note(-5), 801, tau=0.03), fade_out=0.04, lowpass=1900)
    s["tool"] = finish(place(0.20, [(0.0, mallet(0.09, note(-9), 802, tau=0.035)),
                                    (0.06, 0.8 * mallet(0.13, note(-2), 803, tau=0.05))]), fade_out=0.05, lowpass=1900)
    s["tool_end"] = finish(place(0.26, [(0.0, mallet(0.10, note(-9), 804, tau=0.04)),
                                        (0.05, 0.85 * mallet(0.10, note(-5), 805, tau=0.04)),
                                        (0.10, 0.75 * mallet(0.16, note(-2), 806, tau=0.06))]), fade_out=0.06, lowpass=1900)
    s["thinking"] = finish(mallet(0.24, note(-12), 807, tau=0.08, attack=0.012), fade_out=0.08, lowpass=1800)
    s["thinking_1"] = finish(place(0.30, [(0.0, mallet(0.14, note(-12), 808, tau=0.05, attack=0.01)),
                                          (0.13, 0.7 * mallet(0.16, note(-9), 809, tau=0.06, attack=0.01))]),
                             fade_out=0.08, lowpass=1800)
    s["thinking_2"] = finish(place(0.40, [(0.07 * i, (0.88 ** i) * mallet(0.15, note(n), 810 + i, tau=0.05, attack=0.01))
                                          for i, n in enumerate([-5, -9, -12, -14])]), fade_out=0.09, lowpass=1800)
    s["sent"] = finish(place(0.20, [(0.0, mallet(0.08, note(-5), 815, tau=0.03)),
                                    (0.05, 0.85 * mallet(0.13, note(0), 816, tau=0.045))]), fade_out=0.05, lowpass=1900)
    s["finished"] = finish(place(0.46, [(0.08 * i, (0.9 ** i) * mallet(0.20 if i == 2 else 0.12, note(n), 817 + i,
                                                                       tau=0.12 if i == 2 else 0.05))
                                        for i, n in enumerate([-9, -5, -2])]), fade_out=0.10, lowpass=1900)
    s["needs_you"] = finish(place(0.44, [(0.0, mallet(0.14, note(-2), 821, tau=0.05)),
                                         (0.14, 0.9 * mallet(0.14, note(-9), 822, tau=0.05)),
                                         (0.28, 0.85 * mallet(0.16, note(-2), 823, tau=0.06))]), fade_out=0.08, lowpass=1900)
    s["held"] = finish(place(0.34, [(0.0, mallet(0.15, note(-9), 824, tau=0.06)),
                                    (0.16, 0.75 * mallet(0.16, note(-9), 825, tau=0.06))]), fade_out=0.08, lowpass=1800)
    s["error"] = finish(place(0.40, [(0.0, mallet(0.12, note(-9), 826, tau=0.05)),
                                     (0.10, 0.9 * mallet(0.12, note(-12), 827, tau=0.05)),
                                     (0.20, 0.85 * mallet(0.18, note(-16), 828, tau=0.08))]), fade_out=0.09, lowpass=1800)
    return s


# file name (without .ogg) -> its synthesis. The names are the ones settings use as builtin:<name>; voice_line/sound_sets.py
# says which state of which set each one is.
SOUNDS = {
    "hearing-tick": hearing_tick,
    "tool-blip": tool_blip,
    "tool-end-chirp": tool_end_chirp,
    "thinking-boop": thinking_boop,
    "thinking-bubble": thinking_bubble,
    "thinking-arpeggio": thinking_arpeggio,
    "sent-blip": retro_sent,
    "finished-fanfare": retro_finished,
    "needs-you-call": retro_needs_you,
    "held-hum": retro_held,
    "error-drop": retro_error,
}
for _prefix, _make in (("minimal", minimal_set), ("warm", warm_set)):
    for _state in ("hearing", "tool", "tool_end", "thinking", "thinking_1", "thinking_2", "sent", "finished", "needs_you",
                   "held", "error"):
        SOUNDS[f"{_prefix}-{_state.replace('_', '-')}"] = (lambda m=_make, s=_state: m()[s])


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
