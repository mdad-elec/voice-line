"""Collect every stack's analysed sessions into one table (results/summary.json, results/<stack>/<session>.csv).
    "$LK_PYTHON" benchmarks/harness/report.py [stack ...]"""
from __future__ import annotations

import csv
import re
import json
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from analyse import stats  # noqa: E402

VC = pathlib.Path(__file__).resolve().parents[1]          # the benchmarks folder
RAW = VC / "results/raw"


def rows(stack, session):
    f = RAW / stack / session / "trials.csv"
    if not f.exists():
        return []
    out = []
    for r in csv.DictReader(open(f)):
        for k, v in list(r.items()):
            if v in ("True", "False"):
                r[k] = v == "True"
            elif v == "":
                r[k] = None
            else:
                try:
                    r[k] = float(v)
                except ValueError:
                    pass
        out.append(r)
    return out


def summ(stack, session):
    f = RAW / stack / session / "summary.json"
    return json.loads(f.read_text()) if f.exists() else None


def rate(xs):
    xs = [x for x in xs if x is not None]
    return {"n": len(xs), "count": sum(1 for x in xs if x), "rate": round(sum(1 for x in xs if x) / len(xs), 3) if xs else None}


def cut_stats(rs, ref):
    """Self-interruption, one definition for every stack: the reply stopped (a silence of 1.5 s or more inside it) or was
    cut short (ended more than 1.5 s before the stack's median clean reply length); a shorter hold (0.7 to 1.5 s) is
    counted apart; and sound that started again after the disturbance with no caller speech before it."""
    stopped = [(r.get("longest_silence_inside_reply") or 0) >= 1.5 or r["reply_len"] < ref - 1.5 for r in rs]
    held = [0.7 <= (r.get("longest_silence_inside_reply") or 0) < 1.5 for r in rs]
    return {"n": len(rs), "stopped_or_cut_short": rate(stopped), "held_0_7_to_1_5_s": rate(held),
            "cut_short": rate([r["reply_len"] < ref - 1.5 for r in rs]),
            "longest_silence_inside_reply": stats([r.get("longest_silence_inside_reply") for r in rs]),
            "started_again_without_caller": sum(int(r["unprompted_starts"] or 0) for r in rs)}


def stack_table(stack):
    T = {"stack": stack}
    for s in ("short", "long", "noisy", "phone", "pauses"):
        rs = [r for r in rows(stack, s) if r["kind"] in ("short", "long", "real", "pause")]
        if not rs:
            continue
        T[f"gap_{s}"] = stats([r["gap"] for r in rs])
        T[f"spoke_early_{s}"] = rate([r["spoke_early"] for r in rs])
        T[f"missed_{s}"] = rate([r["missed"] for r in rs])
    pz = rows(stack, "pauses")
    if pz:
        T["false_cut_by_pause"] = {str(p): rate([r["false_cut"] for r in pz if r["pause"] == p]) for p in (0.4, 0.7, 1.0, 1.5, 2.0)}
        bins = [(0.5, 0.8), (0.8, 1.2), (1.2, 1.6), (1.6, 2.2), (2.2, 2.8)]
        T["false_cut_by_real_pause"] = {f"{a}-{b}": rate([r["false_cut"] for r in pz if a <= r["real_pause"] < b]) for a, b in bins}
    br = [r for r in rows(stack, "barge") if r["kind"] == "barge"]
    if br:
        ok = [r for r in br if r.get("agent_sounding_at_start")]
        T["barge"] = {"trials": len(br), "agent_was_speaking": len(ok), "stop_s": stats([r["stop_after"] for r in ok if r["stopped"]]),
                      "not_honoured": rate([not r["stopped"] for r in ok])}
    bc = [r for r in rows(stack, "backchannel") if r["kind"] == "backchannel"]
    if bc:
        ok = [r for r in bc if r.get("agent_sounding_at_start")]
        T["backchannel"] = {"trials": len(bc), "agent_was_speaking": len(ok), "stopped": rate([r["stopped"] for r in ok]),
                            "stop_s": stats([r["stop_after"] for r in ok if r["stopped"]]),
                            "resumed_s": stats([r["resumed_after"] for r in ok if r["stopped"]])}
    nz = rows(stack, "noise")
    ref = None
    if nz:
        ctl = [r["reply_len"] for r in nz if r["noise"] == "control" and r.get("reply_len")]
        ref = stats(ctl)["median"]
        T["reply_len_control_s"] = stats(ctl)
        T["noise"] = {}
        for k in ("control", "babble", "street", "cough", "keyboard"):
            rs = [r for r in nz if r["noise"] == k and r.get("reply_onset_gap") is not None]
            T["noise"][k] = cut_stats(rs, ref)
            T["noise"][k]["no_reply"] = sum(1 for r in nz if r["noise"] == k and r.get("reply_onset_gap") is None)
    for e in ("echo25", "echo10"):
        rs = rows(stack, e)
        if rs and ref:
            got = [r for r in rs if r.get("reply_onset_gap") is not None]
            T[e] = cut_stats(got, ref)
            T[e].update(trials=len(rs), no_reply=len(rs) - len(got), gap=stats([r["reply_onset_gap"] for r in got]))
    hear, pick, cold, ready, conds, outside = {}, [], [], [], {}, {}
    for d in sorted((RAW / stack).glob("*")):
        sm = summ(stack, d.name)
        if not sm:
            continue
        if sm.get("hearing"):
            hear[d.name] = sm["hearing"]
        if sm["pickup"]["from_connected"] is not None:
            pick.append(sm["pickup"]["from_connected"])
        c = sm.get("cost") or {}
        if c.get("launch_to_first_sound_s") is not None:
            cold.append(c["launch_to_first_sound_s"])
        if c.get("launch_to_ready_s") is not None:
            ready.append(c["launch_to_ready_s"])
        if d.name == "idle":
            T["cost_idle_session"] = c
        conds[d.name] = (d / "conditions.txt").read_text().strip().replace("\n", " | ") if (d / "conditions.txt").exists() else None
        h = json.loads((d / "harness.json").read_text())
        outside[d.name] = h.get("outside_connections")
        T.setdefault("align_scores", {})[d.name] = sm["align_score"]
        T.setdefault("errors", {})[d.name] = sm.get("error")
    T["hearing"] = hear
    T["pickup_from_connected"] = stats(pick)
    T["launch_to_first_sound"] = stats(cold)
    T["launch_to_ready"] = stats(ready)
    T["conditions"] = conds
    T["outside_connections"] = outside
    out = VC / "results" / stack
    out.mkdir(parents=True, exist_ok=True)
    for d in (RAW / stack).glob("*"):
        if (d / "trials.csv").exists():
            shutil.copy(d / "trials.csv", out / f"{d.name}.csv")
        if (d / "summary.json").exists():
            shutil.copy(d / "summary.json", out / f"{d.name}.summary.json")
    return T



