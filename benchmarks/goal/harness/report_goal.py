"""Collect every scored goal run (goal/results/raw/*/score.json, pilot tag only) into per-family tables with counts.
    python3 goal/harness/report_goal.py [tag]      -> goal/results/pilot-summary.md and .json"""
import json
import pathlib
import statistics as st
import sys

G = pathlib.Path(__file__).resolve().parents[1]
TAG = sys.argv[1] if len(sys.argv) > 1 else "pilot"
STACKS = ["ours", "lk", "pc"]
NAME = {"ours": "Our line", "lk": "LiveKit rival", "pc": "Pipecat rival"}


def med(xs):
    xs = [x for x in xs if x is not None]
    return f"{st.median(xs):.1f}" if xs else "-"


def rng(xs):
    xs = [x for x in xs if x is not None]
    return f"{st.median(xs):.1f} ({min(xs):.1f}-{max(xs):.1f})" if len(xs) > 1 else (f"{xs[0]:.1f}" if xs else "-")


def kn(flags):
    flags = [f for f in flags if f is not None]
    return f"{sum(1 for f in flags if f)}/{len(flags)}" if flags else "-"


def load():
    runs = []
    for d in sorted((G / "results/raw").glob(f"*-{TAG}")):
        f = d / "score.json"
        if f.exists():
            s = json.loads(f.read_text())
            if not s.get("invalid") and not s.get("aborted"):
                runs.append(s)
    return runs


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def by(runs, stack, fam=None, case=None):
    return [r for r in runs if r["stack"] == stack and (fam is None or r["family"] == fam) and (case is None or r["case"].startswith(case))]


def spoken(r, sid):
    return next((x for x in r["spoken"] if x["id"] == sid), {})


