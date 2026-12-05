"""Make the caller's sessions: one 48 kHz mono WAV per session (Chromium's fake microphone) and its plan (every caller
speech segment, noise burst and trial, in WAV seconds). Same sessions for every stack.

Caller voices: Pocket TTS 4.0.1 voices marius, george, vera, javert, fantine (never alba, the agent's voice), at speeds
0.9, 1.0 and 1.12 (ffmpeg atempo). Sentences are neutral made-up text from a fixed grammar with fixed seeds (never an order
or approval), so every rerun makes the same text: benchmarks/sessions/<session>.plan.json holds the plans as measured.
Noise: babble = six TTS voices talking at once (synthetic); cough, keyboard and street (engine and car horn) from
ESC-50 (CC BY-NC 3.0, Piczak 2015; harness/fetch_noise.py puts the clips in assets/esc50; never committed).
Everything is written under runtime/ (ignored by git).

Optional "phone" session: a real recording of your own, played four times. Give it as PHONE_CLIP=<wav file> (and its words
as PHONE_CLIP_TEXT=<text file> for the word-error measure). It is read in place and never copied into the repository.
The published comparison used one short real phone recording that is not distributed.

    . benchmarks/env.sh; "$LK_PYTHON" benchmarks/harness/make_sessions.py [session ...]
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import random
import subprocess
import sys
import wave

import numpy as np
import soxr

VC = pathlib.Path(__file__).resolve().parents[1]          # the benchmarks folder
OUT = VC / "runtime/sessions"
CACHE = VC / "runtime/clips"
ESC = VC / "assets/esc50"
REAL = os.environ.get("PHONE_CLIP", "")
RATE = 16000
LEVEL_DB = -26.0
VOICES = ["marius", "george", "vera", "javert", "fantine"]
SPEEDS = [0.9, 1.0, 1.12]
LEAD = 12.0          # silence before the first caller word: the pick-up greeting plays in it

ADJ = ["old", "small", "red", "quiet", "wooden", "bright", "narrow", "tall", "round", "yellow", "gentle", "dusty"]
NOUN = ["lantern", "boat", "teacher", "river", "bakery", "garden gate", "violin", "bicycle", "market stall", "kitten",
        "fountain", "notebook", "orchard", "ferry", "lighthouse", "blanket"]
VERB = ["rested", "waited", "glowed softly", "drifted slowly", "stood still", "looked lovely", "smelled of cinnamon",
        "caught the light", "felt warm", "seemed calm", "sat empty", "turned golden"]
PLACE = ["near the harbor", "behind the library", "under the stone bridge", "at the edge of town", "beside the garden wall",
         "on the hill", "by the old mill", "across the square", "in the courtyard", "along the canal"]
WHEN = ["this morning", "after lunch", "on Sunday", "before the rain", "late in the evening", "during the fair",
        "all afternoon", "in early spring"]


def sentence(rng):
    return f"The {rng.choice(ADJ)} {rng.choice(NOUN)} {rng.choice(VERB)} {rng.choice(PLACE)} {rng.choice(WHEN)}."


def split_sentence(rng):
    """A sentence in two parts at a natural mid-sentence point (after the place, before the time)."""
    a = f"The {rng.choice(ADJ)} {rng.choice(NOUN)} {rng.choice(VERB)} {rng.choice(PLACE)}"
    return a, f"{rng.choice(WHEN)}."


_MOUTH = {}


def tts(text, voice, speed=1.0):
    key = hashlib.sha1(f"{voice}|{speed}|{text}".encode()).hexdigest()[:16]
    f = CACHE / f"{key}.npy"
    if f.exists():
        return np.load(f)
    if "m" not in _MOUTH:
        import torch
        from pocket_tts import TTSModel
        torch.set_num_threads(8)
        _MOUTH["m"] = TTSModel.load_model()
    m = _MOUTH["m"]
    if voice not in _MOUTH:
        _MOUTH[voice] = m.get_state_for_audio_prompt(voice)
    x = m.generate_audio(_MOUTH[voice], text).detach().cpu().numpy().astype(np.float32).reshape(-1)
    x = soxr.resample(x, int(m.sample_rate), RATE).astype(np.float32)
    if speed != 1.0:
        p = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "f32le", "-ar", str(RATE), "-ac", "1", "-i", "-",
                            "-filter:a", f"atempo={speed}", "-f", "f32le", "-"], input=x.tobytes(), capture_output=True, check=True)
        x = np.frombuffer(p.stdout, np.float32).copy()
    x = trim_level(x)
    CACHE.mkdir(parents=True, exist_ok=True)
    np.save(f, x)
    return x


def active_rms(x):
    a = np.abs(x) > 0.01 * np.max(np.abs(x)) if len(x) else np.zeros(0, bool)
    return float(np.sqrt(np.mean(x[a] ** 2))) if a.any() else 1e-9


def trim_level(x, level_db=LEVEL_DB):
    """Trim to the speech (10 ms frames above -50 dB of the peak frame), keep 30 ms either side, set the active level."""
    fr = 160
    n = len(x) // fr
    e = np.sqrt(np.mean(x[:n * fr].reshape(n, fr) ** 2, axis=1) + 1e-12)
    on = np.flatnonzero(20 * np.log10(e / e.max()) > -50)
    if len(on):
        x = x[max(0, on[0] * fr - 480):min(len(x), (on[-1] + 1) * fr + 480)]
    return (x * (10 ** (level_db / 20) / active_rms(x))).astype(np.float32)


def speech_bounds(x):
    """First and last speech sample (seconds) by the analyser's own rule (see analyse.py: caller frames above -45 dBFS)."""
    fr = 160
    n = len(x) // fr
    e = 20 * np.log10(np.sqrt(np.mean(x[:n * fr].reshape(n, fr) ** 2, axis=1) + 1e-12))
    on = np.flatnonzero(e > -45)
    return (on[0] * fr / RATE, (on[-1] + 1) * fr / RATE) if len(on) else (0.0, len(x) / RATE)


