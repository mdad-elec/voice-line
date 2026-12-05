"""L audio: the line's own voice coming back is never taken for the caller's (design rule: the line must not interrupt itself).

The sound gate (gate) judged a window "caller" in a line's STEADY part on energy alone: the canceller's output is voice
and louder than the leftover it measured, OR the raw mic is louder than the echo path it measured. It learns those
leftovers only from windows where the canceller output did NOT sound like a voice, so a canceller leak that does sound like
a voice (a delay change, a codec or phone canceller artefact) is above the bar by construction. The waveform test that
the onset and the tail already use (is the mic our own sound, delayed?) was not applied there.

Self-contained: two synthetic voices (harmonic, syllable-modulated, different seeds); no models, no recordings.
Run: python3 -m unittest discover -s tests -p 'test_audio_*.py'
"""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import gate as G  # noqa: E402

RATE, WIN = 16000, 512


def voice(secs, seed, f0=120.0):
    """A voice-like signal: a gliding harmonic source through two moving resonances, in 0.2-0.4 s syllables."""
    rng = np.random.default_rng(seed)
    n = int(secs * RATE)
    t = np.arange(n) / RATE
    pitch = f0 * (1 + 0.15 * np.sin(2 * np.pi * rng.uniform(0.3, 0.8) * t + rng.uniform(0, 6)))
    phase = 2 * np.pi * np.cumsum(pitch) / RATE
    src = sum(np.sin(k * phase) / k for k in range(1, 30)) + 0.05 * rng.standard_normal(n)
    out = np.zeros(n)
    for lo in range(0, n, 1600):                    # 100 ms blocks, each with its own formants
        seg = src[lo:lo + 1600]
        spec = np.fft.rfft(seg)
        f = np.fft.rfftfreq(len(seg), 1 / RATE)
        for fc in (rng.uniform(300, 900), rng.uniform(900, 2500)):
            spec = spec * (1 + 4 * np.exp(-((f - fc) / 150) ** 2))
        out[lo:lo + 1600] = np.fft.irfft(spec, len(seg))
    env = np.zeros(n)
    i = 0
    while i < n:
        s = int(rng.uniform(0.2, 0.4) * RATE)
        env[i:i + s] = np.sin(np.linspace(0, np.pi, min(s, n - i)))
        i += s + int(rng.uniform(0.0, 0.08) * RATE)
    x = out * env
    return (x / (np.sqrt(np.mean(x ** 2)) + 1e-9) * 0.1).astype(np.float32)


def energy(x):
    return float(np.mean(np.asarray(x, np.float64) ** 2))


class Feed:
    """Drives one BargeGate window by window: our voice as the reference, the mic = its echo `delay_s` later at
    `echo_db`, plus `caller` (already at its level), plus a noise floor. The canceller is modelled by the caller: `can`."""

    def __init__(self, secs, delay_s=0.25, echo_db=-30.0, seed=1):
        self.gate = G.BargeGate()
        self.ref = voice(secs, seed)
        d = int(delay_s * RATE)
        self.echo = np.concatenate([np.zeros(d, np.float32), self.ref[:-d]]) * 10 ** (echo_db / 20)
        self.noise = np.random.default_rng(seed + 99).standard_normal(len(self.ref)).astype(np.float32) * 10 ** (-70 / 20)
        self.caller = np.zeros_like(self.ref)
        self.n = 0
        self.actions = []

    def run(self, secs, can, conf_can):
        """`can(mic_win, caller_win, echo_win)` -> the canceller's output window; `conf_can`: its VAD confidence."""
        for _ in range(int(secs * RATE / WIN)):
            a = self.n * WIN
            r, e, h = self.ref[a:a + WIN], self.echo[a:a + WIN], self.caller[a:a + WIN]
            mic = e + h + self.noise[a:a + WIN]
            c = can(mic, h, e)
            act = self.gate.window(conf_can(h), energy(c), 0.9 if energy(mic) > 1e-7 else 0.0, energy(mic), energy(r), mic, r)
            self.actions.append((self.n, act))
            self.n += 1
        return [x for x in self.actions[-int(secs * RATE / WIN):] if x[1]]


def good_canceller(mic, caller, echo):
    return caller + echo * 0.01                 # -40 dB of the echo left, the caller's voice untouched


def leaking_canceller(mic, caller, echo):
    return caller + echo * 0.5                  # a leak: -6 dB of the echo comes through and sounds like a voice


class EchoNeverCaller(unittest.TestCase):
    def test_a_canceller_leak_of_my_own_voice_is_not_caller(self):
        f = Feed(8.0)
        f.run(4.0, good_canceller, lambda h: 0.1)              # the line speaks; the gate learns this call's leftovers
        acts = f.run(2.0, leaking_canceller, lambda h: 0.9)    # the canceller leaks our own voice, voice-like
        self.assertEqual(acts, [], "our own delayed voice ducked/confirmed as the caller's")

    def test_callers_voice_over_mine_is_still_caller(self):
        f = Feed(8.0)
        f.run(4.0, good_canceller, lambda h: 0.1)
        a = 4 * RATE // WIN * WIN
        f.caller[a:a + int(1.5 * RATE)] = voice(1.5, seed=7, f0=105.0) * 10 ** (-20 / 20)     # 10 dB above the echo
        acts = f.run(2.0, leaking_canceller, lambda h: 0.9 if energy(h) > 1e-6 else 0.1)
        kinds = [k for _, k in acts]
        self.assertIn("confirm", kinds, acts)
        first = next(n for n, k in acts if k == "confirm") - f.n + int(2.0 * RATE / WIN)
        self.assertLessEqual(first * WIN / RATE, 0.6, acts)


