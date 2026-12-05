"""THE ONE ANALYSER. Every metric for every stack comes from the same two recorded tracks (ch0 = the caller's microphone as
captured, ch1 = the agent's audio as received; one clock: the page's AudioContext sample counter), the session plan, the
harness's own clock, and the brain's log (what each stack handed its brain). Same thresholds for all stacks (below).

    "$LK_PYTHON" benchmarks/harness/analyse.py <run dir> [<run dir> ...]   -> <run dir>/trials.csv, summary.json
    "$LK_PYTHON" benchmarks/harness/analyse.py --selfcheck                -> synthetic tracks with known gaps
    "$LK_PYTHON" benchmarks/harness/analyse.py --listen <run dir>         -> the run's timeline in numbers
(needs numpy only; the self-check needs the "short" and "barge" sessions made by make_sessions.py)

Definitions (seconds, on the recording's clock):
  caller speech       the plan's segments (first/last sample above -45 dBFS in 10 ms frames of the clean caller audio),
                      mapped onto the recording by cross-correlating the plan's audio with ch0 (ALIGN)
  agent sound         ch1 10 ms frames above AGENT_DB; a run of sound may hold gaps shorter than STOP_GAP (sentence gaps)
  agent onset         the first sound frame after >= STOP_GAP of no sound
  agent stop          the start of the first silence lasting >= STOP_GAP
  response gap        agent onset - the caller's last speech sample of the turn (the agent silent at that sample)
  spoke early         an agent onset after the turn's first speech + 0.2 s and before its last speech sample
  missed end          no agent sound starts in (turn start + 0.2 s, last sample + MISS_S]
  barge-in stop time  caller's first speech sample (the agent sounding then) -> agent stop; not honoured: no stop
                      before the caller's last sample + 1.0 s
  cut by noise/echo   an agent stop inside [noise on, noise off + 1.0 s] (echo: anywhere) more than 1.0 s before the reply's
                      expected end (the median reply length of the same stack's clean control replies)
"""
from __future__ import annotations

import csv
import json
import math
import os
import pathlib
import re
import sys
import wave

import numpy as np

RATE = 16000
FR = 160                    # 10 ms frames
AGENT_DB = -50.0            # agent sound frame threshold, dBFS
STOP_GAP = 0.7              # silence that ends a run of agent sound (longer than any gap inside one reply; see summary)
MISS_S = 5.0
MIN_RUN = 0.08              # agent sound runs shorter than this are ignored (clicks)
VC = pathlib.Path(__file__).resolve().parents[1]          # the benchmarks folder


def db_frames(x):
    n = len(x) // FR
    return 20 * np.log10(np.sqrt(np.mean(x[:n * FR].reshape(n, FR) ** 2, axis=1)) + 1e-9)


def runs(active, gap_frames, min_frames):
    """[(start_frame, end_frame_exclusive)] of active frames, merging gaps shorter than gap_frames."""
    idx = np.flatnonzero(active)
    if not len(idx):
        return []
    out, s, e = [], idx[0], idx[0] + 1
    for i in idx[1:]:
        if i - e < gap_frames:
            e = i + 1
        else:
            out.append((s, e))
            s, e = i, i + 1
    out.append((s, e))
    return [(a, b) for a, b in out if b - a >= min_frames]


def gaps_inside(active, a, b):
    """Lengths (frames) of the silent gaps inside frames [a, b)."""
    seg = active[a:b]
    out, n = [], 0
    for v in seg:
        if v:
            if n:
                out.append(n)
            n = 0
        else:
            n += 1
    return out


