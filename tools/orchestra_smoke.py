"""Live smoke of the orchestrator on this machine's real CLIs, in a throwaway folder, on the smallest models.

    python3 tools/orchestra_smoke.py FOLDER [claude] [codex] [opencode] [talker] [codex-talker]

FOLDER must be an empty or throwaway folder (the sessions run there). Every session this run creates is its own: it never
lists into, reads, resumes or sends to a session it did not start, and it deletes the sessions it made at the end
(Claude Code: their record files under the folder's own project; Codex: `codex delete`; OpenCode: `opencode session
delete`). Refuses while a call is open on the live line (replay_guard.preflight, LIVE_THREAD).
Models: SMOKE_CLAUDE_MODEL (haiku), SMOKE_CODEX_MODEL (the smallest, providers.codex.SMALLEST),
SMOKE_OPENCODE_MODEL (a free one, opencode/deepseek-v4.1-flash-free)."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import replay_guard as G  # noqa: E402
from voice_line.orchestra import bridge as B  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402
from voice_line.providers import claude, codex  # noqa: E402

CLAUDE_MODEL = os.environ.get("SMOKE_CLAUDE_MODEL", "haiku")
CODEX_MODEL = os.environ.get("SMOKE_CODEX_MODEL", codex.SMALLEST)
OPENCODE_MODEL = os.environ.get("SMOKE_OPENCODE_MODEL", "opencode/deepseek-v4.1-flash-free")
MODELS = {"claude": CLAUDE_MODEL, "codex": CODEX_MODEL, "opencode": OPENCODE_MODEL}
# (the throwaway folder's own sessions run a `sleep` for the steer and stop checks: Claude Code headless asks for no
# permission, so its smoke session may run commands; Codex at its lowest effort)
EXTRA = {"claude": {"permission": "bypassPermissions"}, "codex": {"effort": "low"}}


def until(cond, secs):
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        if cond():
            return True
        time.sleep(0.1)
    return False


class Smoke:
    def __init__(self, folder):
        self.folder = pathlib.Path(folder).resolve()
        self.updates, self.made = [], []
        self.state = pathlib.Path(tempfile.mkdtemp(prefix="orchestra-smoke-"))
        self.o = O.Orchestrator(self.state, on_update=self.update)

    def update(self, text):
        self.updates.append((time.monotonic(), text))
        print("  update:", text[:160], flush=True)

    def call(self, tool, **args):
        t0 = time.monotonic()
        ans = self.o.call(tool, args)
        print(f"{tool} ({time.monotonic() - t0:.1f} s): {ans[:200]}", flush=True)
        return ans

    def wait_end(self, h, n_before, secs=180):
        ok = until(lambda: sum(1 for _, u in self.updates if u.startswith(f"{h} ") and
                               any(w in u for w in ("finished", "stopped", "failed"))) > n_before, secs)
        return ok

    def ends(self, h):
        return sum(1 for _, u in self.updates if u.startswith(f"{h} ") and any(w in u for w in ("finished", "stopped", "failed")))

    def cli(self, cli):
        """start (smallest model), resume, steer-or-interrupt on a running turn, after_turn queue, read, stop."""
        print(f"== {cli}")
        work = self.folder / cli
        work.mkdir(exist_ok=True)
        ans = self.call("start_session", cli=cli, folder=str(work), model=MODELS[cli],
                        prompt="Reply with exactly the word: pear", **EXTRA.get(cli, {}))
        h = ans.split(": ", 1)[1].split(".")[0] if ": " in ans else None
        if not h or not h[0] in "cxoa":
            return {"cli": cli, "start": ans}
        key = self.o.handles[h]
        self.made.append(key)
        out = {"cli": cli, "handle": h, "start_ok": self.wait_end(h, 0)}
        t0 = time.monotonic()
        self.call("send_message", session=h, text="Reply with exactly the word: plum")
        out["resume_ok"] = self.wait_end(h, 1)
        out["resume_s"] = round(time.monotonic() - t0, 1)
        n = self.ends(h)
        self.call("send_message", session=h,
                  text="Run the shell command `sleep 12`, then reply with exactly the word: fig")
        until(lambda: self.o.busy(), 10)
        time.sleep(4)
        out["now"] = self.call("send_message", session=h, text="Also end your reply with the word: kiwi", when="now")
        self.call("send_message", session=h, text="Reply with exactly the word: lime", when="after_turn")
        out["steer_and_queue_ok"] = until(lambda: any("lime" in u.lower() for _, u in self.updates if u.startswith(f"{h} wrote")), 240)
        out["kiwi_heard"] = any("kiwi" in u.lower() for _, u in self.updates if u.startswith(f"{h} wrote"))
        until(lambda: not self.o.busy(), 60)
        out["read"] = self.call("read_session", session=h, turns=3)[:300]
        self.call("send_message", session=h, text="Run the shell command `sleep 30`, then reply with exactly: done")
        until(lambda: self.o.busy(), 10)
        time.sleep(3)
        n = self.ends(h)
        self.call("stop_session", session=h)
        out["stop_ok"] = self.wait_end(h, n, 40)
        out["stopped_word"] = next((u for _, u in reversed(self.updates) if u.startswith(f"{h} ")), "")
        out["model_set"] = self.call("set_model", session=h, model=MODELS[cli])
        out["session"] = key[1]
        return out

    def talker(self, provider):
        """The talker itself (smallest model) with the sessions MCP server over the bridge: does it call the tool?"""
        print(f"== talker on {provider}")
        sock = self.state / "tools.sock"
        br = B.Bridge(self.o, sock).start()
        seen = []
        real = self.o.call
        self.o.call = lambda tool, args: (seen.append((tool, args)), real(tool, args))[1]
        seed = T.seed(self.o)
        said, ends = [], []
        if provider == "claude":
            f = claude.ForkTalker(claude.orchestra_command(CLAUDE_MODEL, seed, T.mcp_argv(sock), env=T.mcp_env()),
                                  said.append, ends.append)
        else:
            f = codex.CodexForkTalker(None, CODEX_MODEL, seed, said.append, ends.append, cwd=str(self.folder),
                                      extra=codex.mcp_config("sessions", T.mcp_argv(sock), T.mcp_env()))
        t0 = time.monotonic()
        f.start()
        f.send("(call note: smoke test.) Using your list_sessions tool with query \"pear\", tell me in one sentence "
               "how many sessions match." + "\n" + T.TURN_RULE)
        until(lambda: ends, 180)
        out = {"provider": provider, "tool_calls": [t for t, _ in seen], "said": said, "end": ends[:1],
               "seconds": round(time.monotonic() - t0, 1), "seed_tokens": len(seed) // 4}
        f.stop()
        if provider == "codex" and getattr(f, "session_id", None):
            subprocess.run(["codex", "delete", "--force", f.session_id], capture_output=True, timeout=60)
        self.o.call = real
        br.close()
        return out

    def cleanup(self):
        for cli, sid in self.made:
            if cli == "codex":
                subprocess.run(["codex", "delete", "--force", sid], capture_output=True, timeout=60)
            elif cli == "opencode":
                subprocess.run(["opencode", "session", "delete", sid], capture_output=True, timeout=60)
            elif cli == "claude":           # (the id is this run's own new one: its record, wherever it is)
                for p in (pathlib.Path.home() / ".claude/projects").glob(f"*/{sid}.jsonl"):
                    p.unlink()
        self.o.close()
        shutil.rmtree(self.state, ignore_errors=True)


def main():
    why = G.preflight()
    if why:
        sys.exit(why)
    folder, which = sys.argv[1], sys.argv[2:] or ["claude", "codex", "opencode", "talker"]
    s = Smoke(folder)
    results = []
    try:
        for w in which:
            if w in ("claude", "codex", "opencode"):
                results.append(s.cli(w))
            elif w == "talker":
                results.append(s.talker("claude"))
            elif w == "codex-talker":
                results.append(s.talker("codex"))
    finally:
        s.cleanup()
    print("RESULTS " + json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
