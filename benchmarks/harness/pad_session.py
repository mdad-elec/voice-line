"""Grow a THROWAWAY working session (made for this benchmark, its id in benchmarks/scratch/) with neutral filler turns to
about <target> tokens of history. Never point it at a session you work in: it writes turns into the session.
    "$LK_PYTHON" benchmarks/harness/pad_session.py codex|claude <target tokens> [<id file name in scratch/, default <provider>-ws.id>]
Prints the session's context size after each turn (as the provider reports it) and writes it to scratch/<id name>.size.
Each turn is billed to your own Codex or Claude account. PAD_MODEL overrides the model the filler turns run on."""
import json
import pathlib
import random
import subprocess
import sys

VC = pathlib.Path(__file__).resolve().parents[1]          # the benchmarks folder
sys.path.insert(0, str(VC / "harness"))
from make_sessions import sentence  # noqa: E402

import os
CHUNK_TOKENS = int(os.environ.get("PAD_CHUNK", "45000"))
HEAD = ("Background reading for a benchmark (neutral made-up sentences; nothing to do with them). "
        "Reply with the single word: Noted.\n\n")


def filler(rng, tokens):
    out, n = [], 0
    while n < tokens * 4:          # (about 4 characters a token)
        s = sentence(rng)
        out.append(s)
        n += len(s) + 1
    return HEAD + " ".join(out)


def codex_turn(ws, text):
    p = subprocess.run(["codex", "exec", "resume", ws, "--json", "-m", os.environ.get("PAD_MODEL", "gpt-6-luna"), "--skip-git-repo-check", "--ignore-user-config",
                        "-c", 'sandbox_mode="read-only"', "-"], input=text, capture_output=True, text=True,
                       cwd=VC / "scratch/codex-ws", timeout=900)
    usage = None
    for ln in p.stdout.splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("type") == "turn.completed":
            usage = e.get("usage")
    return (usage or {}).get("input_tokens"), usage


def claude_turn(ws, text):
    p = subprocess.run(["claude", "-p", "--resume", ws, "--model", os.environ.get("PAD_MODEL", "sonnet"), "--tools", "", "--strict-mcp-config", "--mcp-config",
                        '{"mcpServers":{}}', "--setting-sources", "user", "--output-format", "json"], input=text,
                       capture_output=True, text=True, cwd=VC / "scratch/claude-ws", timeout=900)
    d = json.loads(p.stdout)
    u = d.get("usage") or {}
    ctx = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
    return ctx, {k: u.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")}


if __name__ == "__main__":
    prov, target = sys.argv[1], int(sys.argv[2])
    idf = sys.argv[3] if len(sys.argv) > 3 else f"{prov}-ws.id"
    ws = (VC / "scratch" / idf).read_text().strip()
    rng = random.Random(f"pad-{prov}-{target}")
    turn = codex_turn if prov == "codex" else claude_turn
    size, _ = turn(ws, "Reply with the single word: Noted.")
    print(json.dumps({"start_context_tokens": size}), flush=True)
    while size is not None and size < target:
        size, u = turn(ws, filler(rng, min(CHUNK_TOKENS, max(4000, int((target - size) / float(os.environ.get("PAD_RATIO", "1")))))))
        print(json.dumps({"context_tokens": size, "usage": u}), flush=True)
    (VC / "scratch" / idf.replace(".id", ".size")).write_text(str(size))