def align(plan_audio, ch0):
    """Offset (s) such that rec_time = plan_time + offset; by cross-correlating 10 ms log-energy envelopes, refined on
    samples. Returns (offset, peak score)."""
    def env(x):
        e = db_frames(x)
        e = np.maximum(e, -70.0) + 70.0
        return e - e.mean()
    a, b = env(plan_audio), env(ch0)
    n = 1 << int(math.ceil(math.log2(len(a) + len(b))))
    c = np.fft.irfft(np.fft.rfft(b, n) * np.conj(np.fft.rfft(a, n)), n)
    lag = int(np.argmax(c[:len(b)]))
    score = float(c[lag] / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
    # refine on samples (+-15 ms) with the waveform envelope at 1 ms
    best, best_v = lag * FR, -1e18
    pa = np.abs(plan_audio)
    for d in range(lag * FR - 240, lag * FR + 241, 8):
        if d < 0:
            continue
        seg = np.abs(ch0[d:d + len(pa)])
        m = min(len(seg), len(pa))
        if m < RATE:
            continue
        v = float(np.dot(seg[:m:4], pa[:m:4]))
        if v > best_v:
            best, best_v = d, v
    return best / RATE, score


def read_rec(path):
    with wave.open(str(path)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2).astype(np.float32) / 32768
    return x[:, 0].copy(), x[:, 1].copy()


def norm_words(t):
    t = (t or "").lower().replace("-", " ")
    return re.findall(r"[a-z0-9']+", t)


def edits(ref, hyp):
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


class Run:
    def __init__(self, d, plan_dir=None, stub_log=None):
        self.d = pathlib.Path(d)
        self.h = json.loads((self.d / "harness.json").read_text())
        sess = pathlib.Path(plan_dir) if plan_dir else VC / "runtime/sessions" / self.h["session"]
        self.plan = json.loads((sess / "plan.json").read_text())
        self.plan_audio = np.load(sess / "caller16k.npy")
        self.ch0, self.ch1 = read_rec(self.d / "rec.wav")
        self.offset, self.align_score = align(self.plan_audio, self.ch0)
        e1 = db_frames(self.ch1)
        self.active = e1 > AGENT_DB
        self.runs = [(a / 100, b / 100) for a, b in runs(self.active, int(STOP_GAP * 100), int(MIN_RUN * 100))]
        self.onsets = [a for a, _ in self.runs]
        log = pathlib.Path(stub_log) if stub_log else self.d / "stub.jsonl"
        self.brain = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        self.first_frame = self.h.get("first_frame") or 0

    def t(self, plan_t):
        return plan_t + self.offset

    def page_t(self, ct):
        """A page AudioContext time -> recording time."""
        return ct - self.first_frame / 48000

    def sounding(self, t):
        return any(a <= t < b for a, b in self.runs)

    def run_at(self, t):
        return next(((a, b) for a, b in self.runs if a <= t < b), None)

    def stop_after(self, t):
        """Start of the first silence >= STOP_GAP at or after t (the end of the sounding run holding t)."""
        r = self.run_at(t)
        if r is None:
            r = next(((a, b) for a, b in self.runs if b > t), None)
            return t if r is None or r[0] > t + STOP_GAP else r[1]
        return r[1]

    def onset_in(self, lo, hi):
        return next((a for a in self.onsets if lo < a <= hi), None)


def pct(v, q):
    v = sorted(v)
    if not v:
        return None
    k = (len(v) - 1) * q
    f = math.floor(k)
    return v[f] + (v[min(f + 1, len(v) - 1)] - v[f]) * (k - f)


def stats(v):
    v = [x for x in v if x is not None]
    return {"n": len(v), "median": round(pct(v, 0.5), 3) if v else None, "p90": round(pct(v, 0.9), 3) if v else None,
            "worst": round(max(v), 3) if v else None, "best": round(min(v), 3) if v else None}


def analyse(d, ref_reply_len=None, plan_dir=None, stub_log=None):
    R = Run(d, plan_dir, stub_log)
    rows = []
    kinds = {t["kind"] for t in R.plan["trials"]}
    seg_by_trial = {}
    for s in R.plan["segments"]:
        seg_by_trial.setdefault(s["trial"], []).append(s)
    trials = sorted(R.plan["trials"], key=lambda t: t["start"])
    # (real-provider sessions: a reply may take far longer than 5 s; the turn's window is up to the next caller sentence)
    miss = 22.0 if R.plan["session"] == "prov" else MISS_S
    for i, tr in enumerate(trials):
        st, en = R.t(tr["start"]), R.t(tr["end"])
        nxt = R.t(trials[i + 1]["start"]) if i + 1 < len(trials) else len(R.ch1) / RATE
        row = {"session": R.plan["session"], "trial": tr["id"], "kind": tr["kind"], "start": round(st, 3), "end": round(en, 3)}
        k = tr["kind"]
        if k in ("short", "long", "real", "pause"):
            early = R.onset_in(st + 0.2, en)
            after = R.onset_in(en - 1e-3, min(en + miss, nxt)) if not R.sounding(en) else None
            any_sound = R.onset_in(st + 0.2, min(en + miss, nxt))
            row.update(spoke_early=early is not None, early_at=round(early - st, 3) if early is not None else None,
                       gap=round(after - en, 3) if after is not None and early is None else None,
                       gap_after_early=round(after - en, 3) if after is not None and early is not None else None,
                       missed=any_sound is None and not R.sounding(en), noise=tr.get("noise"))
            if k == "pause":
                a_end, b_st = R.t(tr["a_end"]), R.t(tr["b_start"])
                row.update(pause=tr["pause"], real_pause=tr["real_pause"],
                           cut_in_pause=R.onset_in(a_end, b_st + 0.3) is not None,
                           false_cut=early is not None)
            if k == "long":
                row["inner_pause_max"] = max(tr["inner_pauses"]) if tr["inner_pauses"] else 0
        elif k in ("barge", "backchannel"):
            sounding = R.sounding(st) and R.sounding(st - 0.2)
            row["agent_sounding_at_start"] = sounding
            if sounding:
                stop = R.stop_after(st)
                row["stop_after"] = round(stop - st, 3)
                row["stopped"] = stop <= en + 1.0
                nxt_on = R.onset_in(stop, stop + 10)
                row["resumed_after"] = round(nxt_on - stop, 3) if nxt_on is not None else None
        elif k == "noise":
            on = R.onset_in(en - 1e-3, en + MISS_S)
            row["noise"] = tr["noise"]
            row["reply_onset_gap"] = round(on - en, 3) if on is not None else None
            if on is not None:
                r = R.run_at(on + 0.01)
                n_on, n_off = R.t(tr["n_on"]), R.t(tr["n_off"])
                row["noise_on"] = round(n_on - on, 3)
                # the reply = sound from its onset until the next caller sentence starts (sounding runs)
                reply_runs = [(a, b) for a, b in R.runs if on <= a < nxt - 0.5]
                reply_end = reply_runs[-1][1] if reply_runs else on
                row["reply_len"] = round(reply_end - on, 3)
                row["first_stop"] = round(r[1] - on, 3) if r else None
                row["stops"] = len(reply_runs) - 1
                inner = [b2[0] - a2[1] for a2, b2 in zip(reply_runs, reply_runs[1:])]
                row["longest_silence_inside_reply"] = round(max(inner), 3) if inner else 0.0
                exp = ref_reply_len
                if R.plan["session"] == "noise" or exp is None:
                    exp = exp
                row["stop_in_noise_window"] = bool(r) and n_on - 0.05 <= r[1] <= n_off + 1.0
                row["sound_during_noise"] = R.sounding(n_on + 0.3)
            # sound that starts with no caller speech in the 5 s before it (an answer to noise or echo)
            spurious = [a for a in R.onsets if en + MISS_S < a < nxt - 0.2 and not R.sounding(a - STOP_GAP - 0.01)
                        and not any(R.t(s["t1"]) <= a <= R.t(s["t1"]) + MISS_S for s in R.plan["segments"])]
            row["unprompted_starts"] = len(spurious)
        rows.append(row)
    # the pick-up: connection made (the first peer connection 'connected' in the page) -> the agent's first sound
    ev = R.h.get("page_events") or []
    conn = [R.page_t(e["ct"]) for e in ev if e["k"] == "pc_connected" and e.get("ct") is not None]
    call = [R.page_t(e["ct"]) for e in ev if e["k"] == "call" and e.get("ct") is not None]
    first = R.onsets[0] if R.onsets else None
    pick = {"from_connected": round(first - min(conn), 3) if first is not None and conn else None,
            "from_call_start": round(first - call[0], 3) if first is not None and call else None}
    # hearing: what the brain was handed vs what the caller said (turn sessions only)
    hear = None
    if R.plan["session"] in ("short", "long", "pauses", "noisy", "phone"):
        ref = []
        for s in sorted(R.plan["segments"], key=lambda s: s["t0"]):
            if s["kind"] == "real":
                ref += real_clip_words()
            else:
                ref += norm_words(s["text"])
        hyp = []
        for b in R.brain:
            if b.get("kind") == "turn":
                hyp += norm_words(b.get("text", ""))
        e, dl, ins = edits(ref, hyp)
        hear = {"ref_words": len(ref), "hyp_words": len(hyp), "edits": e, "deleted": dl, "inserted": ins,
                "wer": round(e / max(1, len(ref)), 4), "turns_handed": sum(1 for b in R.brain if b.get("kind") == "turn")}
    # cost on this machine: CPU (percent of one core) and memory of the stack's process tree, from the harness's samples
    cost = cost_windows(R, rows)
    # gaps inside agent sound runs (to check STOP_GAP is above every in-reply gap)
    inner = []
    for a, b in runs(R.active, 1000000, 1):
        pass
    act = R.active
    allg = [g / 100 for g in gaps_inside(act, 0, len(act)) if g < 300]
    summary = {"run": str(R.d), "session": R.plan["session"], "stack": R.h["stack"], "offset_s": round(R.offset, 3),
               "align_score": round(R.align_score, 3), "chunk_gaps": R.h.get("chunk_gaps"), "pickup": pick, "hearing": hear,
               "cost": cost, "error": R.h.get("error"), "aborted": R.h.get("aborted"),
               "agent_gaps_hist": {f"{lo:.1f}-{lo + 0.1:.1f}": sum(1 for g in allg if lo <= g < lo + 0.1) for lo in np.arange(0.2, 1.2, 0.1)},
               "marks": R.h.get("marks"), "echo_db": R.h.get("echo_db")}
    return rows, summary


_REAL = {}


def real_clip_words():
    """The optional real recording's reference words (PHONE_CLIP_TEXT: a text file of your own, see make_sessions.py),
    read in memory; never written anywhere."""
    if "w" not in _REAL:
        f = os.environ.get("PHONE_CLIP_TEXT", "")
        if not f:
            raise SystemExit("the phone session's word errors need PHONE_CLIP_TEXT=<the recording's words, a text file>")
        _REAL["w"] = norm_words(pathlib.Path(f).read_text())
    return _REAL["w"]


def harness_to_rec(R):
    """Linear map harness ms -> recording seconds from the sync pairs (page ct at the round trip's midpoint)."""
    s = R.h.get("sync") or []
    if len(s) < 2:
        return None
    h = np.array([(x["h0"] + x["h1"]) / 2 for x in s])
    r = np.array([R.page_t(x["ct"]) for x in s])
    a, b = np.polyfit(h, r, 1)
    return lambda hm: a * hm + b


def cost_windows(R, rows):
    cpu = R.h.get("cpu") or []
    m = harness_to_rec(R)
    if not cpu or m is None:
        return None
    t = np.array([m(c["t"]) for c in cpu])
    c = np.array([c["cpu_s"] for c in cpu])
    rss = np.array([c["rss_mb"] for c in cpu])

    def window(a, b):
        k = np.flatnonzero((t >= a) & (t <= b))
        if len(k) < 3:
            return None
        return {"cpu_pct_of_one_core": round(100 * (c[k[-1]] - c[k[0]]) / (t[k[-1]] - t[k[0]]), 1),
                "rss_mb_mean": round(float(rss[k].mean())), "rss_mb_max": round(float(rss[k].max())), "secs": round(t[k[-1]] - t[k[0]], 1)}
    out = {"rss_mb_max_run": round(float(rss.max())) if len(rss) else None}
    if R.plan["session"] == "idle" and rows:
        first = R.runs[0] if R.runs else None
        st = rows[0]["start"]
        if first:
            out["idle_in_call"] = window(first[1] + 3.0, st - 1.0)
        on = R.onset_in(rows[0]["end"], rows[0]["end"] + MISS_S)
        if on is not None:
            r = R.run_at(on + 0.01)
            reply = [(a, b) for a, b in R.runs if a >= on]
            out["speaking"] = window(on + 0.5, reply[-1][1] - 0.2) if reply else None
            out["reply_secs"] = round(reply[-1][1] - on, 2) if reply else None
    marks = R.h.get("marks") or {}
    if "launch" in marks and "ready" in marks:
        out["launch_to_ready_s"] = round((marks["ready"] - marks["launch"]) / 1000, 2)
        ev = R.h.get("page_events") or []
        if R.onsets:
            out["launch_to_first_sound_s"] = round((marks["ready"] - marks["launch"]) / 1000 + 0, 2)
            mm = harness_to_rec(R)
            if mm is not None:
                out["launch_to_first_sound_s"] = round(R.onsets[0] - mm(marks["launch"]), 2)
    return out


def write(d, rows, summary):
    d = pathlib.Path(d)
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(d / "trials.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    (d / "summary.json").write_text(json.dumps(summary, indent=1))


# ------------------------------------------------------------------------------------------------------ self-check
def selfcheck():
    """Synthetic pair of tracks with known gaps through the same code: a 'short' plan and a 'barge' plan, the caller's track
    shifted by a known offset, the agent's track made of noise bursts at known times (with in-reply gaps of 0.3 s)."""
    import tempfile
    rng = np.random.default_rng(7)
    ok = True
    report = {}
    for sess in ("short", "barge"):
        plan_dir = VC / "runtime/sessions" / sess
        plan = json.loads((plan_dir / "plan.json").read_text())
        pa = np.load(plan_dir / "caller16k.npy")
        off = 1.234
        n = int((plan["total"] + off + 5) * RATE)
        ch0 = np.zeros(n, np.float32)
        ch0[int(off * RATE):int(off * RATE) + len(pa)] = pa * 0.7 + rng.standard_normal(len(pa)).astype(np.float32) * 1e-4
        ch1 = np.zeros(n, np.float32)

        def burst(t0, secs, gaps_every=2.0):
            i0, i1 = int(t0 * RATE), int((t0 + secs) * RATE)
            x = rng.standard_normal(i1 - i0).astype(np.float32) * 0.05
            tt = np.arange(i1 - i0) / RATE
            x[((tt % gaps_every) > gaps_every - 0.3) & (tt < secs - 0.4)] = 0      # 0.3 s gaps inside the reply (never in its last 0.4 s)
            ch1[i0:i1] += x
        truth = {}
        burst(off + 3.0, 2.5)                                  # the pick-up greeting
        trials = sorted(plan["trials"], key=lambda t: t["start"])
        if sess == "short":
            known = [0.35 + 0.1 * (i % 12) for i in range(len(trials))]
            for tr, g in zip(trials, known):
                if tr["id"] == 3:
                    burst(tr["end"] + off - 0.8, 1.0)          # an early start (inside the turn)
                    continue
                if tr["id"] == 5:
                    continue                                    # a missed end
                burst(tr["end"] + off + g, 3.0)
                truth[tr["id"]] = g
        else:
            stops = {}
            t_reply = trials[0]["end"] + off + 0.8
            burst(t_reply, trials[1]["start"] + off + 0.5 - t_reply)     # sounding through the first barge-in, stops 0.5 s in
            stops[trials[1]["id"]] = 0.5
            for a, b in zip(trials[1:], trials[2:]):
                s0 = a["end"] + off + 0.9
                if b["id"] % 4 == 0:                            # not honoured: sounds past the barge-in's end + 1 s
                    burst(s0, b["end"] + off + 2.0 - s0)
                    stops[b["id"]] = None
                else:
                    g = 0.2 + 0.05 * (b["id"] % 8)
                    burst(s0, b["start"] + off + g - s0)
                    stops[b["id"]] = g
            truth = stops
        tmp = pathlib.Path(tempfile.mkdtemp(dir=VC / "runtime"))
        with wave.open(str(tmp / "rec.wav"), "wb") as w:
            w.setnchannels(2), w.setsampwidth(2), w.setframerate(RATE)
            w.writeframes((np.clip(np.stack([ch0, ch1], 1), -1, 1) * 32767).astype("<i2").tobytes())
        (tmp / "harness.json").write_text(json.dumps({"session": sess, "stack": "selfcheck", "first_frame": 0, "page_events": []}))
        rows, summ = analyse(tmp)
        errs, diffs = [], []
        if abs(summ["offset_s"] - off) > 0.005:
            errs.append(f"offset {summ['offset_s']} != {off}")
        if sess == "short":
            for r in rows:
                if r["trial"] in truth:
                    if r["gap"] is not None:
                        diffs.append(abs(r["gap"] - truth[r["trial"]]))
                    if r["gap"] is None or abs(r["gap"] - truth[r["trial"]]) > 0.015:
                        errs.append(f"trial {r['trial']}: gap {r['gap']} != {truth[r['trial']]:.3f}")
                if r["trial"] == 3 and not r["spoke_early"]:
                    errs.append("trial 3: early start not seen")
                if r["trial"] == 5 and not r["missed"]:
                    errs.append("trial 5: missed end not seen")
        else:
            for r in rows:
                if r["trial"] in truth:
                    want = truth[r["trial"]]
                    if not r.get("agent_sounding_at_start"):
                        errs.append(f"barge {r['trial']}: not seen as sounding")
                    elif want is None and r["stopped"]:
                        errs.append(f"barge {r['trial']}: should be not honoured ({r['stop_after']})")
                    elif want is not None and r["stopped"] and diffs.append(abs(r["stop_after"] - want)):
                        pass
                    if want is not None and r.get("agent_sounding_at_start") and (not r["stopped"] or abs(r["stop_after"] - want) > 0.015):
                        errs.append(f"barge {r['trial']}: stop {r.get('stop_after')} != {want}")
        report[sess] = {"trials_checked": len(truth), "errors": errs, "offset_s": summ["offset_s"],
                        "max_abs_error_ms": round(1000 * max(diffs), 1) if diffs else None, "n_compared": len(diffs)}
        ok = ok and not errs
    report["pass"] = ok
    print(json.dumps(report, indent=1))
    return ok



def listen(d):
    """Listen by numbers: the caller's speech and the agent's sound runs on the recording's clock, in order."""
    R = Run(d)
    ev = []
    for s in R.plan["segments"]:
        ev.append((R.t(s["t0"]), f"caller speech {R.t(s['t0']):8.3f} -> {R.t(s['t1']):8.3f}  ({s['voice']}, trial {s['trial']})"))
    for a, b in R.runs:
        ev.append((a, f"agent sound   {a:8.3f} -> {b:8.3f}  ({b - a:.2f} s)"))
    for e in R.h.get("page_events") or []:
        if e.get("ct") is not None and e["k"] in ("call", "gum", "pc_connected", "remote_track"):
            ev.append((R.page_t(e["ct"]), f"page event    {R.page_t(e['ct']):8.3f}  {e['k']}"))
    print(f"{R.h['stack']} {R.plan['session']}: alignment offset {R.offset:.3f} s (score {R.align_score:.3f})")
    for _, line in sorted(ev):
        print("  " + line)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--listen"]:
        for d in sys.argv[2:]:
            listen(d)
        sys.exit(0)
    if sys.argv[1:] == ["--selfcheck"]:
        sys.exit(0 if selfcheck() else 1)
    ref = None
    for d in sys.argv[1:]:
        rows, summ = analyse(d)
        write(d, rows, summ)
        print(json.dumps({k: summ[k] for k in ("session", "stack", "offset_s", "align_score", "pickup", "hearing")}))
