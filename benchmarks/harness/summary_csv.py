"""One tidy CSV per metric (for the README's charts) from results/summary.json.
Columns: stack, condition, n, median, p90, worst, unit. For a rate, `median` holds the share (0..1), p90/worst are empty.
    "$LK_PYTHON" benchmarks/harness/summary_csv.py
"N (ours)" is this voice line (stack key n); the label is kept as in the published tables."""
import csv
import json
import pathlib

VC = pathlib.Path(__file__).resolve().parents[1]          # the benchmarks folder
D = json.loads((VC / "results/summary.json").read_text())
OUT = VC / "results/summary"
OUT.mkdir(parents=True, exist_ok=True)
NAMES = {"n": "N (ours)", "lk": "LiveKit Agents", "pc": "Pipecat"}
STACKS = ["n", "lk", "pc"]
files = {}


def row(metric, stack, cond, n, median, p90="", worst="", unit="s"):
    files.setdefault(metric, []).append({"stack": stack, "condition": cond, "n": n, "median": median,
                                         "p90": "" if p90 is None else p90, "worst": "" if worst is None else worst, "unit": unit})


def dist(metric, stack, cond, st, unit="s"):
    if st and st.get("n"):
        row(metric, stack, cond, st["n"], st["median"], st["p90"], st["worst"], unit)


def rate(metric, stack, cond, r):
    if r and r.get("n"):
        row(metric, stack, cond, r["n"], r["rate"], unit="share")


for s in STACKS:
    d, name = D[s], NAMES[s]
    for k, cond in (("short", "short turns"), ("long", "long turns 22-38 s"), ("noisy", "noise under speech"),
                    ("phone", "real phone clip"), ("pauses", "after a mid-sentence pause")):
        dist("answer_gap", name, cond, d.get(f"gap_{k}"))
        rate("spoke_during_turn", name, cond, d.get(f"spoke_early_{k}"))
        rate("missed_end", name, cond, d.get(f"missed_{k}"))
    for b, r in (d.get("false_cut_by_real_pause") or {}).items():
        rate("false_cut_by_pause", name, f"pause {b} s", r)
    if d.get("barge"):
        dist("barge_in_time_to_silence", name, "caller talks over the agent", d["barge"]["stop_s"])
        rate("barge_in_not_honoured", name, "caller talks over the agent", d["barge"]["not_honoured"])
    if d.get("backchannel"):
        rate("backchannel_stopped", name, "mm-hm / okay / yeah / right", d["backchannel"]["stopped"])
    for k, v in (d.get("noise") or {}).items():
        rate("self_interruption", name, f"noise: {k}", v["stopped_or_cut_short"])
        dist("silence_inside_reply", name, f"noise: {k}", v["longest_silence_inside_reply"])
    for e, cond in (("echo25", "own voice back at -25 dB"), ("echo10", "own voice back at -10 dB")):
        if d.get(e):
            rate("self_interruption", name, cond, d[e]["stopped_or_cut_short"])
            dist("silence_inside_reply", name, cond, d[e]["longest_silence_inside_reply"])
    for k, h in (d.get("hearing") or {}).items():
        row("word_error_rate", name, {"short": "short", "long": "long", "pauses": "broken sentences", "noisy": "noisy",
                                      "phone": "real phone clip"}[k], h["ref_words"], h["wer"], unit="share")
    dist("pickup_connected_to_first_sound", name, "stub brain", d.get("pickup_from_connected"))
    dist("cold_start_launch_to_first_sound", name, "stub brain", d.get("launch_to_first_sound"))
    c = d.get("cost_idle_session") or {}
    for k, cond in (("idle_in_call", "silent in a call"), ("speaking", "speaking")):
        if c.get(k):
            row("cpu_cores", name, cond, 1, round(c[k]["cpu_pct_of_one_core"] / 100, 3), unit="cores")
            row("memory_pss", name, cond, 1, round(c[k]["rss_mb_mean"] / 1024, 2), "", round(c[k]["rss_mb_max"] / 1024, 2), unit="GB")

for key, p in (D.get("providers") or {}).items():
    name = "N (ours) + " + key.split("-", 1)[1]
    dist("provider_answer_gap", name, "12-turn calls, small session", p["turns"]["gap"])
    for tag, v in p["pickup"].items():
        if v.get("from_connected_s") is not None:
            row("provider_pickup", name, f"{tag} (context {v.get('context_tokens')})", 1, v["from_connected_s"])
    for k, st in p["own_timing_medians"].items():
        dist("provider_time_split_self_reported", name, k, st)
    if p["barge"]["tries_while_sounding"]:
        dist("provider_barge_in_time_to_silence", name, "caller talks over the agent", p["barge"]["stop_s"])

for metric, rows in files.items():
    with open(OUT / f"{metric}.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["stack", "condition", "n", "median", "p90", "worst", "unit"])
        w.writeheader()
        w.writerows(rows)
print(sorted(files))
