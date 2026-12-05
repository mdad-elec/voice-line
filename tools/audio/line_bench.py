"""The line's audio, measured without anyone's voice: an echo loop, double talk, hearing, and output pacing.

SIMULATION ONLY (see phone_path.py). It runs the line's real audio shell (audio.Audio: AEC3, the sound gate, Silero,
Smart Turn, both recognisers, Pocket TTS, the mouth) and the real WebRTC leg's voice track (rtc.Voice), in
real time, with a simulated phone between them. The floor rules are the core's own table (core.FLOOR, YIELD_SECS).
Prints aggregate numbers only (JSON). Heavy: run one at a time:

  TEST_VOICES=<fixture folder> python tools/audio/line_bench.py echo --out echo.json   (models: from the configuration)

Scenarios: echo (the line talks, nobody else: every cut, duck and admitted word is false), barge (the caller speaks over the
line at set offsets: cut latency, missed cuts, words), hear (the caller's clips alone, clean and long: WER per recogniser and as
delivered, fragments per utterance; noise only: invented words), all.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import re
import struct
import sys
import time
import wave

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path(os.environ.get("BENCH_ROOT") or HERE.parent.parent).resolve()     # (a snapshot of another commit: "before")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
from voice_line import config  # noqa: E402

config.apply_model_environment(config.load())          # (the models where the configuration says; offline)
import soxr  # noqa: E402

from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import rtc as LEG  # noqa: E402
from voice_line.hearing import normalized  # noqa: E402
from phone_path import PathConfig, PhonePath, RATE  # noqa: E402

CUT_AT_CONFIRM = "round 4: any voiced time" in (ROOT / "voice_line" / "core.py").read_text()   # (the core's cut rule of the measured commit)
GATE_NEVER_CUTS = "the gate alone (its confirmation over my voice) never stops" in (ROOT / "voice_line" / "core.py").read_text()
WORDS_STOP = "the caller's words over mine" in (ROOT / "voice_line" / "core.py").read_text()     # (the core rule of 2026-11-28, if this commit has it)
if not os.environ.get("TEST_VOICES"):
    sys.exit("TEST_VOICES is not set: the folder of labelled synthetic fixture voices (clips.json and <name>_48k.wav). "
             "Make one with: python tools/make_test_voices.py <folder>")
if not pathlib.Path(config.settings().models.parakeet_dir).exists():
    sys.exit("models.parakeet_dir does not exist (voice-line fetch-models fetches the models)")
FIXTURES = pathlib.Path(os.environ["TEST_VOICES"])
CLIPS = json.loads((FIXTURES / "clips.json").read_text())

# The line's own words: neutral sentences of the kind it says, several per turn.
SCRIPT = [
    ["I'm on it.", "I'll tell you when it's in."],
    ["I'm reading the voice line's settings now.", "The canceller takes the played voice as its reference, and the gate "
     "judges every window of sound against what it measured of that voice in this call."],
    ["The open pull requests are next on my list."],
    ["I'm still running the tests, two minutes in."],
    ["That's done.", "Three tests failed in the hearing module, and the rest passed.",
     "The failures are in the overlap rule, where two readings of one sound disagree while the line is speaking.",
     "I can go into the details if you want."],
    ["There is more to it, if you want it."],
    ["I haven't got that yet."],
    ["I'm editing the sound gate now.", "The change keeps the reference and the microphone on one clock, so the echo of a "
     "sentence that was already sent is never taken for a new voice."],
]

NUM = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight",
       "9": "nine", "10": "ten"}


def words(text):
    return [NUM.get(w, w) for w in normalized(text or "")]


def edits(ref, hyp):
    """(substitutions + deletions + insertions, deletions, insertions) by Levenshtein over words."""
    n, m = len(ref), len(hyp)
    d = np.zeros((n + 1, m + 1), int)
    d[:, 0], d[0, :] = np.arange(n + 1), np.arange(m + 1)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i, j] = min(d[i - 1, j] + 1, d[i, j - 1] + 1, d[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]))
    i, j, dels, ins = n, m, 0, 0
    while i > 0 or j > 0:
        if i > 0 and j > 0 and d[i, j] == d[i - 1, j - 1] + (ref[i - 1] != hyp[j - 1]):
            i, j = i - 1, j - 1
        elif i > 0 and d[i, j] == d[i - 1, j] + 1:
            i, dels = i - 1, dels + 1
        else:
            j, ins = j - 1, ins + 1
    return int(d[n, m]), dels, ins


def clip(name, level_db=-26.0):
    with wave.open(str(FIXTURES / f"{name}_48k.wav")) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
    y = soxr.resample(x, 48000, RATE).astype(np.float32)
    nz = np.flatnonzero(np.abs(y) > 0.005)
    if len(nz):
        y = y[max(0, nz[0] - 800):nz[-1] + 800]
    rms = float(np.sqrt(np.mean(y[np.abs(y) > 0.01] ** 2))) if np.any(np.abs(y) > 0.01) else 1.0
    return y * (10 ** (level_db / 20) / rms)


def joined(names, gaps):
    parts = []
    for i, n in enumerate(names):
        parts.append(clip(n))
        if i < len(gaps):
            parts.append(np.zeros(int(gaps[i] * RATE), np.float32))
    return np.concatenate(parts), " ".join(CLIPS[n]["text"] for n in names)


# ------------------------------------------------------------------------------------------------------- one run
class Run:
    def __init__(self, cfg: PathConfig, leg_duck=True):
        self.cfg, self.leg_duck = cfg, leg_duck
        self.path = PhonePath(cfg)
        self.events = []                # (track ms, kind, detail)
        self.readings = []              # (track ms, model, text)
        self.caller = []                   # (start sample, float array, name)
        self.floor, self.ducked, self.mine = C.OPEN, False, set()
        self.turn_of = {}
        self.first_playing = {}
        self.cut_at = []
        self.late = []
        self.underrun_ms = 0.0
        self.gaps = []
        self._gap = 0.0
        self.frames_voice = 0
        self.done = False

    # the leg's half of the protocol --------------------------------------------------------------------------
    def send(self, obj):                # leg -> line (sched, playing, played, cut_at, duck_at)
        self.loop.call_soon(self.audio.on_page, obj)

    def post(self, obj):                # line -> leg
        if isinstance(obj, (bytes, bytearray)):
            magic, pid, seq, rate = struct.unpack("<IIII", obj[:16])
            if magic == A.CHUNK_MAGIC:
                self.voice.push(pid, seq & 0x7FFFFFFF, bool(seq & 0x80000000), rate, obj[16:])
            return
        t = obj.get("type")
        if t == "cut":
            self.voice.cut()
        elif t == "piece_failed":
            self.voice.fail(obj["pid"])
        elif t in ("duck", "unduck") and self.leg_duck:
            self.voice.duck(obj.get("gain", 0.18) if t == "duck" else 1.0)

    # the core's floor ----------------------------------------------------------------------------------------
    def now(self):
        return self.voice.clock_ms()

    def signal(self, sig):
        self.floor, act = C.FLOOR[(self.floor, sig)]
        if act == "duck" and not self.ducked:
            self.ducked = True
            self.events.append((self.now(), "duck", ""))
            self.audio.duck(True)
        elif act == "unduck" and self.ducked:
            self.ducked = False
            self.audio.duck(False)

    def emit(self, i):
        name = type(i).__name__
        if name == "CallerVoiceOn":
            self.events.append((self.now(), "caller_on", self.floor))
            self.signal("caller_on")
        elif name == "NearVoice":           # (round 5: near-end voice pauses my voice at once)
            if self.mine and self.floor in (C.MINE, C.BOTH):
                self.events.append((self.now(), "cut", "near"))
                self.cut_at.append(self.now())
                self.audio.cut()
                self.mine.clear()
                self.signal("my_off")
        elif name == "CallerVoiced":
            if self.floor == C.BOTH and not GATE_NEVER_CUTS and (i.secs > 0 if CUT_AT_CONFIRM else i.secs >= C.YIELD_SECS):
                self.events.append((self.now(), "cut", ""))
                self.cut_at.append(self.now())
                self.audio.cut()
                self.mine.clear()
                self.signal("my_off")
        elif name == "CallerTurnEnd":
            ac = (i.evidence or {}).get("acoustic") or {}
            self.events.append((self.now(), "heard", i.text, i.more, (i.evidence or {}).get("lexical_uncertain"),
                                ac.get("reference_windows"), ac.get("clean_caller_secs"), ac.get("origin")))
            if WORDS_STOP and self.floor == C.BOTH and self.mine and not C.is_confirmation(i.text):
                self.events.append((self.now(), "cut", "the caller's words"))
                self.cut_at.append(self.now())
                self.audio.cut()
                self.mine.clear()
                self.signal("my_off")
            if not i.more:
                self.signal("caller_off")
        elif name == "HearingUncertain":
            self.events.append((self.now(), "uncertain", str((i.evidence or {}).get("reason", "")), i.more, C.caller_sound(i.evidence)))
            if not i.more:
                self.signal("caller_off")
        elif name == "PiecePlaying":
            if i.pid in self.mine:
                self.first_playing.setdefault(self.turn_of.get(i.pid), self.now())
                self.signal("my_on")
        elif name in ("PiecePlayed", "PieceFailed"):
            if i.pid in self.mine:
                self.mine.discard(i.pid)
                if not self.mine:
                    self.signal("my_off")

    # tasks ------------------------------------------------------------------------------------------------------
    async def sender(self):
        to16 = soxr.ResampleStream(48000, RATE, 1, dtype="float32")
        while not self.done:
            t_before = self.voice.t
            f = await self.voice.recv()
            self.late.append(time.monotonic() - (self.voice.t0 + t_before / 48000))
            a = f.to_ndarray().reshape(-1)
            if self.voice.started and not self.voice.buf:
                nz = np.flatnonzero(a)
                short = len(a) - (nz[-1] + 1 if len(nz) else 0)
                if short:
                    self.underrun_ms += short / 48
                    self._gap += short / 48
            elif self._gap:
                self.gaps.append(self._gap)
                self._gap = 0.0
            if np.any(a):
                self.frames_voice += 1
            y = to16.resample_chunk(a.astype(np.float32) / 32768)
            self.path.play((np.clip(y, -1, 1) * 32767).astype(np.int16))

    async def mic(self):
        await self.voice.clock_started.wait()
        k, seq, before = 0, 0, 0
        while not self.done:
            target = (k + 1) * 40.0
            wait = (target - self.now()) / 1000
            if wait > 0:
                await asyncio.sleep(wait)
            start, n = k * 640, 640
            caller = None
            for s0, x, _ in self.caller:
                lo, hi = max(start, s0), min(start + n, s0 + len(x))
                if hi > lo:
                    caller = np.zeros(n, np.float32) if caller is None else caller
                    caller[lo - start:hi - start] += x[lo - s0:hi - s0]
            pcm = self.path.mic(start, n, caller)
            hdr = struct.pack("<HBBIIII", 0xE1A5, 1, 0, seq, 48000, before & 0xFFFFFFFF, int(target) & 0xFFFFFFFF)
            seq, before, k = seq + 1, before + 640 * 3, k + 1
            await self.audio.feed(hdr + pcm.tobytes())

    async def say_turn(self, turn, sentences, timeout=60.0):
        pids = []
        for s in sentences:
            pid = 1000 * turn + len(pids) + 1
            pids.append(pid)
            self.mine.add(pid)
            self.turn_of[pid] = turn
            self.audio.say(C.Say(pid, turn, s))
        self.audio.close(turn)
        t0 = time.monotonic()
        while self.mine & set(pids) and time.monotonic() - t0 < timeout:
            await asyncio.sleep(0.05)

    async def settle(self, secs):
        await asyncio.sleep(secs)

    def place_caller(self, x, name, after_ms):
        s0 = int((self.now() + after_ms) * RATE / 1000)
        self.caller.append((s0, x, name))
        return s0

    async def run(self, body):
        self.loop = asyncio.get_running_loop()
        self.audio = A.Audio(self.post, self.emit, {"ctx_rate": 48000}, log=lambda *a: None)
        self.voice = LEG.Voice(self)
        self.pause_kinds = []                       # (track ms, "fast" | "slow"): which near-end rule paused my voice
        if hasattr(self.audio, "_near_window"):
            orig_near = self.audio._near_window

            def near_window(near, is_caller, at, _o=orig_near, _a=self.audio):
                fired = _o(near, is_caller, at)
                if fired:
                    self.pause_kinds.append((self.now(), "fast" if _a.near_caller_run >= getattr(A, "NEAR_WINS", 6) else "slow"))
                return fired
            self.audio._near_window = near_window
        orig_first, orig_second = A.first_candidate, A.second_candidate

        def first(pcm, secs):
            r = orig_first(pcm, secs)
            self.readings.append((self.now(), "moonshine", r.text))
            return r

        def second(pcm):
            r = orig_second(pcm)
            self.readings.append((self.now(), "parakeet", r.text))
            return r
        A.first_candidate, A.second_candidate = first, second
        tasks = [asyncio.ensure_future(self.sender()), asyncio.ensure_future(self.mic())]
        try:
            await self.voice.clock_started.wait()
            await body(self)
        finally:
            self.done = True
            A.first_candidate, A.second_candidate = orig_first, orig_second
            gate = self.audio.hearing.gate.measured()
            await self.audio.end()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return gate

    def output_stats(self):
        late = np.array(self.late) * 1000
        return {"voice_s": round(self.frames_voice * 0.02, 1), "underrun_ms": round(self.underrun_ms, 1),
                "gaps_inside_sentences": len(self.gaps), "longest_gap_ms": round(max(self.gaps), 1) if self.gaps else 0.0,
                "frame_late_ms_p50": round(float(np.percentile(late, 50)), 1), "p99": round(float(np.percentile(late, 99)), 1),
                "max": round(float(late.max()), 1), "frames_over_20ms_late": int(np.sum(late > 20))}


# ------------------------------------------------------------------------------------------------------- scenarios
ECHO_PATHS = [  # (D ms, steady dB, burst dB): the spread of an earlier build's per-call measurements (echo path -120..-40, onset -120..-10)
    (120, -60, -30), (250, -60, -30), (400, -60, -30),
    (250, -45, -20), (400, -45, -20), (250, -35, -12),
]


async def echo_case(cfg, leg_duck):
    r = Run(cfg, leg_duck)

    async def body(r):
        await r.settle(0.5)
        for i, t in enumerate(SCRIPT):
            await r.say_turn(i + 1, t)
            await r.settle(1.2 if i % 2 else 0.4)
        await r.settle(2.0)
    gate = await r.run(body)
    false_words = sum(len(words(e[2])) for e in r.events if e[1] == "heard")
    return {"path": cfg.label(), "cuts": sum(e[1] == "cut" for e in r.events), "ducks": sum(e[1] == "duck" for e in r.events),
            "caller_on": sum(e[1] == "caller_on" for e in r.events), "admitted_lines": sum(e[1] == "heard" for e in r.events),
            "admitted_words_of_own_voice": false_words, "uncertain": sum(e[1] == "uncertain" for e in r.events),
            # what the line would answer to nobody: the copy's reply for an admitted line, "I didn't catch that." for the caller's-sound
            "admitted_own_speech": [(e[2], e[5], e[6], e[7]) for e in r.events if e[1] == "heard"],     # (the line's own words: no one else's)
            "spoken_replies_to_echo": sum(e[1] == "heard" or (e[1] == "uncertain" and e[4]) for e in r.events),
            "spoken_uncertain_reasons": [e[2] for e in r.events if e[1] == "uncertain" and e[4]],
            "gate": {k: gate.get(k) for k in ("echo_path_db", "echo_path_onset_db", "ducks", "confirmed", "released")},
            "output": r.output_stats()}


BARGE_CLIPS = ["cmd_stop", "barge_short", "barge", "q_status"]


async def barge_case(cfg, leg_duck, offsets=(0.3, 1.5, 3.0)):
    r = Run(cfg, leg_duck)
    rows = []

    async def body(r):
        await r.settle(0.5)
        turn = 100
        long_turn = SCRIPT[4]
        for name in BARGE_CLIPS:
            for off in offsets:
                turn += 1
                x = clip(name)
                start_cuts = len(r.cut_at)
                task = asyncio.ensure_future(r.say_turn(turn, long_turn, timeout=40))
                while turn not in r.first_playing and not task.done():
                    await asyncio.sleep(0.01)
                s0 = r.place_caller(x, name, off * 1000 + cfg.delay_ms)
                await asyncio.sleep(len(x) / RATE + off + cfg.delay_ms / 1000 + 2.5)
                cut = r.cut_at[start_cuts] if len(r.cut_at) > start_cuts else None
                arrive = s0 * 1000 / RATE
                kind = next((k for t, k in r.pause_kinds if t >= s0 * 1000 / RATE - 200), None)
                rows.append({"clip": name, "offset": off, "cut": cut is not None, "pause_rule": kind,
                             "cut_ms_after_his_voice": None if cut is None else round(cut - arrive),
                             "cut_before_his_voice": cut is not None and cut < arrive})
                if not task.done():
                    r.audio.cut()
                    r.mine.clear()
                    r.signal("my_off")
                await task
                await r.settle(2.0)
    await r.run(body)
    lat = [x["cut_ms_after_his_voice"] for x in rows if x["cut"] and not x["cut_before_his_voice"]]
    return {"path": cfg.label(), "cases": len(rows), "cut": sum(x["cut"] for x in rows),
            "missed": sum(not x["cut"] for x in rows), "cut_before_he_spoke": sum(x["cut_before_his_voice"] for x in rows),
            "cut_latency_ms_median": float(np.median(lat)) if lat else None, "cut_latency_ms_max": max(lat) if lat else None,
            "missed_by_clip": {n: sum(1 for x in rows if x["clip"] == n and not x["cut"]) for n in BARGE_CLIPS},
            "over_700ms": [x for x in rows if x["cut_ms_after_his_voice"] is not None and x["cut_ms_after_his_voice"] > 700]}


REPLY_CLIPS = ["say_yes", "go_on", "cmd_stop", "yes_two", "say_again", "voice_use"]


async def reply_case(cfg, leg_duck, gaps=(0.3, 0.8)):
    """The caller's short reply soon after my sentence ends (inside the echo tail): accepted with words, or lost."""
    r = Run(cfg, leg_duck)
    rows = []

    async def body(r):
        await r.settle(0.5)
        turn = 200
        for name in REPLY_CLIPS:
            for gap in gaps:
                turn += 1
                await r.say_turn(turn, ["The tests passed, and the build is ready to ship."])
                x = clip(name)
                s0 = r.place_caller(x, name, gap * 1000 + cfg.delay_ms)
                await asyncio.sleep(len(x) / RATE + gap + cfg.delay_ms / 1000 + 3.0)
                t0 = s0 * 1000 / RATE
                heard = [e for e in r.events if e[1] == "heard" and e[0] >= t0]
                rows.append({"clip": name, "gap": gap, "accepted": bool(heard),
                             "words_ok": bool(heard) and words(" ".join(e[2] for e in heard)) == words(CLIPS[name]["text"])})
                await r.settle(1.0)
    await r.run(body)
    return {"path": cfg.label(), "cases": len(rows), "accepted": sum(x["accepted"] for x in rows),
            "words_exact": sum(x["words_ok"] for x in rows),
            "lost_by_clip": {n: sum(1 for x in rows if x["clip"] == n and not x["accepted"]) for n in REPLY_CLIPS}}