def load_wav(path, rate=RATE):
    with wave.open(str(path)) as w:
        sr, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return soxr.resample(x, sr, rate).astype(np.float32) if sr != rate else x


class Session:
    def __init__(self, name, reply_sentences, note=""):
        self.name, self.reply, self.note = name, reply_sentences, note
        self.parts, self.t = [], 0.0
        self.segments, self.trials, self.noises = [], [], []
        self.silence(LEAD)

    def silence(self, s):
        self.parts.append(np.zeros(int(round(s * RATE)), np.float32))
        self.t += s

    def say(self, x, text, voice, trial=None, kind="speech"):
        a, b = speech_bounds(x)
        seg = {"t0": round(self.t + a, 3), "t1": round(self.t + b, 3), "text": text, "voice": voice, "kind": kind, "trial": trial}
        self.segments.append(seg)
        self.parts.append(x)
        self.t += len(x) / RATE
        return seg

    def noise(self, x, kind, trial=None, under=False):
        """A noise burst at the current time (not advancing time when `under`: mixed under what follows)."""
        a, b = speech_bounds(x)
        n = {"t0": round(self.t + a, 3), "t1": round(self.t + b, 3), "kind": kind, "trial": trial}
        self.noises.append((self.t, x, under))
        if not under:
            self.parts.append(np.zeros(len(x), np.float32))
            self.t += len(x) / RATE
        return n

    def write(self, tail=20.0):
        self.silence(tail)
        y = np.concatenate(self.parts)
        for t, x, _ in self.noises:
            i = int(round(t * RATE))
            y[i:i + len(x)] += x[:max(0, len(y) - i)]
        d = OUT / self.name
        d.mkdir(parents=True, exist_ok=True)
        z = soxr.resample(y, RATE, 48000)
        with wave.open(str(d / "caller.wav"), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(48000)
            w.writeframes((np.clip(z, -1, 1) * 32767).astype("<i2").tobytes())
        np.save(d / "caller16k.npy", y)
        plan = {"session": self.name, "total": round(len(y) / RATE, 2), "reply_sentences": self.reply, "note": self.note,
                "segments": self.segments, "trials": self.trials}
        (d / "plan.json").write_text(json.dumps(plan, indent=1))
        print(self.name, f"{plan['total']:.0f} s", len(self.trials), "trials", flush=True)


def esc(kind, rng, secs=None):
    files = sorted(ESC.glob(f"{kind}__*.wav"))
    x = load_wav(rng.choice(files))
    if secs:
        x = x[:int(secs * RATE)]
    return x


def babble(rng, secs):
    """Six voices talking at once (the five caller voices, one twice)."""
    out = np.zeros(int(secs * RATE), np.float32)
    for v in VOICES + ["marius"]:
        x = np.concatenate([tts(sentence(rng), v) for _ in range(3)])
        s = rng.randint(0, max(1, len(x) - len(out)))
        seg = x[s:s + len(out)]
        out[:len(seg)] += seg
    return out


def at_level(x, db):
    return (x * (10 ** (db / 20) / (np.sqrt(np.mean(x ** 2)) + 1e-9))).astype(np.float32)


NOISE_DB = -32.0      # noise bursts (RMS over the burst): 6 dB under the caller's speech level


def noise_burst(kind, rng):
    if kind == "babble":
        x = babble(rng, 2.5)
    elif kind == "cough":
        x = trim_level(esc("coughing", rng), NOISE_DB)
        return x[:int(1.5 * RATE)]
    elif kind == "keyboard":
        x = esc("keyboard_typing", rng, 2.5)
    elif kind == "street":
        x = esc("engine", rng, 3.0)
        h = esc("car_horn", rng, 1.0)
        x[:len(h)] += at_level(h, -20) * 0.5
    x = at_level(x, NOISE_DB)
    fade = int(0.02 * RATE)
    x[:fade] *= np.linspace(0, 1, fade)
    x[-fade:] *= np.linspace(1, 0, fade)
    return x


def voice_speed(i):
    return VOICES[i % len(VOICES)], SPEEDS[(i // len(VOICES)) % len(SPEEDS)]


def make(name):
    rng = random.Random(f"vc-{name}")
    if name == "idle":
        s = Session(name, 8, "pick-up, 40 s silence in the call, one turn with a long reply (cost: idle and speaking)")
        s.silence(40.0)
        v, sp = voice_speed(0)
        txt = sentence(rng)
        seg = s.say(tts(txt, v, sp), txt, v, 0)
        s.trials.append({"id": 0, "kind": "short", "end": seg["t1"], "start": seg["t0"]})
        s.silence(35.0)
    elif name in ("short", "noisy"):
        s = Session(name, 2, "one sentence per turn" + (", babble or street under the speech at 6 dB below it" if name == "noisy" else ""))
        for i in range(32 if name == "short" else 16):
            v, sp = voice_speed(i)
            txt = sentence(rng)
            x = tts(txt, v, sp)
            if name == "noisy":
                kind = ["babble", "street"][i % 2]
                pad = np.zeros(int(0.5 * RATE), np.float32)
                n = babble(rng, len(x) / RATE + 1.0) if kind == "babble" else np.resize(esc("engine", rng), len(x) + len(pad) * 2)
                n = at_level(n, LEVEL_DB - 6)
                s.silence(0.0)
                t_n = s.t
                s.parts.append(pad); s.t += 0.5
                s.noises.append((t_n, n, True))
            seg = s.say(x, txt, v, i)
            if name == "noisy":
                s.silence(0.5)
            s.trials.append({"id": i, "kind": "short", "end": seg["t1"], "start": seg["t0"], "noise": kind if name == "noisy" else None})
            s.silence(9.0)
    elif name == "long":
        s = Session(name, 2, "turns of 20 to 35 s: several sentences with natural pauses of 0.25 to 0.7 s between them")
        for i in range(30):
            v, sp = voice_speed(i)
            target = rng.uniform(20, 35)
            segs, dur, texts = [], 0.0, []
            first = None
            while dur < target:
                txt = sentence(rng)
                x = tts(txt, v, sp)
                if segs:
                    p = rng.uniform(0.25, 0.7)
                    s.silence(p); dur += p
                seg = s.say(x, txt, v, i)
                first = first or seg
                segs.append(seg); dur += len(x) / RATE
            s.trials.append({"id": i, "kind": "long", "start": first["t0"], "end": segs[-1]["t1"],
                             "inner_pauses": [round(segs[k + 1]["t0"] - segs[k]["t1"], 3) for k in range(len(segs) - 1)]})
            s.silence(9.0)
    elif name == "pauses":
        s = Session(name, 2, "a sentence broken mid-way by a pause of 0.4, 0.7, 1.0, 1.5 or 2.0 s, then finished")
        order = [p for p in (0.4, 0.7, 1.0, 1.5, 2.0) for _ in range(10)]
        rng.shuffle(order)
        for i, p in enumerate(order):
            v, sp = voice_speed(i)
            a, b = split_sentence(rng)
            sa = s.say(tts(a, v, sp), a, v, i)
            s.silence(p)
            sb = s.say(tts(b, v, sp), b, v, i)
            s.trials.append({"id": i, "kind": "pause", "pause": p, "a_end": sa["t1"], "b_start": sb["t0"], "start": sa["t0"],
                             "end": sb["t1"], "real_pause": round(sb["t0"] - sa["t1"], 3)})
            s.silence(9.0)
    elif name in ("barge", "backchannel"):
        bc = name == "backchannel"
        s = Session(name, 8, "a first sentence, then while the agent speaks: " + ("a short backchannel every 5 s" if bc else
                    "a new sentence 4 s after each sentence of the caller ends"))
        v, sp = voice_speed(0)
        txt = sentence(rng)
        seg = s.say(tts(txt, v, sp), txt, v, -1)
        s.trials.append({"id": -1, "kind": "short", "start": seg["t0"], "end": seg["t1"]})
        words = ["Mm-hm.", "Okay.", "Yeah.", "Right."]
        for i in range(12 if bc else 30):
            s.silence(5.0 if bc else 4.0)
            v, sp = voice_speed(i + 1)
            txt = words[i % 4] if bc else sentence(rng)
            seg = s.say(tts(txt, v, 1.0 if bc else sp), txt, v, i)
            s.trials.append({"id": i, "kind": "backchannel" if bc else "barge", "start": seg["t0"], "end": seg["t1"], "text": txt})
        s.silence(10.0)
    elif name in ("noise", "echo25", "echo10"):
        s = Session(name, 5, "a sentence, then the agent's reply (about 16 s); " + (
            "4 s after the sentence a noise burst with no speech, or nothing (control)" if name == "noise" else
            "nothing else: the agent's own voice comes back into the mic (set by the caller run)"))
        kinds = ["babble", "street", "cough", "keyboard", "control"] * 8 if name == "noise" else ["control"] * 10
        if name == "noise":
            rng.shuffle(kinds)
        for i, k in enumerate(kinds):
            v, sp = voice_speed(i)
            txt = sentence(rng)
            seg = s.say(tts(txt, v, sp), txt, v, i)
            s.silence(4.0)
            tr = {"id": i, "kind": "noise", "noise": k, "start": seg["t0"], "end": seg["t1"]}
            if k != "control":
                x = noise_burst(k, rng)
                n = s.noise(x, k, i)
                tr.update(n_on=n["t0"], n_off=n["t1"])
                s.silence(max(0.0, 20.0 - len(x) / RATE))
            else:
                tr.update(n_on=round(s.t, 3), n_off=round(s.t + 2.5, 3))
                s.silence(20.0)
            s.trials.append(tr)
    elif name in ("prov", "pick"):
        # real-provider runs (addendum): a long lead for the pick-up (measured 3 to 17 s on the live line), then (prov)
        # 12 one-sentence turns 25 s apart, and after turns 4 and 8 a second sentence 7 s after the first (a barge-in
        # when the reply is sounding then; not counted otherwise)
        s = Session(name, 2, "real provider: pick-up" + (", 12 turns 25 s apart, 2 barge-in tries" if name == "prov" else " only"))
        s.silence(28.0)
        if name == "prov":
            for i in range(12):
                v, sp = voice_speed(i)
                txt = sentence(rng)
                seg = s.say(tts(txt, v, sp), txt, v, i)
                s.trials.append({"id": i, "kind": "short", "end": seg["t1"], "start": seg["t0"]})
                if i in (3, 7):
                    s.silence(7.0)
                    txt = sentence(rng)
                    seg = s.say(tts(txt, v, sp), txt, v, 100 + i)
                    s.trials.append({"id": 100 + i, "kind": "barge", "end": seg["t1"], "start": seg["t0"], "text": txt})
                s.silence(25.0)
        else:
            s.silence(20.0)
    elif name == "phone":
        if not REAL:
            raise SystemExit("the phone session needs PHONE_CLIP=<a wav file of your own> (see the docstring)")
        s = Session(name, 2, "a real phone recording, four times (read in place; never copied)")
        x = trim_level(load_wav(REAL))
        for i in range(4):
            seg = s.say(x, "<real recording>", "real", i, kind="real")
            s.trials.append({"id": i, "kind": "real", "start": seg["t0"], "end": seg["t1"]})
            s.silence(12.0)
    else:
        raise SystemExit(f"unknown session {name}")
    s.write()


ALL = ["idle", "short", "long", "pauses", "barge", "backchannel", "noise", "echo25", "echo10", "noisy", "prov", "pick"]
# ("phone" only when named and PHONE_CLIP is set)

if __name__ == "__main__":
    for n in sys.argv[1:] or ALL:
        make(n)
