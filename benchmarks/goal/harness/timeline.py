"""Print one scored run as a timeline (seconds from the first call's connection): caller words, agent stretches with
their transcription, the working session's messages/steps/turn ends.   python3 goal/harness/timeline.py <run>"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "common"))
import session_door as d
run = pathlib.Path(sys.argv[1]); s = json.loads((run / "score.json").read_text())
t0 = s["calls"][0]["connected"]
rows = []
for c in s["calls"]:
    rows.append((c["connected"] - t0, f"--- call {c['n']} connected"))
    for st in c["steps"]:
        if st.get("clip"):
            rows.append((st["t0_epoch"] - t0, f"CALLER {st['id']} ({st['t1_epoch'] - st['t0_epoch']:.1f} s) [{st.get('why')}]"))
        elif not st.get("skipped"):
            rows.append((st["fired_epoch"] - t0, f"caller {st['id']} [{st.get('why')}]"))
        else:
            rows.append((None, f"caller {st['id']} skipped: {st['skipped']}"))
    for a in c["agent"]:
        rows.append((a["t0"] - t0, f"AGENT ({a['t1'] - a['t0']:.1f} s): {a['text']}"))
    if c.get("hangup"):
        rows.append((c["hangup"] - t0, f"--- call {c['n']} hung up"))
for e in d.events(None, run / "rollout.jsonl"):
    if e["t"] < t0 - 5:
        continue
    if e["kind"] == "user":
        rows.append((e["t"] - t0, "  session got: " + e["text"][:110].replace("\n", " ")))
    elif e["kind"] == "step" and e.get("cmds"):
        rows.append((e["t"] - t0, "  session runs: " + "; ".join(e["cmds"])[:110]))
    elif e["kind"] == "turn_end":
        rows.append((e["t"] - t0, "  session turn ended: " + (e.get("last") or "")[:110].replace("\n", " ")))
for t, r in sorted(rows, key=lambda x: (x[0] is None, x[0] or 0)):
    print(f"{t:7.1f}  {r}" if t is not None else f"         {r}")
