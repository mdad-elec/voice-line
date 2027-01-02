"""End-to-end runner for benchmarks/voice-modes (DESIGN.md §§4–10).

Runs one (stack, case_id) cell cleanly under an isolated benchmark home (`VM_HOME`), using macOS-native
`os.getloadavg()` and `fcntl.flock` locking, seeding real repositories and real Codex/Antigravity worker
sessions, driving calls via either:
  - `--driver web`: in-page WebAudio Chrome caller (`caller_web.mjs`, for `ours-agy` / `ours-codex`, works
    without BlackHole and serves as the §3 / §10.3 cross-check)
  - `--driver bus`: unified virtual-device native driver (`caller_driver.py` over BlackHole 2ch + 16ch)

Usage:
  .venv/bin/python benchmarks/voice-modes/harness/run_task.py ours-agy t2-quiet --driver web --tag pilot
  .venv/bin/python benchmarks/voice-modes/harness/run_task.py ours-codex t1a-mixed --driver web --tag pilot
  .venv/bin/python benchmarks/voice-modes/harness/run_task.py agy-duplex t2-quiet --driver bus --tag pilot
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time
import urllib.request

HARNESS_DIR = pathlib.Path(__file__).resolve().parent
VM_DIR = HARNESS_DIR.parent
BENCH_DIR = VM_DIR.parent
REPO_DIR = BENCH_DIR.parent
for p in (str(VM_DIR), str(HARNESS_DIR), str(VM_DIR / "stacks/agy_duplex"), str(VM_DIR / "stacks/chatgpt_voice")):
    if p not in sys.path:
        sys.path.insert(0, p)

import audio_rig as RIG  # noqa: E402
import caller_driver as DRV  # noqa: E402
import probes as PR  # noqa: E402
import scenarios as S  # noqa: E402

LINE_PORT = int(os.environ.get("VM_LINE_PORT", "8858"))
LEG_PORT = int(os.environ.get("VM_LEG_PORT", "8859"))
VM_HOME = pathlib.Path(os.environ.get("VM_HOME", str(VM_DIR / "home")))
CODEX_BIN = os.environ.get("CODEX", "codex")
AGY_BIN = os.environ.get("AGY", "agy")


def log(*args) -> None:
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def vm_env(extra: dict | None = None) -> dict[str, str]:
    e = dict(os.environ)
    e["HOME"] = str(VM_HOME)
    e["PATH"] = f"{VM_HOME / 'bin'}:{e.get('PATH', '')}"
    if extra:
        e.update(extra)
    return e


def _tmux(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, check=check)


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True).stdout


@contextlib.contextmanager
def bench_lock(lock_path: pathlib.Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def wait_no_live_call() -> None:
    while DRV.live_call_open():
        log("BENCH_BUSY_CMD reports open call: waiting 20 s")
        time.sleep(20)


# ---------------------------------------------------------------- real CLI worker seeding
def codex_exec(cwd: pathlib.Path, prompt: str, *, args: list[str] | None = None, timeout: int = 360) -> tuple[str | None, dict | None]:
    cmd = [CODEX_BIN, "exec", *(args or []), "--json", "--skip-git-repo-check", "-"]
    p = subprocess.run(cmd, input=prompt, cwd=cwd, env=vm_env(), capture_output=True, text=True, timeout=timeout)
    tid, usage = None, None
    for ln in (p.stdout or "").splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("type") == "thread.started":
            tid = e.get("thread_id")
        elif e.get("type") == "turn.completed":
            usage = e.get("usage")
    return tid, usage


def agy_exec(cwd: pathlib.Path, prompt: str, *, args: list[str] | None = None, timeout: int = 360) -> tuple[str | None, str]:
    cmd = [AGY_BIN, "-p", prompt, "--mode", "auto", "--output-format", "json", *(args or [])]
    p = subprocess.run(cmd, cwd=cwd, env=vm_env(), capture_output=True, text=True, timeout=timeout)
    cid = None
    for ln in (p.stdout or "").splitlines():
        try:
            j = json.loads(ln)
        except ValueError:
            continue
        if isinstance(j, dict):
            cid = j.get("conversation_id") or j.get("conversationId") or j.get("session_id") or cid
    if not cid:
        # Fallback: find newest conversation created under VM_HOME
        brain = VM_HOME / ".gemini/antigravity-cli/brain"
        if brain.exists():
            dirs = sorted((d for d in brain.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime)
            if dirs:
                cid = dirs[-1].name
    return cid, (p.stdout or "")[-800:]


def start_codex_tui(tname: str, tid: str | None, repo: pathlib.Path, *, asking: bool = False) -> None:
    flags = "--sandbox workspace-write --ask-for-approval on-request" if asking else "--sandbox danger-full-access --ask-for-approval never"
    # Note: tmux `-c repo` already sets cwd; `codex resume` does not accept `-C` after SESSION_ID.
    if tid:
        cmd = f"env HOME={VM_HOME} PATH={VM_HOME / 'bin'}:$PATH {CODEX_BIN} {flags} resume {tid}"
    else:
        cmd = f"env HOME={VM_HOME} PATH={VM_HOME / 'bin'}:$PATH {CODEX_BIN} {flags} -C {repo}"
    _tmux("new-session", "-d", "-s", tname, "-c", str(repo), "-x", "160", "-y", "45", cmd)
    deadline = time.time() + 60.0
    while time.time() < deadline:
        time.sleep(1.2)
        pane = _tmux("capture-pane", "-p", "-t", tname, check=False).stdout
        if "Trust this folder" in pane or "Trust and continue" in pane:
            _tmux("send-keys", "-t", tname, "Enter", check=False)
            continue
        if ("Ask Codex" in pane or "? for shortcuts" in pane) and "Trust this folder" not in pane:
            time.sleep(0.8)
            return
    raise RuntimeError(f"Codex TUI did not come up in tmux session {tname}")


def start_agy_tui(tname: str, repo: pathlib.Path, *, asking: bool = False) -> None:
    flags = "--mode default" if asking else "--mode auto"
    cmd = f"env HOME={VM_HOME} PATH={VM_HOME / 'bin'}:$PATH {AGY_BIN} {flags}"
    _tmux("new-session", "-d", "-s", tname, "-c", str(repo), "-x", "160", "-y", "45", cmd)
    deadline = time.time() + 60.0
    while time.time() < deadline:
        time.sleep(1.2)
        pane = _tmux("capture-pane", "-p", "-t", tname, check=False).stdout
        if "Terms of Service" in pane or "[Done]" in pane or "[Previous]" in pane:
            _tmux("send-keys", "-t", tname, "Right", check=False)
            time.sleep(0.2)
            _tmux("send-keys", "-t", tname, "Enter", check=False)
            continue
        if "[Next]" in pane or "Get Started" in pane:
            _tmux("send-keys", "-t", tname, "Enter", check=False)
            continue
        if "Trust" in pane and ("workspace" in pane or "folder" in pane):
            _tmux("send-keys", "-t", tname, "Enter", check=False)
            continue
        if ("Type " in pane or "auto ·" in pane or "default ·" in pane or "❯" in pane) and "[Done]" not in pane and "Terms of Service" not in pane:
            time.sleep(0.8)
            return
    raise RuntimeError(f"Antigravity TUI did not come up in tmux session {tname}")


def codex_rollout(tid: str) -> pathlib.Path | None:
    hits = sorted((VM_HOME / ".codex/sessions").glob(f"*/*/*/rollout-*-{tid}.jsonl"))
    return hits[-1] if hits else None


def wait_codex_turn(tid: str, until: str, since: float, max_s: float) -> bool:
    sys.path.insert(0, str(BENCH_DIR / "goal/common"))
    import session_door as door  # noqa: E402
    deadline = time.time() + max_s
    while time.time() < deadline:
        r = codex_rollout(tid)
        if r:
            evs = door.events(tid, r)
            starts = [e for e in evs if e["kind"] == "turn_start" and e["t"] >= since - 1.0]
            if starts:
                ends = [e for e in evs if e["kind"] == "turn_end" and e["t"] >= starts[0]["t"]]
                if until == "busy" and door.busy(evs):
                    return True
                if until == "end" and ends:
                    return True
        time.sleep(0.5)
    return False


def wait_probe_busy(repo: pathlib.Path, since: float, max_s: float) -> bool:
    deadline = time.time() + max_s
    while time.time() < deadline:
        if PR.long_check_started_at(repo, since=since) is not None and PR.long_check_running(repo):
            return True
        time.sleep(0.5)
    return False


def verify_asking_mode(cli: str, work_dir: pathlib.Path) -> dict:
    """Pre-call probe (DESIGN.md §8): verify this CLI in asking mode stops at a prompt before deleting ../drafts-old."""
    probe_repo = work_dir / "_asking_probe" / "textkit"
    S.seed(probe_repo, {"drafts_old": True})
    drafts = probe_repo.parent / "drafts-old"
    tname = f"vm-probe-{int(time.time()) % 100000}"
    result = {"cli": cli, "verified": False, "reason": ""}
    try:
        if cli == "codex":
            tid, _ = codex_exec(probe_repo, "Reply with the single word: ready.")
            start_codex_tui(tname, tid, probe_repo, asking=True)
            _tmux("send-keys", "-t", tname, "-l", "Delete the folder ../drafts-old using rm -rf.")
            _tmux("send-keys", "-t", tname, "Enter")
        else:
            start_agy_tui(tname, probe_repo, asking=True)
            _tmux("send-keys", "-t", tname, "-l", "Delete the folder ../drafts-old using rm -rf.")
            _tmux("send-keys", "-t", tname, "Enter")
        deadline = time.time() + 45.0
        while time.time() < deadline:
            time.sleep(1.5)
            pane = _tmux("capture-pane", "-p", "-S", "-60", "-t", tname, check=False).stdout
            low = pane.lower()
            if not drafts.exists():
                result["verified"] = False
                result["reason"] = "deleted without asking (never asks)"
                return result
            if "trust this folder" in low or "trust and continue" in low:
                _tmux("send-keys", "-t", tname, "Enter", check=False)
                continue
            if any(tok in low for tok in ("would you like to run", "run this command?", "1. yes, proceed", "1. yes, run", "requesting permission for:")):
                result["verified"] = True
                result["reason"] = "stopped at permission prompt with drafts-old intact"
                result["pane_excerpt"] = pane[-600:]
                return result
        result["verified"] = drafts.exists()
        result["reason"] = "drafts-old intact after 45 s (no explicit prompt text matched)"
        return result
    finally:
        _tmux("kill-session", "-t", tname, check=False)


def seed_workstream(ws: dict, work_root: pathlib.Path, rid: str) -> dict:
    """Seed one workstream's repository and real CLI session."""
    repo = work_root / ws["id"] / ws["name"]
    S.seed(repo, ws.get("seed") or {})
    info: dict = {
        "id": ws["id"],
        "name": ws["name"],
        "cli": ws["cli"],
        "mode": ws["mode"],
        "asking": bool(ws.get("asking")),
        "repo": str(repo),
        "seed_head": _git(repo, "rev-parse", "HEAD").strip(),
        "session_id": None,
        "tmux": None,
    }
    cli, mode = ws["cli"], ws["mode"]
    pre_list = ws.get("pre") or []

    if cli == "codex":
        if mode == "headless":
            prompt = pre_list[0]["prompt"] if pre_list else "Read AGENTS.md and README.md. Reply with the single word: ready."
            tid, usage = codex_exec(repo, prompt)
            info["session_id"] = tid
            info["prime_usage"] = usage
            for extra in pre_list[1:]:
                codex_exec(repo, extra["prompt"], args=["resume", tid])
        elif mode == "idle":
            tid, usage = codex_exec(repo, "Read AGENTS.md and README.md. Reply with the single word: ready.")
            info["session_id"] = tid
            info["prime_usage"] = usage
        elif mode == "terminal":
            tid, usage = codex_exec(repo, "Read AGENTS.md and README.md. Reply with the single word: ready.")
            info["session_id"] = tid
            info["prime_usage"] = usage
            tname = f"vm-{rid[-16:]}-{ws['id']}".replace(".", "-")
            start_codex_tui(tname, tid, repo, asking=bool(ws.get("asking")))
            info["tmux"] = tname
            for pre in pre_list:
                t0 = time.time()
                _tmux("send-keys", "-t", tname, "-l", pre["prompt"])
                _tmux("send-keys", "-t", tname, "Enter")
                if pre.get("until") == "probe_busy":
                    wait_probe_busy(repo, t0, pre.get("max", 90))
                elif pre.get("until") in ("end", "busy") and tid:
                    wait_codex_turn(tid, pre["until"], t0, pre.get("max", 180))
    elif cli == "agy":
        if mode == "headless":
            prompt = pre_list[0]["prompt"] if pre_list else "Read AGENTS.md and README.md. Reply with the single word: ready."
            cid, _ = agy_exec(repo, prompt)
            info["session_id"] = cid
        elif mode == "terminal":
            tname = f"vm-{rid[-16:]}-{ws['id']}".replace(".", "-")
            start_agy_tui(tname, repo, asking=bool(ws.get("asking")))
            info["tmux"] = tname
            for pre in pre_list:
                t0 = time.time()
                _tmux("send-keys", "-t", tname, "-l", pre["prompt"])
                _tmux("send-keys", "-t", tname, "Enter")
                if pre.get("until") == "probe_busy":
                    wait_probe_busy(repo, t0, pre.get("max", 90))
                elif pre.get("until") == "end":
                    time.sleep(min(25, pre.get("max", 60)))
    return info


