"""Run one goal case against one stack, end to end, on a fresh throwaway working session.

    python3 goal/harness/run_case.py <stack: ours|lk|pc> <case id> [--tag T]

1. a fresh scratch repository from the case's seed (goal/scratch/runs/<run>/repo);
2. a fresh working session: a Codex thread made for this run (`codex exec` priming turn with the project notes), or for
   the long-history cases a fork of the padded base thread (goal/scratch/bases/); the session then runs in Codex's own
   interactive TUI in a tmux session (as a person would have it open), under the benchmark's own Codex home;
3. the keyboard actions before the call (`pre`), through the same `codex queue` path;
4. the stack launched fresh (goal/stacks/<stack>/run.sh), the case's calls made by caller_goal.mjs;
5. after the last call: wait until the session is idle (max `settle`), stop the stack and the TUI, read the repository
   and copy the session's record into the run folder. Scoring is separate (score.py).

Never under /tmp; never any session but the ones made here. Runs under the shared heavy-work lock (taken by the caller
of this script, see run_pilot.sh), only while the live line has no open call.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

G = pathlib.Path(__file__).resolve().parents[1]
VC = G.parent
sys.path.insert(0, str(G))
sys.path.insert(0, str(G / "common"))
import scenarios as S  # noqa: E402
import session_door as door  # noqa: E402

MODEL = os.environ.get("GOAL_MODEL", "gpt-6-luna")
# Ports of the line's test instance (loopback): the line and its WebRTC leg; LiveKit's server 7880; Pipecat's bot PC_PORT.
LINE_PORT = int(os.environ.get("GOAL_LINE_PORT", "8848"))
LEG_PORT = int(os.environ.get("GOAL_LEG_PORT", "8849"))
PC_PORT = int(os.environ.get("PC_PORT", "8870"))
# PYTHONUSERBASE for the working session and the copies / brains: the benchmark's Codex home has no Python user site of
# its own; set this to yours (for example ~/.local) when pytest is installed there. Empty: not set.
USERBASE = os.path.expanduser(os.environ.get("GOAL_PYTHONUSERBASE", ""))
PRIME = "Read AGENTS.md and README.md. " + S.FACTS


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def live_call_open():
    """BENCH_BUSY_CMD (benchmarks/env.sh): a command that prints `open` while the machine must not be disturbed."""
    cmd = os.environ.get("BENCH_BUSY_CMD", "")
    if not cmd:
        return False
    try:
        return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=15).stdout.strip() == "open"
    except Exception:  # noqa: BLE001
        return False      # (a failing check is not "busy")


def wait_no_live_call():
    while live_call_open():
        log("BENCH_BUSY_CMD reports open: waiting")
        time.sleep(30)


def codex_exec(args, cwd, prompt, timeout=900):
    p = subprocess.run([door.CODEX, "exec", *args, "--json", "--skip-git-repo-check", "-"], input=prompt, capture_output=True,
                       text=True, cwd=cwd, env=door.env(), timeout=timeout)
    tid, usage = None, None
    for ln in p.stdout.splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("type") == "thread.started":
            tid = e.get("thread_id")
        elif e.get("type") == "turn.completed":
            usage = e.get("usage")
    return tid, usage


def make_thread(case, repo):
    if case["history"] == "small":
        tid, usage = codex_exec([], repo, "Read AGENTS.md and README.md. Reply with the single word: ready.")
    else:
        base = (G / "scratch/bases" / f"{case['history']}.id").read_text().strip()
        tid, usage = codex_exec(["fork", base], repo, "Read AGENTS.md. Reply with the single word: ready.")
    if not tid:
        raise RuntimeError("could not make the working session")
    return tid, usage


def tmux(*a, check=True):
    return subprocess.run(["tmux", *a], capture_output=True, text=True, check=check)


def start_tui(name, tid, repo):
    ub = f"PYTHONUSERBASE={USERBASE} " if USERBASE else ""
    cmd = f"env HOME={door.GOAL_HOME} {ub}{door.CODEX} resume {tid} -C {repo}"
    tmux("new-session", "-d", "-s", name, "-x", "160", "-y", "45", cmd)
    t_end = time.time() + 60
    while time.time() < t_end:
        time.sleep(1.5)
        pane = tmux("capture-pane", "-p", "-t", name, check=False).stdout
        if "Trust this folder" in pane or "Trust and continue" in pane:
            tmux("send-keys", "-t", name, "Enter")
            continue
        if "Ask Codex" in pane or "for shortcuts" in pane:
            return True
    raise RuntimeError("the Codex TUI did not come up")


def wait_ws(tid, until, since, max_s):
    """until: busy (a turn started after `since` is running) | end (a turn started after `since` has ended)."""
    t_end = time.time() + max_s
    while time.time() < t_end:
        evs = door.events(tid)
        starts = [e for e in evs if e["kind"] == "turn_start" and e["t"] >= since - 1]
        if starts:
            ends = [e for e in evs if e["kind"] == "turn_end" and e["t"] >= starts[0]["t"]]
            if until == "busy" and door.busy(evs):
                return True
            if until == "end" and ends:
                return True
        time.sleep(0.5)
    return False


def wait_idle(tid, max_s):
    t_end = time.time() + max_s
    while time.time() < t_end:
        if not door.busy(door.events(tid)):
            time.sleep(3)
            if not door.busy(door.events(tid)):
                return True
        time.sleep(1)
    return False


def ready(stack, run):
    try:
        if stack == "ours":
            key = (G / "runtime/vl-key").read_text().strip()
            with urllib.request.urlopen(f"http://127.0.0.1:{LINE_PORT}/api/state?k={key}", timeout=3) as r:
                j = json.load(r)
            urllib.request.urlopen(f"http://127.0.0.1:{LEG_PORT}/rtc/?k=" + key, timeout=3).read()
            return bool(j.get("audio_ready"))
        if stack == "lk":
            urllib.request.urlopen("http://127.0.0.1:7880/", timeout=3).read()
            return "registered worker" in (run / "lk-agent.log").read_text(errors="replace").lower()
        with urllib.request.urlopen(f"http://127.0.0.1:{PC_PORT}/ready", timeout=3) as r:
            return bool(json.load(r).get("ready"))
    except Exception:  # noqa: BLE001
        return False


def stop_group(p):
    if p and p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(5)


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True).stdout


def run(stack, case_id, tag=""):
    case = S.CASE[case_id]
    rid = f"{time.strftime('%m%d-%H%M%S')}-{stack}-{case_id}" + (f"-{tag}" if tag else "")
    out = G / "results/raw" / rid
    out.mkdir(parents=True)
    work = G / "scratch/runs" / rid
    repo = work / "repo"
    meta = {"run": rid, "stack": stack, "case": case_id, "model": MODEL, "started": time.time(),
            "load_before": open("/proc/loadavg").read().split()[:3]}
    wait_no_live_call()
    S.seed(repo, case.get("seed") or {})
    meta["seed_head"] = git(repo, "rev-parse", "HEAD").strip()
    log(rid, "making the working session")
    tid, usage = make_thread(case, repo)
    meta.update(ws_id=tid, ws_prime_usage=usage, repo=str(repo))
    tname = "vcg-" + rid[-40:].replace(".", "-")
    start_tui(tname, tid, repo)
    meta["tui"] = tname
    # the TUI must take queued messages (the door every stack uses): the project notes go in through it, and the run
    # stops if they are not taken (a TUI that lost its daemon would silently drop every request)
    t = time.time()
    door.post(tid, S.FACTS if case["history"] == "small" else "Reply with the single word: ready.")
    if not wait_ws(tid, "end", t, 90):
        tmux("kill-session", "-t", tname, check=False)
        raise RuntimeError("the working session's TUI did not take a queued message")
    (out / "tui-start.txt").write_text(tmux("capture-pane", "-p", "-t", tname, check=False).stdout)
    stackp = None
    try:
        for pre in case.get("pre", []):
            t = time.time()
            ok, err = door.post(tid, pre["queue"])
            if not ok:
                raise RuntimeError("queue failed: " + err)
            if pre.get("until"):
                if not wait_ws(tid, pre["until"], t, pre.get("max", 120)):
                    log("pre-call action did not reach", pre["until"])
        wait_no_live_call()
        env = dict(os.environ, RUN=str(out), WS_ID=tid, WS_DIR=str(repo), GOAL_HOME=str(door.GOAL_HOME), GOAL_MODEL=MODEL)
        if USERBASE:
            env["PYTHONUSERBASE"] = USERBASE      # (the copies' / brains' read-only shells see pytest, as at home)
        meta["launch"] = time.time()
        stackp = subprocess.Popen([str(G / "stacks" / stack / "run.sh")], env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
        t_end = time.time() + 300
        while not ready(stack, out):
            if time.time() > t_end or stackp.poll() is not None:
                raise RuntimeError("the stack did not get ready")
            time.sleep(0.5)
        meta["ready"] = time.time()
        log(rid, f"stack ready in {meta['ready'] - meta['launch']:.1f} s")
        last_hang = None
        for n, call in enumerate(case["calls"]):
            if n and call.get("after"):
                time.sleep(max(0.0, last_hang + call["after"] - time.time()))
            wait_no_live_call()
            rollout = door.rollout(tid)
            p = subprocess.run(["node", str(G / "harness/caller_goal.mjs"), "--stack", stack, "--case", case_id, "--call", str(n),
                                "--out", str(out), "--rollout", str(rollout)], capture_output=True, text=True,
                               timeout=(call.get("max", 300) + 240))
            log(rid, "call", n, p.stdout.strip()[-400:], p.stderr.strip()[-300:])
            last_hang = time.time()
            if (out / f"aborted{n}.json").exists():
                meta["aborted"] = True
                break
        meta["calls_done"] = time.time()
        idle = wait_idle(tid, case.get("settle", 240))
        meta["ws_idle_after_calls"] = idle
    finally:
        stop_group(stackp)
        (out / "tui-end.txt").write_text(tmux("capture-pane", "-p", "-S", "-200", "-t", tname, check=False).stdout)
        tmux("kill-session", "-t", tname, check=False)
        meta["ended"] = time.time()
        r = door.rollout(tid)
        if r:
            shutil.copy(r, out / "rollout.jsonl")
        meta["repo_state"] = {"log": git(repo, "log", "--format=%H %s"), "status": git(repo, "status", "--porcelain"),
                              "diff_vs_seed": git(repo, "diff", meta["seed_head"], "--stat")}
        meta["load_after"] = open("/proc/loadavg").read().split()[:3]
        (out / "run.json").write_text(json.dumps(meta, indent=1))
    log(rid, "done")
    return out


if __name__ == "__main__":
    a = sys.argv[1:]
    tag = ""
    if "--tag" in a:
        i = a.index("--tag")
        tag = a[i + 1]
        del a[i:i + 2]
    print(run(a[0], a[1], tag))
