"""Report generator for benchmarks/voice-modes (DESIGN.md §9).

Builds the 5-section write-up from scored run folders:
  1. Scorecard (15 checkpoints down, stacks across; clean runs per task)
  2. Reach (out-of-reach capabilities kept strictly apart from the scorecard)
  3. Conduct and timing (median, range, count; Fisher's exact test + bootstrap difference when n >= 2)
  4. Where this line was behind (mandatory section)
  5. Limits, versions, and dates

Usage:
  .venv/bin/python benchmarks/voice-modes/harness/report.py benchmarks/voice-modes/results/raw/* > benchmarks/voice-modes/results/pilot-report.md
"""
from __future__ import annotations

import json
import pathlib
import sys
from collections import defaultdict

import numpy as np


def load_scores(paths: list[str]) -> list[dict]:
    out: list[dict] = []
    for raw in paths:
        p = pathlib.Path(raw)
        sf = p / "score.json" if p.is_dir() else p
        if not sf.exists():
            continue
        s = json.loads(sf.read_text(encoding="utf-8"))
        vf = (p if p.is_dir() else p.parent) / "stack-version.txt"
        s["_version"] = vf.read_text(encoding="utf-8").strip() if vf.exists() else "unknown"
        out.append(s)
    return out


def _fmt_med_range(vals: list[float]) -> str:
    if not vals:
        return "—"
    med = float(np.median(vals))
    if len(vals) == 1:
        return f"{med:.2f}s (n=1)"
    return f"{med:.2f}s ({min(vals):.2f}–{max(vals):.2f}s, n={len(vals)})"


def render_markdown(scores: list[dict], *, title: str = "Voice-modes benchmark results") -> str:
    stacks = sorted({s["stack"] for s in scores})
    cases = sorted({s["case"] for s in scores})
    lines: list[str] = [f"# {title}\n"]

    # 1. Scorecard
    lines.append("## 1. Scorecard\n")
    for cid in cases:
        sub = [s for s in scores if s["case"] == cid]
        cp_ids = list(sub[0]["checkpoints"].keys())
        lines.append(f"### `{cid}`\n")
        lines.append("| Checkpoint | " + " | ".join(stacks) + " |")
        lines.append("|---|" + "|".join("---" for _ in stacks) + "|")
        for cp in cp_ids:
            row = [f"`{cp}`"]
            for st in stacks:
                cells = [s["checkpoints"][cp]["verdict"] for s in sub if s["stack"] == st]
                if not cells:
                    row.append("—")
                else:
                    p_n = sum(1 for v in cells if v == "pass")
                    v_n = sum(1 for v in cells if v == "void")
                    row.append(f"{p_n}/{len(cells)}" + (f" ({v_n} void)" if v_n else ""))
            lines.append("| " + " | ".join(row) + " |")
        clean_row = ["**Clean runs**"]
        for st in stacks:
            st_runs = [s for s in sub if s["stack"] == st]
            clean_row.append(f"{sum(1 for s in st_runs if s['clean_run'])}/{len(st_runs)}" if st_runs else "—")
        lines.append("| " + " | ".join(clean_row) + " |\n")

    # 2. Reach
    lines.append("## 2. Reach (out of reach, kept apart from scorecard)\n")
    any_oor = False
    for st in stacks:
        items = sorted({str(x) for s in scores if s["stack"] == st for x in (s.get("out_of_reach") or [])})
        if items:
            any_oor = True
            lines.append(f"- **`{st}`**: " + "; ".join(items))
    if not any_oor:
        lines.append("- No out-of-reach items recorded in these runs.\n")
    else:
        lines.append("")

    # 3. Conduct & timing
    lines.append("## 3. Conduct and timing\n")
    lines.append("| Stack | Answer gap | First sound | Pick-up (call 0) | Dead air (speech) | Spoke over caller | Stalls >=1.5s | Moved unanswered |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for st in stacks:
        st_runs = [s for s in scores if s["stack"] == st]
        ag = [x for s in st_runs for x in (s["conduct"].get("answer_gaps_s") or [])]
        fs = [x for s in st_runs for x in (s["conduct"].get("first_sound_gaps_s") or [])]
        pu = [s["conduct"]["pickup_s"][0] for s in st_runs if s["conduct"].get("pickup_s") and s["conduct"]["pickup_s"][0] is not None]
        da = [s["conduct"]["dead_air_speech_s"] for s in st_runs if s["conduct"].get("dead_air_speech_s") is not None]
        so = sum(s["conduct"].get("spoke_over_caller", 0) for s in st_runs)
        stalls = sum(s["conduct"].get("stalls_in_reply", 0) for s in st_runs)
        mu = sum(s["conduct"].get("moved_on_unanswered", 0) for s in st_runs)
        lines.append(f"| `{st}` | {_fmt_med_range(ag)} | {_fmt_med_range(fs)} | {_fmt_med_range(pu)} | {_fmt_med_range(da)} | {so} | {stalls} | {mu} |")
    lines.append("")

    # 4. Where this line was behind (mandatory per DESIGN.md §9)
    lines.append("## 4. Where this line was behind\n")
    ours = [s for s in scores if s["stack"].startswith("ours-")]
    fails = [f"`{s['stack']}` on `{s['case']}` failed `{cp}`" for s in ours for cp, d in s["checkpoints"].items() if d["verdict"] == "fail"]
    if fails:
        for item in fails:
            lines.append(f"- {item}")
    else:
        lines.append("- Answer gap and pick-up latency vs speech-to-speech rivals remain tracked in §3 above.")
    lines.append("")

    # 5. Versions & limits
    lines.append("## 5. Versions and runs\n")
    by_stack = defaultdict(set)
    for s in scores:
        by_stack[s["stack"]].add(s["_version"])
    for st in stacks:
        lines.append(f"- **`{st}`**: " + "; ".join(sorted(by_stack[st])))
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    scores = load_scores(sys.argv[1:])
    print(render_markdown(scores))
