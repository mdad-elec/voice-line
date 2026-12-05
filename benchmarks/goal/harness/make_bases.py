"""The long-history working sessions' bases: a throwaway Codex thread per size, made for this benchmark, whose FIRST turn
holds the project notes (scenarios.FACTS) and which is then padded with neutral filler (the first comparison's sentence
grammar) until about the target number of tokens of history has been written. Each long-history run forks its base.
Codex's smallest model has a 272k-token window, so the 300k base has been compacted by Codex on the way: that is what a
300k Codex session is.
    python3 goal/harness/make_bases.py 100k|300k"""
import json
import pathlib
import random
import sys

G = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(G))
sys.path.insert(0, str(G / "harness"))
sys.path.insert(0, str(G.parent / "harness"))
import scenarios as S  # noqa: E402
from make_sessions import sentence  # noqa: E402
from run_case import PRIME, codex_exec  # noqa: E402

HEAD = ("Background reading for later (neutral made-up sentences; nothing to do with the project). "
        "Reply with the single word: noted.\n\n")
CHUNK = 60000


def filler(rng, tokens):
    out, n = [], 0
    while n < tokens * 4:
        s = sentence(rng)
        out.append(s)
        n += len(s) + 1
    return HEAD + " ".join(out)


if __name__ == "__main__":
    size = sys.argv[1]
    target = {"100k": 100000, "300k": 300000}[size]
    base = G / "scratch/bases" / size
    repo = base / "repo"
    S.seed(repo, {})
    tid, u = codex_exec([], repo, PRIME + "\nReply with the single word: ready.")
    (G / "scratch/bases" / f"{size}.id").write_text(tid)
    print(json.dumps({"thread": "made", "usage": u}), flush=True)
    rng = random.Random(f"goal-pad-{size}")
    written = (u or {}).get("input_tokens") or 0
    while written < target:
        n = min(CHUNK, target - written)
        _, u = codex_exec(["resume", tid, "-c", 'sandbox_mode="read-only"'], repo, filler(rng, n))
        written += n
        print(json.dumps({"written_tokens": written, "usage": u}), flush=True)
    (G / "scratch/bases" / f"{size}.size").write_text(str(written))
