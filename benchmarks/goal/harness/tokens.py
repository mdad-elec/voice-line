"""Model use per run: the voice side (our line's copy turns from its log; the rivals' brain calls) and the working
session (its own token_count records). python3 goal/harness/tokens.py [tag]"""
import json, pathlib, re, sys, collections
G = pathlib.Path(__file__).resolve().parents[1]
tag = sys.argv[1] if len(sys.argv) > 1 else "pilot"
agg = collections.defaultdict(lambda: {"runs": 0, "voice_in": 0, "voice_calls": 0, "ws_in": 0, "secs": 0.0})
for d in sorted((G / "results/raw").glob(f"*-{tag}")):
    if not (d / "run.json").exists():
        continue
    m = json.loads((d / "run.json").read_text())
    a = agg[m["stack"]]
    a["runs"] += 1
    a["secs"] += m["ended"] - m["started"]
    if (d / "brain.jsonl").exists():
        for l in (d / "brain.jsonl").read_text().splitlines():
            j = json.loads(l); a["voice_calls"] += 1; a["voice_in"] += (j.get("usage") or {}).get("input_tokens") or 0
    for f in (d / "vl-line/calls").glob("*.txt") if (d / "vl-line/calls").exists() else []:
        # (our own test instance's call record, synthetic test words only; only its timing lines' token counts are read)
        for t in re.findall(r"timing: .*?tokens (\d+) in", f.read_text()):
            a["voice_calls"] += 1; a["voice_in"] += int(t)
    last = 0
    if (d / "rollout.jsonl").exists():
        for l in (d / "rollout.jsonl").read_text().splitlines():
            r = json.loads(l); p = r.get("payload") or {}
            if p.get("type") == "token_count" and p.get("info"):
                last = p["info"]["total_token_usage"]["input_tokens"]
    a["ws_in"] += last
for s, a in agg.items():
    print(s, a["runs"], "runs;", f"voice side {a['voice_calls']} model turns, {a['voice_in']/1e6:.2f} M input tokens;",
          f"working session {a['ws_in']/1e6:.2f} M input tokens;", f"wall {a['secs']/60:.0f} min")
