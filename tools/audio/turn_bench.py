"""Offline: from the end of the caller's speech to the caller's words ready, before and after the early reading and the early end of turn,
and every end of turn inside an utterance (a false cut), on the benchmark's synthetic caller sessions.

    python tools/audio/turn_bench.py --sessions DIR [--out FILE] [session ...]      (default: short long pauses noisy)

DIR holds <session>/caller16k.npy and <session>/plan.json as benchmarks/harness/make_sessions.py writes them (made-up
sentences in synthetic voices; never a real recording). The models come from the configuration (models.hf_home,
models.parakeet_dir), as for the line.

The line's own parts are run: Silero VAD (pipecat), ears.TurnDetector, Smart Turn v3.2, both recognisers
(audio.first_candidate, audio.second_candidate, at once as the reader runs them), early_read.EarlyRead and the reader's
use of its plan, and hearing.decide for the admitted words. Time is virtual: the audio arrives in real time, every model
call costs what it measured on this machine, the recognisers read one piece at a time, and an end-of-turn ask holds the
hearing while it runs (as on the line). Not modelled: the echo canceller and gate (no voice of the line plays here), the
page's partial reading running beside, the browser's audio path.

Words ready = the reader has both readings; measured from the last window with voice (the detector's t_end, the same
point as the line's "s after sound" log). A false cut = a turn ended while the plan has more speech of the same
utterance after it.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import pathlib
import statistics
import sys
import time

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from voice_line import audio as A  # noqa: E402
from voice_line import early_read as ER  # noqa: E402
from voice_line import ears as E  # noqa: E402
from voice_line import hearing as K  # noqa: E402

WIN_B = E.WIN * 2
BYTES_S = 32000

CONFIGS = {
    # name: (early_end_s, early_end_prob, early_end_max_voice_s, early_read_s, early_read_segment_s); the early end is asked
    # once (hearing.early_end_every_s = 0, the default)
    "before": (0.0, 1.0, 0.0, 0.0, 0.0),
    "read+parts+end1.5": (0.2, 0.97, 1.5, 0.2, 6.0),              # the 3 Dec defaults
    "read.15+parts+end4": (0.2, 0.97, 4.0, 0.15, 6.0),            # the 4 Dec defaults
}


class Replay:
    """Silero's confidences, computed once per session, replayed for every configuration (the same windows in order)."""

    def __init__(self, confs):
        self.confs, self.i = confs, 0

    def voice_confidence(self, _w):
        c = self.confs[self.i]
        self.i += 1
        return c


def vad_confs(pcm):
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    v = SileroVADAnalyzer(sample_rate=E.RATE)
    v.set_sample_rate(E.RATE)
    return [float(np.asarray(v.voice_confidence(pcm[i:i + WIN_B])).reshape(-1)[0]) for i in range(0, len(pcm) - WIN_B + 1, WIN_B)]


class Models:
    """Each model call once per distinct input; the seconds it took are kept with the answer."""

    def __init__(self):
        self.smart, self.read = {}, {}
        self.pool = concurrent.futures.ThreadPoolExecutor(2)

    def turn(self, key, pcm):
        if key not in self.smart:
            t0 = time.monotonic()
            done, prob = A.SMART.complete(pcm[-16000 * 2 * 8:])
            self.smart[key] = (done, prob, time.monotonic() - t0)
        return self.smart[key]

    def both(self, key, pcm, speech_secs):
        if key not in self.read:
            t0 = time.monotonic()
            f2 = self.pool.submit(A.second_candidate, pcm)
            f1 = self.pool.submit(A.first_candidate, pcm, speech_secs)
            out = []
            for f in (f2, f1):
                try:
                    out.append((f.result(), time.monotonic() - t0))
                except Exception as x:  # noqa: BLE001
                    out.append((K.Reading("error", verdict="error", reason=type(x).__name__), time.monotonic() - t0))
            self.read[key] = (tuple(r for r, _ in out), [d for _, d in out])
        return self.read[key]