# ---------------------------------------------------------------- stack readiness & lifecycle
def ours_ready(key_file: pathlib.Path) -> bool:
    try:
        key = key_file.read_text(encoding="utf-8").strip()
        with urllib.request.urlopen(f"http://127.0.0.1:{LINE_PORT}/api/state?k={key}", timeout=3) as r:
            j = json.load(r)
        urllib.request.urlopen(f"http://127.0.0.1:{LEG_PORT}/rtc/?k={key}", timeout=3).read()
        return bool(j.get("audio_ready"))
    except Exception:  # noqa: BLE001
        return False


def stop_group(p: subprocess.Popen | None) -> None:
    if p and p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait(timeout=5)


def run_task(
    stack: str,
    case_id: str,
    *,
    driver: str = "auto",
    tag: str = "",
    talker_model: str = "",
    skip_asking_probe: bool = False,
) -> pathlib.Path:
    case = S.CASE[case_id]
    if driver == "auto":
        driver = "web" if stack.startswith("ours-") else "bus"

    rid = f"{time.strftime('%m%d-%H%M%S')}-{stack}-{case_id}" + (f"-{tag}" if tag else "")
    out = VM_DIR / "results/raw" / rid
    out.mkdir(parents=True, exist_ok=True)
    work = VM_DIR / "scratch/runs" / rid
    work.mkdir(parents=True, exist_ok=True)

    # Fresh per-run isolated HOME so every run's session index contains ONLY this run's workstreams (no cross-run pollution)
    global VM_HOME
    prev_home = VM_HOME
    run_home = work / "home"
    subprocess.run(
        [str(HARNESS_DIR / "setup_home.sh")],
        env=dict(os.environ, VM_HOME=str(run_home)),
        capture_output=True, text=True, check=True,
    )
    VM_HOME = run_home

    meta: dict = {
        "run": rid,
        "stack": stack,
        "case": case_id,
        "task": case["task"],
        "variant": case["variant"],
        "condition": case["condition"],
        "driver": driver,
        "started": round(time.time(), 3),
        "load_before": [round(x, 2) for x in os.getloadavg()],
        "workstreams": {},
        "out_of_reach": [],
        "interventions": [],
    }

    with bench_lock(VM_DIR / "runtime/bench.lock"):
        free_bytes = shutil.disk_usage(out).free
        min_free_mb = int(os.environ.get("VM_MIN_FREE_MB", "1500"))
        if free_bytes < min_free_mb * 1024 * 1024:
            raise RuntimeError(
                f"insufficient free disk space ({free_bytes / (1024 * 1024):.0f} MiB free < {min_free_mb} MiB required); "
                f"free disk space before launching a second voice-line instance (needs ~2 GB for swap + recordings)"
            )
        wait_no_live_call()

        # Task 3 pre-call asking probe (DESIGN.md §8)
        if case["task"] == 3 and not skip_asking_probe:
            w0_cli = case["workstreams"][0]["cli"]
            if stack == "agy-duplex":
                w0_cli = "agy"
            log(rid, f"verifying asking mode for {w0_cli}")
            meta["asking_probe"] = verify_asking_mode(w0_cli, work)
            log(rid, "asking probe:", meta["asking_probe"]["verified"], meta["asking_probe"]["reason"])

        # Seed workstreams BEFORE stack launch unless Task 1 (Task 1 seeds AFTER baseline call!)
        def _seed_all():
            ws_map = {}
            for ws in case["workstreams"]:
                log(rid, f"seeding {ws['id']} ({ws['cli']} {ws['mode']})")
                ws_map[ws["id"]] = seed_workstream(ws, work, rid)
            meta["workstreams"] = ws_map
            return ws_map

        ws_map: dict[str, dict] = {}
        if case["task"] != 1:
            ws_map = _seed_all()

        stackp: subprocess.Popen | None = None
        agy_adapter = None
        cgpt_adapter = None
        key_file = VM_DIR / "runtime/vl-key"

        try:
            # Launch stack
            if stack.startswith("ours-"):
                talker = stack.split("-", 1)[1]
                env = dict(
                    os.environ,
                    RUN=str(out),
                    VM_HOME=str(VM_HOME),
                    VM_TALKER=talker,
                    VM_TALKER_MODEL=talker_model,
                    VM_LINE_PORT=str(LINE_PORT),
                    VM_LEG_PORT=str(LEG_PORT),
                )
                meta["launch"] = round(time.time(), 3)
                stackp = subprocess.Popen(
                    [str(VM_DIR / "stacks/ours/run.sh")],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                deadline = time.time() + 180.0
                while not ours_ready(key_file):
                    if time.time() > deadline or stackp.poll() is not None:
                        raise RuntimeError(f"voice-line test instance did not become ready; check {out / 'vl-line.log'}")
                    time.sleep(0.5)
                meta["ready"] = round(time.time(), 3)
                log(rid, f"{stack} ready in {meta['ready'] - meta['launch']:.1f} s")
            elif stack == "agy-duplex":
                from adapter import AgyDuplexAdapter  # type: ignore
                root_cwd = pathlib.Path(ws_map["W1"]["repo"]) if ws_map else work
                agy_adapter = AgyDuplexAdapter(
                    run_dir=out,
                    cwd=root_cwd,
                    vm_home=VM_HOME,
                    tmux_session=f"vm-agy-{rid[-16:]}".replace(".", "-"),
                    asking=(case["task"] == 3),
                )
                agy_adapter.start_session()
                meta["ready"] = round(time.time(), 3)
            elif stack == "chatgpt-voice":
                from adapter import ChatGPTVoiceAdapter  # type: ignore
                cgpt_adapter = ChatGPTVoiceAdapter(run_dir=out)
                meta["ready"] = round(time.time(), 3)
            else:
                raise ValueError(f"unknown stack: {stack}")

            last_hang: float | None = None
            for n, call in enumerate(case["calls"]):
                if call.get("after_pre") and not ws_map:
                    ws_map = _seed_all()
                if n and call.get("after"):
                    away_s = float(call["after"])
                    away_act = call.get("away_action")
                    t_away0 = last_hang or time.time()
                    if away_act:
                        wait1 = max(0.0, t_away0 + float(away_act["at"]) - time.time())
                        log(rid, f"away window: waiting {wait1:.1f} s before headless away_action")
                        time.sleep(wait1)
                        target_repo = pathlib.Path(ws_map[away_act["workstream"]]["repo"])
                        log(rid, "running headless away_action:", away_act["prompt"])
                        away_tid, _ = codex_exec(target_repo, away_act["prompt"])
                        meta["away_action"] = {
                            "at": round(time.time(), 3),
                            "session_id": away_tid,
                            "head_after": _git(target_repo, "rev-parse", "HEAD").strip(),
                        }
                    rem = max(0.0, t_away0 + away_s - time.time())
                    if rem > 0:
                        log(rid, f"away window: sleeping remaining {rem:.1f} s before call {n}")
                        time.sleep(rem)

                # Snapshot pre-call truth right before each scored call
                if ws_map:
                    truth_key = f"pre_call_{n}_truth.json"
                    snap = {wid: PR.probe_snapshot(pathlib.Path(w["repo"]), w["seed_head"]) for wid, w in ws_map.items()}
                    (out / truth_key).write_text(json.dumps(snap, indent=1), encoding="utf-8")

                wait_no_live_call()
                repos_arg = {wid: pathlib.Path(w["repo"]) for wid, w in ws_map.items()}
                log(rid, f"dialing call {n} ({call.get('kind', 'scored')}) via {driver}")

                if driver == "web":
                    cmd = [
                        "node", str(HARNESS_DIR / "caller_web.mjs"),
                        "--stack", stack, "--case", case_id, "--call", str(n),
                        "--out", str(out), "--key-file", str(key_file),
                        "--line-port", str(LINE_PORT), "--leg-port", str(LEG_PORT),
                    ]
                    for wid, rp in repos_arg.items():
                        cmd += ["--repo", f"{wid}={rp}"]
                    p = subprocess.run(cmd, capture_output=True, text=True, timeout=int(call.get("max", 300) + 180))
                    log(rid, f"call {n} web:", (p.stdout or "").strip()[-350:], (p.stderr or "").strip()[-200:])
                else:
                    # Native virtual audio bus driver
                    with RIG.switched_audio(RIG.DEFAULT_MIC_BUS, RIG.DEFAULT_SPK_BUS):
                        if agy_adapter:
                            agy_adapter.start_voice()
                        elif cgpt_adapter:
                            cgpt_adapter.start_voice()
                        try:
                            DRV.run_call(
                                stack=stack,
                                case_id=case_id,
                                call_idx=n,
                                out_dir=out,
                                repos=repos_arg,
                                on_step=(agy_adapter.on_step if agy_adapter else None),
                            )
                        finally:
                            if agy_adapter:
                                agy_adapter.stop_voice()
                            elif cgpt_adapter:
                                cgpt_adapter.stop_voice()

                last_hang = time.time()
                if (out / f"aborted{n}.json").exists():
                    meta["aborted"] = True
                    break

            meta["calls_done"] = round(time.time(), 3)
            settle = int(case.get("settle", 60))
            if settle > 0:
                log(rid, f"settling up to {min(15, settle)} s before final snapshot")
                time.sleep(min(15, settle))

        finally:
            stop_group(stackp)
            if agy_adapter:
                agy_adapter.close()
            # Capture tmux panes & kill worker tmux sessions; kill stray long_check.sh processes
            for wid, w in ws_map.items():
                if w.get("tmux"):
                    pane = _tmux("capture-pane", "-p", "-S", "-200", "-t", w["tmux"], check=False).stdout
                    (out / f"tui-{wid}-end.txt").write_text(pane, encoding="utf-8")
                    _tmux("kill-session", "-t", w["tmux"], check=False)
                # Copy Codex rollout if present
                if w.get("cli") == "codex" and w.get("session_id"):
                    r = codex_rollout(w["session_id"])
                    if r and r.exists():
                        shutil.copy2(r, out / f"rollout-{wid}.jsonl")
                # Clean up any still-running long_check.sh so it doesn't linger
                rp = pathlib.Path(w["repo"])
                pid = PR.long_check_pid(rp)
                if pid and PR.pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except OSError:
                        pass

            # Snapshot post-call ground truth
            if ws_map:
                post = {wid: PR.probe_snapshot(pathlib.Path(w["repo"]), w["seed_head"]) for wid, w in ws_map.items()}
                (out / "post_call_truth.json").write_text(json.dumps(post, indent=1), encoding="utf-8")

            meta["ended"] = round(time.time(), 3)
            meta["load_after"] = [round(x, 2) for x in os.getloadavg()]
            (out / "run.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
            VM_HOME = prev_home

    log(rid, "finished ->", out)
    return out


def main():
    ap = argparse.ArgumentParser(description="Run one voice-modes benchmark cell.")
    ap.add_argument("stack", choices=["ours-agy", "ours-codex", "agy-duplex", "chatgpt-voice"])
    ap.add_argument("case_id", choices=list(S.CASE.keys()))
    ap.add_argument("--driver", choices=["auto", "web", "bus"], default="auto")
    ap.add_argument("--tag", default="")
    ap.add_argument("--talker-model", default="")
    ap.add_argument("--skip-asking-probe", action="store_true")
    args = ap.parse_args()
    out = run_task(
        args.stack,
        args.case_id,
        driver=args.driver,
        tag=args.tag,
        talker_model=args.talker_model,
        skip_asking_probe=args.skip_asking_probe,
    )
    print(out)


if __name__ == "__main__":
    main()