class RawWitnessNeedsTheCancellerToAgree(unittest.TestCase):
    """Round 2. The echo bench's false 'the caller' windows (nobody speaking) came from the RAW witness: the mic louder than the
    echo path the gate had measured, while the canceller had removed most of it (median 35.8 dB removed, its VAD 0.0); in
    the caller's real barge-ins the canceller removed ~0 dB (p10 4 dB). A window is not the caller's when the canceller removed more than
    RESID_DB of it: that sound was explained by what I played."""

    def test_a_louder_echo_the_canceller_removes_is_not_caller(self):
        f = Feed(8.0)
        f.run(4.0, good_canceller, lambda h: 0.1)
        # the echo path jumps 15 dB (a burst, a delay change) and comes back through a room (0.3 s reverb): no longer a clean
        # delayed copy, so the waveform test does not recognise it (bench: echo coherence median 0.31-0.40)
        rng = np.random.default_rng(5)
        ir = np.concatenate([[1.0], rng.standard_normal(4800) * np.exp(-6.9 * np.arange(4800) / 4800) * 0.15])
        a = f.n * WIN
        f.echo[a:] = (np.convolve(f.echo, ir)[:len(f.echo)][a:] * 10 ** (15 / 20)).astype(np.float32)
        acts = f.run(2.0, lambda mic, caller, echo: caller + echo * 0.03, lambda h: 0.1)   # the canceller still removes 30 dB
        self.assertEqual(acts, [], "an echo the canceller explains was taken for the caller")


if __name__ == "__main__":
    unittest.main()


class CallerSecondHalfOverMyOnset(unittest.TestCase):
    """(2026-12-04) My reply starts in the caller's pause; the caller goes on with the rest of the caller's sentence just as my voice begins. The
    onset bar (onset_excess_db) is for bursts of my own line's start; the caller's voice back within gate.continuation_s of the caller's
    last voice is judged against the steady echo, so it is confirmed, while my own voice still never is."""

    def reply_after_pause(self, caller_db, caller_back):
        f = Feed(12.0, echo_db=-20.0)
        f.run(4.0, good_canceller, lambda h: 0.1)              # an earlier reply: the gate learns this call's echo
        a = f.n * WIN                                          # a gap with nothing of mine (a new onset follows)
        f.ref[a:a + RATE] = 0.0
        f.echo[a:a + int(1.25 * RATE)] = 0.0
        f.run(1.0, good_canceller, lambda h: 0.1)
        f.gate.done()                                          # (the caller's earlier turn is over: the next sound is judged afresh)
        for who, louder in (("raw", 1e3), ("can", 1e4)):      # at a line's start the measured leftovers are much louder
            steady = f.gate.level(who, "steady")               # (the reason for the onset bar): 30-40 dB over the steady
            f.gate.h[(who, "onset")].extend([steady * louder] * G.MIN_SAMPLES)     # part (an unconverged canceller)
        f.gate.now, f.gate.caller_back_by = 100.0, (102.0 if caller_back else 99.0)
        b = f.n * WIN + int(0.5 * RATE)                        # the caller goes on 0.5 s into my reply, 1 s of voice
        if caller_db is not None:
            f.caller[b:b + RATE] = voice(1.0, seed=7, f0=105.0) * 10 ** (caller_db / 20)
        return [k for _, k in f.run(2.0, good_canceller, lambda h: 0.9 if energy(h) > 1e-6 else 0.1)]

    def test_callers_second_half_at_my_onset_is_confirmed(self):
        kinds = self.reply_after_pause(-12.0, caller_back=True)
        self.assertIn("confirm", kinds, kinds)

    def test_without_callers_recent_voice_the_onset_bar_stands(self):
        self.assertNotIn("confirm", self.reply_after_pause(-12.0, caller_back=False))

    def test_my_own_onset_is_never_callers_in_the_window(self):
        self.assertEqual(self.reply_after_pause(None, caller_back=True), [])


class ContinuationConfirmationIsMarked(unittest.TestCase):
    def test_a_confirmation_under_the_continuation_rule_is_marked_and_cleared_at_the_turns_end(self):
        t = CallerSecondHalfOverMyOnset()
        f = Feed(12.0, echo_db=-20.0)
        f.run(4.0, good_canceller, lambda h: 0.1)
        a = f.n * WIN
        f.ref[a:a + RATE] = 0.0
        f.echo[a:a + int(1.25 * RATE)] = 0.0
        f.run(1.0, good_canceller, lambda h: 0.1)
        f.gate.done()
        for who, louder in (("raw", 1e3), ("can", 1e4)):
            steady = f.gate.level(who, "steady")
            f.gate.h[(who, "onset")].extend([steady * louder] * G.MIN_SAMPLES)
        f.gate.now, f.gate.caller_back_by = 100.0, 102.0
        b = f.n * WIN + int(0.5 * RATE)
        f.caller[b:b + RATE] = voice(1.0, seed=7, f0=105.0) * 10 ** (-12 / 20)
        kinds = [k for _, k in f.run(2.0, good_canceller, lambda h: 0.9 if energy(h) > 1e-6 else 0.1)]
        self.assertIn("confirm", kinds)
        self.assertTrue(f.gate.cont_confirmed)
        f.gate.done()
        self.assertFalse(f.gate.cont_confirmed)
