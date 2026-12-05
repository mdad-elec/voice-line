"""Checker vs hand labels. `export`: every spoken-answer window of the tagged runs into results/<tag>-answers.jsonl
(case, what was asked, the expected facts, the transcript, the checker's verdict). Labels are written by hand into
results/<tag>-labels.json as {"<run>/<answer id>": "correct"|"wrong"|"missing"}. `agree`: agreement of the checker with
the labels (correct-after-contradiction counts as correct).
    python3 goal/harness/label_sample.py export|agree [tag]"""
import json, pathlib, sys
G = pathlib.Path(__file__).resolve().parents[1]
mode, tag = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "pilot")
if mode == "export":
    with open(G / f"results/{tag}-answers.jsonl", "w") as f:
        for d in sorted((G / "results/raw").glob(f"*-{tag}")):
            if not (d / "score.json").exists():
                continue
            s = json.loads((d / "score.json").read_text())
            for a in s["spoken"]:
                f.write(json.dumps({"key": f"{d.name}/{a['id']}", "stack": s["stack"], "case": s["case"], "text": a.get("text"),
                                    "checker": a["verdict"]}) + "\n")
else:
    labels = json.loads((G / f"results/{tag}-labels.json").read_text())
    rows = [json.loads(l) for l in open(G / f"results/{tag}-answers.jsonl")]
    n = agree = 0
    dis = []
    for r in rows:
        if r["key"] in labels:
            c = "correct" if r["checker"].startswith("correct") else ("missing" if r["checker"] == "missing" else "wrong")
            n += 1
            if c == labels[r["key"]]:
                agree += 1
            else:
                dis.append((r["key"], r["checker"], labels[r["key"]], (r["text"] or "")[:160]))
    print(json.dumps({"labelled": n, "agree": agree, "disagreements": dis}, indent=1))