class VTask:
    def __init__(self, clock, finish, result):
        self.clock, self.finish, self._result = clock, finish, result

    def done(self):
        return self.clock["now"] >= self.finish - 1e-9

    def result(self):
        return self._result


ACOUSTIC = dict(origin="clean_vad", gate_confirmed=False, first_window=0, last_window=0, caller_windows=0,
                reference_windows=0, echo_voice_windows=0, detector_speech_secs=0.0, clip_secs=0.0, ended_by="")


def admitted(readings):
    h = K.decide(K.AcousticEvidence(**ACOUSTIC), tuple(readings))
    return h.text if h.accepted else ""


def run(cfg, pcm, confs, models):
    early_end_s, prob, max_voice, read_s, seg_s = cfg
    det = E.TurnDetector(vad=Replay(confs))
    det.early_end_secs, det.early_end_prob, det.early_end_max_voice = early_end_s, prob, max_voice
    early = ER.EarlyRead(read_s, seg_s, A.CFG.hearing.early_read_tail_vad)
    clock = {"now": 0.0, "busy": 0.0}
    rows = []

    def turn_abs_start(i):
        return (i + 1) * WIN_B - len(det.turn)

    def read(abs_s, abs_e, speech_secs):
        readings, secs = models.both((abs_s, abs_e, speech_secs), pcm[abs_s:abs_e], speech_secs)
        start = max(clock["now"], clock["busy"])
        clock["busy"] = start + max(secs)
        return readings, start + max(secs)

    def step(i):
        want = early.step(det)
        if want is None:
            return
        s, e, speech = want
        a0 = turn_abs_start(i)
        readings, finish = read(a0 + s, a0 + e, speech)
        early.started(det, s, e, speech, VTask(clock, finish, (readings, [finish])))

    def ended(ev, i):
        _, audio, speech_secs, t_end, why = ev
        a0 = (i + 1) * WIN_B - len(audio)
        plan = early.take(len(audio), int(round(speech_secs / E.WIN_SECS)), det.ended_quiet)
        speech = round(speech_secs, 3)
        how, ready, readings = "the whole turn", None, None
        if plan is not None and not plan.parts and plan.last is not None:
            j = plan.last
            if j.speech_secs == speech or min(j.speech_secs, speech) >= 0.2:
                readings, _ = j.task.result()
                if not any(r.verdict == "error" for r in readings):
                    ready, how = max(clock["now"], j.task.finish), "the early reading"
        elif plan is not None and plan.parts:
            seq = [p.task.result()[0] for p in plan.parts]
            if all(ER.clean(r) for r in seq):
                if plan.last is not None:
                    last, _ = plan.last.task.result()
                    fin = max(clock["now"], plan.last.task.finish, *(p.task.finish for p in plan.parts))
                    last_len = plan.last.end - plan.last.start
                else:
                    rest = round(max(0.0, speech - sum(p.speech_secs for p in plan.parts)), 3)
                    last, fin = read(a0 + plan.base, a0 + len(audio), rest)
                    last_len = len(audio) - plan.base
                if ER.clean(last):
                    readings = ER.merge(plan.parts, last_len, seq + [last])
                    ready, how = fin, f"{len(seq)} parts"
        if ready is None:
            readings, ready = read(a0, a0 + len(audio), speech)
        rows.append({"t_end": round(t_end, 3), "decided": round(clock["now"], 3), "ready": round(ready, 3),
                     "gap": round(ready - t_end, 3), "why": why, "how": how, "text": admitted(readings),
                     "audio_s": round(len(audio) / BYTES_S, 2)})

    def handle(ev, i):
        if ev[0] == "start":
            early.reset()
        elif ev[0] == "pause":
            if len(ev) > 2 and ev[2] == "early":
                step(i)
            done, p, secs = models.turn((i, len(ev[1])), ev[1])
            clock["now"] += secs
            end = det.pause_verdict(done, p)
            if end:
                handle(end, i)
        elif ev[0] == "end":
            ended(ev, i)

    for i in range(len(confs)):
        clock["now"] = max(clock["now"], (i + 1) * E.WIN_SECS)
        for ev in det.feed(pcm[i * WIN_B:(i + 1) * WIN_B], (i + 1) * E.WIN_SECS):
            handle(ev, i)
        if det.open:
            step(i)
    return rows