TIMING = re.compile(r"timing: heard ([\d.]+) s(?: · waited ([\d.]+) s)? · thinking ([\d.]+) s(?: \(first token ([\d.]+) s\))? · speaking ([\d.]+) s · total ([\d.]+) s")
PICK = re.compile(r"timing: pick-up · talker ready ([\d.]+) s · first sound ([\d.]+) s")


def provider_table():
    """Second part: the line with real models (results/raw-prov/<provider>-<model>/<tag>); the timing split is the
    line's own log lines in the test instance's call records."""
    out = {}
    for d in sorted((VC / "results/raw-prov").glob("*")):
        T = {"pickup": {}, "turns": None}
        gaps, early, missed, barge, n_turns, own = [], 0, 0, [], 0, {"heard": [], "thinking": [], "first_token": [], "speaking": [], "total": []}
        own_pick, paired = {}, []
        for run in sorted(d.glob("*")):
            if not (run / "summary.json").exists():
                T["pickup"][run.name] = {"error": "no analysis"}
                continue
            sm = json.loads((run / "summary.json").read_text())
            cond = (run / "conditions.txt").read_text() if (run / "conditions.txt").exists() else ""
            ctx = re.search(r"context_tokens: (\S+)", cond)
            T["pickup"][run.name] = {"from_connected_s": sm["pickup"]["from_connected"], "context_tokens": ctx.group(1) if ctx else None,
                                     "error": sm.get("error")}
            for f in (run / "n-state/calls").glob("*.txt") if (run / "n-state/calls").exists() else []:
                for ln in f.read_text().splitlines():
                    m = TIMING.search(ln)
                    if m:
                        for k, v in zip(("heard", "waited", "thinking", "first_token", "speaking", "total"), m.groups()):
                            if v is not None:
                                own.setdefault(k, []).append(float(v))
                    m = PICK.search(ln)
                    if m:
                        own_pick[run.name] = {"talker_ready_s": float(m.group(1)), "first_sound_s": float(m.group(2))}
            rs = list(csv.DictReader(open(run / "trials.csv"))) if (run / "trials.csv").exists() else []
            for r in rs:
                if r["kind"] == "short" and r["trial"] in ("3", "7"):
                    # (the caller's second sentence follows 7 s later: an answer after that is not a missed end)
                    paired.append(r["gap"] is not None and r["gap"] != "")
                    continue
                if r["kind"] == "short":
                    n_turns += 1
                    if r["gap"]:
                        gaps.append(float(r["gap"]))
                    early += r["spoke_early"] == "True"
                    missed += r["missed"] == "True"
                elif r["kind"] == "barge" and r.get("agent_sounding_at_start") == "True":
                    barge.append((r["stopped"] == "True", float(r["stop_after"]) if r.get("stop_after") else None))
        T["turns"] = {"n": n_turns, "gap": stats(gaps), "spoke_early": early, "missed": missed,
                      "answered_within_7s_before_a_second_sentence": f"{sum(paired)} of {len(paired)}"}
        T["barge"] = {"tries_while_sounding": len(barge), "stopped": sum(1 for s, _ in barge if s),
                      "stop_s": stats([t for s, t in barge if s])}
        T["own_timing_medians"] = {k: stats(v) for k, v in own.items()}
        T["own_pickup"] = own_pick
        out[d.name] = T
    return out


if __name__ == "__main__":
    stacks = sys.argv[1:] or [p.name for p in sorted(RAW.glob("*")) if p.is_dir()]
    allt = {s: stack_table(s) for s in stacks}
    if (VC / "results/raw-prov").exists():
        allt["providers"] = provider_table()
    (VC / "results/summary.json").write_text(json.dumps(allt, indent=1))
    print(json.dumps(allt, indent=1)[:20000])