HEAR_SHORT = ["cmd_stop", "say_yes", "go_on", "say_again", "chat_hello", "what_are_you", "q_status", "q_second", "barge",
              "meant_prs", "brief_live_with", "chat_recall", "number_three", "yes_two", "voice_use", "still_working"]
HEAR_LONG = [(["long_ask"], []), (["long_pause"], []), (["long_think"], []),
             (["long_think", "long_ask"], [0.9]), (["long_pause", "long_think", "long_ask"], [1.0, 0.7])]


async def hear_case(cfg):
    r = Run(cfg, True)
    items = []

    async def body(r):
        await r.settle(1.0)
        seq = [(n, clip(n), CLIPS[n]["text"]) for n in HEAR_SHORT]
        for names, gaps in HEAR_LONG:
            x, text = joined(names, gaps)
            seq.append(("+".join(names), x, text))
        for name, x, text in seq:
            s0 = r.place_caller(x, name, 100)
            items.append((name, s0 * 1000 / RATE, text, len(x) / RATE))
            await asyncio.sleep(len(x) / RATE + 4.5)
        # noise only: 20 s of the noise floor raised to -45 dBFS, with clicks
        items.append(("noise", r.now(), "", 20.0))
        rng = np.random.default_rng(3)
        noise = (rng.standard_normal(20 * RATE) * 10 ** (-45 / 20)).astype(np.float32)
        for k in range(12):
            p = rng.integers(0, len(noise) - 400)
            noise[p:p + 160] += rng.standard_normal(160).astype(np.float32) * 0.2
        r.place_caller(noise, "noise", 100)
        await asyncio.sleep(24.0)
    await r.run(body)
    out = {"path": cfg.label(), "short": {}, "long": {}, "noise": {}}
    tot = {k: [0, 0, 0, 0] for k in ("parakeet", "moonshine", "delivered")}     # errors, ref words, deletions, insertions
    for idx, (name, t0, text, secs) in enumerate(items):
        t1 = items[idx + 1][1] if idx + 1 < len(items) else 1e12
        hyps = {"parakeet": [], "moonshine": []}
        for t, model, txt in r.readings:
            if t0 <= t < t1 + 1000:
                hyps[model].append(txt)
        heard = [e for e in r.events if e[1] in ("heard", "uncertain") and t0 <= e[0] < t1 + 1000]
        delivered = " ".join(e[2] for e in heard if e[1] == "heard")
        row = {"secs": round(secs, 1), "fragments": len(heard), "not_caught": sum(e[1] == "uncertain" for e in heard),
               "said_back": sum(1 for e in heard if e[1] == "heard" and e[4])}
        ref = words(text)
        for k, hyp in (("parakeet", " ".join(hyps["parakeet"])), ("moonshine", " ".join(hyps["moonshine"])), ("delivered", delivered)):
            e, dels, ins = edits(ref, words(hyp))
            if name == "noise":
                row[k + "_invented_words"] = len(words(hyp))
            else:
                row[k + "_wer"] = round(e / max(1, len(ref)), 3)
                if "+" in name or name.startswith("long"):
                    tot_k = tot.setdefault("long_" + k, [0, 0, 0, 0])
                else:
                    tot_k = tot[k]
                tot_k[0] += e
                tot_k[1] += len(ref)
                tot_k[2] += dels
                tot_k[3] += ins
        group = "noise" if name == "noise" else ("long" if ("+" in name or name.startswith("long")) else "short")
        out[group][name] = row
    out["wer"] = {k: {"wer": round(v[0] / max(1, v[1]), 3), "deleted": v[2], "inserted": v[3], "ref_words": v[1]} for k, v in tot.items()}
    return out


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("scenario", choices=["echo", "barge", "hear", "reply", "all"])
    p.add_argument("--paths", default="all", help="indices into ECHO_PATHS, comma separated, or all")
    p.add_argument("--leg-duck", type=int, default=1, help="1: the leg lowers its output on a duck (earlier builds); 0: it does not")
    p.add_argument("--loss", type=float, default=0.02)
    p.add_argument("--label", default="")
    p.add_argument("--out", type=pathlib.Path)
    a = p.parse_args()
    t0 = time.monotonic()
    await asyncio.get_running_loop().run_in_executor(None, A.warm)
    paths = ECHO_PATHS if a.paths == "all" else [ECHO_PATHS[int(i)] for i in a.paths.split(",")]
    res = {"label": a.label, "leg_duck": bool(a.leg_duck), "simulation": True}
    if a.scenario in ("echo", "all"):
        res["echo"] = []
        for d, s, b in paths:
            res["echo"].append(await echo_case(PathConfig(delay_ms=d, steady_db=s, burst_db=b, loss=a.loss), bool(a.leg_duck)))
            print(json.dumps(res["echo"][-1]), flush=True)
        ec = res["echo"]
        voice_min = sum(x["output"]["voice_s"] for x in ec) / 60
        res["echo_total"] = {"voice_min": round(voice_min, 2), "cuts": sum(x["cuts"] for x in ec),
                             "cuts_per_voice_min": round(sum(x["cuts"] for x in ec) / max(voice_min, 1e-9), 2),
                             "ducks": sum(x["ducks"] for x in ec), "admitted_words_of_own_voice": sum(x["admitted_words_of_own_voice"] for x in ec),
                             "confirmed_from_echo": sum(x["gate"]["confirmed"] for x in ec),
            "spoken_replies_to_echo": sum(x["spoken_replies_to_echo"] for x in ec),
                             "underrun_ms": round(sum(x["output"]["underrun_ms"] for x in ec), 1)}
    if a.scenario in ("barge", "all"):
        res["barge"] = []
        for d, s, b in (paths[:1] if a.scenario == "all" else paths):
            res["barge"].append(await barge_case(PathConfig(delay_ms=d, steady_db=s, burst_db=b, loss=a.loss), bool(a.leg_duck)))
            print(json.dumps(res["barge"][-1]), flush=True)
    if a.scenario == "reply":
        res["reply"] = []
        for d, s, b in paths:
            res["reply"].append(await reply_case(PathConfig(delay_ms=d, steady_db=s, burst_db=b, loss=a.loss), bool(a.leg_duck)))
            print(json.dumps(res["reply"][-1]), flush=True)
    if a.scenario in ("hear", "all"):
        res["hear_clean"] = await hear_case(PathConfig(delay_ms=250, opus=False, loss=0.0, rt60=0.05, noise_db=-80))
        print(json.dumps(res["hear_clean"]["wer"]), flush=True)
        res["hear_phone"] = await hear_case(PathConfig(delay_ms=250, loss=a.loss, rt60=0.2, noise_db=-60))
        print(json.dumps(res["hear_phone"]["wer"]), flush=True)
    res["wall_s"] = round(time.monotonic() - t0)
    text = json.dumps(res, indent=1)
    if a.out:
        a.out.write_text(text)
    print(text)


if __name__ == "__main__":
    asyncio.run(main())