def wer(ref, hyp):
    r, h = K.normalized(ref), K.normalized(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
    return d[len(h)], len(r)


def score(rows, plan):
    trials = plan["trials"]
    segs = [s for s in plan["segments"] if s["kind"] == "speech"]

    def trial_of(t):
        return next((tr for tr in trials if tr["start"] - 0.5 <= t <= tr["end"] + 0.5), None)
    gaps, false_cut, false_early, early_ends, errors, words = [], 0, 0, 0, 0, 0
    by_trial = {}
    for r in rows:
        tr = trial_of(r["t_end"])
        if tr is None:
            continue
        by_trial.setdefault(tr["id"], []).append(r)
        more = any(s["trial"] == tr["id"] and s["t0"] > r["t_end"] + 0.05 for s in segs)
        early_end = "complete early" in r["why"]
        early_ends += early_end
        if more:
            false_cut += 1
            false_early += early_end
        else:
            gaps.append(r["gap"])
    for tr in trials:
        ref = " ".join(s["text"] for s in segs if s["trial"] == tr["id"])
        hyp = " ".join(r["text"] for r in by_trial.get(tr["id"], []))
        e, n = wer(ref, hyp)
        errors, words = errors + e, words + n
    gaps.sort()
    q = (lambda p: gaps[min(len(gaps) - 1, int(round(p * (len(gaps) - 1))))]) if gaps else (lambda p: None)
    return {"turn_ends": len(gaps), "words_ready_median": q(0.5), "words_ready_p90": q(0.9), "words_ready_max": q(1.0),
            "words_ready_mean": round(statistics.mean(gaps), 3) if gaps else None,
            "ends_inside_utterance": false_cut, "of_which_early_model": false_early, "early_model_ends": early_ends,
            "word_errors_pct": round(100 * errors / max(1, words), 2), "words": words,
            "how": {h: sum(r["how"] == h for r in rows) for h in sorted({r["how"] for r in rows})}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", required=True)
    ap.add_argument("--out")
    ap.add_argument("--configs", default=",".join(CONFIGS))
    ap.add_argument("names", nargs="*", default=["short", "long", "pauses", "noisy"])
    a = ap.parse_args()
    A.warm()
    models = Models()
    report = {"configs": {k: CONFIGS[k] for k in a.configs.split(",")}, "sessions": {}}
    per_turn = {}
    for name in a.names:
        d = pathlib.Path(a.sessions) / name
        x = np.load(d / "caller16k.npy")
        pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
        plan = json.loads((d / "plan.json").read_text())
        confs = vad_confs(pcm)
        report["sessions"][name] = {}
        for k in a.configs.split(","):
            rows = run(CONFIGS[k], pcm, confs, models)
            report["sessions"][name][k] = score(rows, plan)
            per_turn[f"{name}/{k}"] = rows
            print(name, k, json.dumps(report["sessions"][name][k]), flush=True)
    st = [v[2] for v in models.smart.values()]
    report["smart_turn_ms"] = {"n": len(st), "median": round(1000 * statistics.median(st), 1),
                               "p90": round(1000 * sorted(st)[int(0.9 * (len(st) - 1))], 1)} if st else None
    print(json.dumps(report["smart_turn_ms"]))
    if a.out:
        pathlib.Path(a.out).write_text(json.dumps({"report": report, "turns": per_turn}, indent=1))


if __name__ == "__main__":
    main()
