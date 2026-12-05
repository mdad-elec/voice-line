"""Write the shareable results of a tagged set of runs: per-run numbers (results/<tag>-runs.csv) and every spoken answer
with the checker's verdict and the hand label (results/<tag>-answers.csv), from results/raw/*-<tag>/score.json and
results/<tag>-labels.json. Only numbers, verdicts and what the agents said are written: no paths, no ids, no session
records, no audio (results/raw stays out of git).
    python3 benchmarks/goal/harness/export_results.py [tag]       (GOAL_RAW: another raw folder to read)"""
import csv
import json
import os
import pathlib
import re
import sys

G = pathlib.Path(__file__).resolve().parents[1]
TAG = sys.argv[1] if len(sys.argv) > 1 else "pilot"
RAW = pathlib.Path(os.environ.get("GOAL_RAW", G / "results/raw"))
OUT = G / "results"
PATHLIKE = re.compile(r"(/[\w.-]+){2,}")


def clean(text):
    return PATHLIKE.sub("<path>", (text or "").replace("\n", " "))


def main():
    labels = {}
    lf = RAW.parent / f"{TAG}-labels.json"
    if lf.exists():
        labels = {k.split("/", 1)[0][12:] + "/" + k.split("/", 1)[1]: v for k, v in json.loads(lf.read_text()).items()}
    runs, answers = [], []
    for d in sorted(RAW.glob(f"*-{TAG}")):
        f = d / "score.json"
        if not f.exists():
            continue
        s = json.loads(f.read_text())
        if s.get("invalid") or s.get("aborted"):
            continue
        a, c, st = s.get("ask") or {}, s["cost"], s.get("steer") or {}
        ver = (d / "stack-version.txt").read_text().split()[1] if (d / "stack-version.txt").exists() else ""
        runs.append({
            "stack": s["stack"], "case": s["case"], "family": s["family"], "model": s.get("model"), "line_version": ver,
            "goal_met": c["goal_met"], "work_done": c["work_ok"],
            "answers": ";".join(f"{x['id']}={x['verdict']}" for x in s["spoken"]),
            "answer_gaps_s": ";".join(f"{x.get('gap')}" for x in s["spoken"]),
            "gap_to_answer_s": ";".join(f"{x.get('gap_to_answer')}" for x in s["spoken"]),
            "ask_to_session_s": round(a["reached_at"], 1) if a.get("reached_at") is not None else "",
            "ask_to_work_started_s": round(a["work_started"], 1) if a.get("work_started") is not None else "",
            "ask_to_work_done_s": round(a["work_done"], 1) if a.get("work_done") is not None else "",
            "ask_key_terms_kept": f"{a.get('key_terms_kept')}/{a.get('key_terms')}" if a.get("key_terms") else "",
            "steer_to_session_s": st.get("steer_reached_s", ""), "old_work_ran_on_s": st.get("first_turn_ran_on_s", ""),
            "caller_utterances": c["caller_utterances"], "repeats": c["repeats"], "wrong_actions": c["wrong_actions"],
            "extra_session_turns": c.get("extra_session_turns"), "longest_wait_s": c["longest_wait_after_caller_s"],
            "call_time_to_goal_s": c.get("call_time_to_goal_s"), "first_sound_s": ";".join(str(p) for p in s["pickup_s"]),
        })
        for x in s["spoken"]:
            key = d.name[12:] + "/" + x["id"]
            answers.append({"stack": s["stack"], "case": s["case"], "answer": x["id"], "checker": x["verdict"],
                            "hand_label": labels.get(key, ""), "gap_s": x.get("gap"), "heard": clean(x.get("text"))})
    for name, rows in ((f"{TAG}-runs.csv", runs), (f"{TAG}-answers.csv", answers)):
        with open(OUT / name, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        print(name, len(rows))


if __name__ == "__main__":
    main()