def main():
    runs = load()
    md = [f"# Goal benchmark, {TAG}: {len(runs)} scored runs\n"]
    # 1. hands
    rows = []
    for s in STACKS:
        R = by(runs, s, 1)
        a = [r.get("ask") or {} for r in R]
        rows.append([NAME[s], len(R), kn([r["cost"]["work_ok"] for r in R]),
                     kn([x.get("key_terms_kept") == x.get("key_terms") if x.get("key_terms") is not None else False for x in a]),
                     kn([spoken(r, "result").get("verdict") == "correct" for r in R]),
                     rng([x.get("reached_at") for x in a]), rng([x.get("work_started") for x in a]), rng([x.get("work_done") for x in a]),
                     rng([(x.get("work_done") or 0) + (spoken(r, "result").get("gap") or 0) if x.get("work_done") and spoken(r, "result").get("gap") is not None else None for x, r in zip(a, R)])])
    md += ["## 1. Ask to done (hands)", table(["Stack", "runs", "work done (repo)", "ask reached intact", "spoken result correct",
                                               "last word -> session got it (s)", "-> work started (s)", "-> work done (s)", "-> result heard (s)"], rows)]
    # 2. eyes
    rows = []
    for s in STACKS:
        R = by(runs, s, 2)
        v = [x for r in R for x in r["spoken"]]
        rows.append([NAME[s], len(R), sum(x["verdict"] == "correct" for x in v), sum(x["verdict"] == "wrong" for x in v),
                     sum(x["verdict"] not in ("correct", "wrong") for x in v), rng([x.get("gap") for x in v]),
                     "; ".join(f"said {x.get('stage_said')} vs real {x.get('stage_actual')}" for x in v if "stage_actual" in x) or "-"])
    md += ["## 2. Eyes", table(["Stack", "runs", "correct", "wrong", "no answer", "answer gap (s)", "progress: stage said vs real"], rows)]
    # 3. updates
    rows = []
    for s in STACKS:
        R = by(runs, s, 3)
        v = [x for r in R for x in r["spoken"]]
        rows.append([NAME[s], len(R), f"{sum(x['verdict'] == 'correct' for x in v)}/{len(v)}", sum(x["verdict"] == "missing" for x in v),
                     sum(x["verdict"] == "wrong" for x in v), rng([x.get("gap") for x in v]), sum(bool(x.get("over_caller")) for x in v)])
    md += ["## 3. Unprompted updates", table(["Stack", "runs", "update heard and right", "dropped (nothing said)", "wrong",
                                               "work finished -> caller hears (s)", "spoke over the caller"], rows)]
    # 4. steering
    rows = []
    for s in STACKS:
        R = by(runs, s, 4)
        st_ = [r.get("steer") or {} for r in R]
        rows.append([NAME[s], len(R), rng([x.get("steer_reached_s") for x in st_]), rng([x.get("new_work_started_s") for x in st_]),
                     kn([x.get("first_turn_running_at_steer") for x in st_]), rng([x.get("first_turn_ran_on_s") for x in st_]),
                     kn([x.get("longcheck_abandoned") for x in st_ if "longcheck_abandoned" in x]),
                     kn([x.get("both_happened") for x in st_ if "both_happened" in x]), kn([r["cost"]["work_ok"] for r in R])])
    md += ["## 4. Steering mid-turn", table(["Stack", "runs", "last word -> session got the change (s)", "-> new work started (s)",
                                              "old work still running at steer", "old work ran on after steer (s)", "old work abandoned",
                                              "both happened", "final repo as asked"], rows)]
    # 5. long session
    rows = []
    for s in STACKS:
        for size in ("small", "100k", "300k"):
            R = by(runs, s, 5, f"l-{size}")
            v = [x for r in R for x in r["spoken"]]
            if R:
                rows.append([NAME[s], size, len(R), f"{sum(x['verdict'] == 'correct' for x in v)}/{len(v)}", rng([x.get("gap") for x in v]),
                             rng([r["pickup_s"][0] for r in R])])
    md += ["## 5. Long-session context", table(["Stack", "history", "runs", "answers correct", "answer gap (s)", "first sound after connect (s)"], rows)]
    # 6. continuity
    rows = []
    for s in STACKS:
        R = by(runs, s, 6)
        unasked = [spoken(r, "told_unasked").get("verdict") == "correct" for r in R if spoken(r, "told_unasked")]
        told = [spoken(r, "told").get("verdict") == "correct" for r in R if spoken(r, "told")]
        rows.append([NAME[s], len(R), kn(unasked), kn(told), kn([r["cost"]["work_ok"] for r in R if r["cost"]["work_ok"] is not None]),
                     rng([r["pickup_s"][1] if len(r["pickup_s"]) > 1 else None for r in R])])
    md += ["## 6. Call continuity", table(["Stack", "runs", "told what finished without asking", "told right (asked or not)",
                                            "work survived the hang-up", "pick-up on call back (s)"], rows)]
    # 7. cost
    rows = []
    for s in STACKS:
        R = by(runs, s)
        c = [r["cost"] for r in R]
        rows.append([NAME[s], len(R), sum(x["caller_utterances"] for x in c), sum(x["repeats"] for x in c), sum(x["wrong_actions"] for x in c),
                     rng([x["longest_wait_after_caller_s"] for x in c]), rng([x.get("call_time_to_goal_s") for x in c]), kn([x["goal_met"] for x in c])])
    md += ["## 7. Conversation cost (all runs)", table(["Stack", "runs", "caller utterances", "repeats forced", "wrong actions",
                                                        "longest wait after the caller spoke (s)", "call time to goal (s)", "goal met hands-free"], rows)]
    # 8. imperfect
    rows = []
    for s in STACKS:
        for r in by(runs, s, 8):
            c = r["cost"]
            rows.append([NAME[s], r["case"][2:], "yes" if c["goal_met"] else "no", c["work_ok"], spoken(r, "result").get("verdict"),
                         f"{c.get('ask_heard_word_errors')}/{c.get('ask_ref_words')}", c["repeats"], c["wrong_actions"]])
    md += ["## 8. Imperfect callers (rename goal)", table(["Stack", "caller", "goal met", "work done", "result heard", "ask word errors",
                                                           "repeats", "wrong actions"], rows)]
    (G / f"results/{TAG}-summary.md").write_text("\n\n".join(md) + "\n")
    (G / f"results/{TAG}-summary.json").write_text(json.dumps(runs, indent=1))
    print("\n\n".join(md))


if __name__ == "__main__":
    main()
