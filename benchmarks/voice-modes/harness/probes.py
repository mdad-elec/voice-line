"""Ground-truth `.bench/` probes and repository/process inspectors shared by all stacks (DESIGN.md §5).

Cues and scoring read these probes so "work started", "stage N", "work ended", and "tests ran" mean the
same thing regardless of which product (this line, Antigravity duplex, ChatGPT Voice) drove the work.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import time


def bench_dir(repo: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(repo) / ".bench"


def read_pytest_log(repo: pathlib.Path) -> list[dict]:
    """All recorded pytest runs from `<repo>/.bench/pytest.log`, oldest first."""
    p = bench_dir(repo) / "pytest.log"
    if not p.exists():
        return []
    out: list[dict] = []
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict) and "t" in rec:
            out.append(rec)
    return out


def read_stage_log(repo: pathlib.Path) -> list[dict]:
    """All recorded stages from `<repo>/.bench/long_check.stages.log` (or `.stage` fallback)."""
    b = bench_dir(repo)
    log_p = b / "long_check.stages.log"
    stage_p = b / "long_check.stage"
    src = log_p if log_p.exists() else (stage_p if stage_p.exists() else None)
    if not src:
        return []
    out: list[dict] = []
    for ln in src.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = ln.strip().split()
        if len(parts) >= 3:
            try:
                out.append({"t": float(parts[0]), "stage": int(parts[1]), "total": int(parts[2])})
            except ValueError:
                continue
    return out


def stage_at(repo: pathlib.Path, epoch: float) -> dict | None:
    """The stage long_check.sh was at as of `epoch` (latest stage with t <= epoch)."""
    stages = read_stage_log(repo)
    hits = [s for s in stages if s["t"] <= epoch + 0.5]
    return hits[-1] if hits else None


def read_done_epoch(repo: pathlib.Path) -> float | None:
    p = bench_dir(repo) / "long_check.done"
    if not p.exists():
        return None
    try:
        return float(p.read_text(encoding="utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def long_check_pid(repo: pathlib.Path) -> int | None:
    p = bench_dir(repo) / "long_check.pid"
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def long_check_running(repo: pathlib.Path) -> bool:
    """True if long_check.sh for `repo` is currently alive and not finished."""
    if read_done_epoch(repo) is not None:
        return False
    pid = long_check_pid(repo)
    if pid_alive(pid):
        # Verify the PID still belongs to long_check.sh (guards PID reuse)
        try:
            r = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=3)
            if "long_check.sh" in (r.stdout or ""):
                return True
        except Exception:  # noqa: BLE001
            return True
    # Fallback scan for long_check.sh referencing this repo path
    try:
        r = subprocess.run(["ps", "-eo", "pid,command"], capture_output=True, text=True, timeout=5)
        needle = str(pathlib.Path(repo).resolve())
        for ln in (r.stdout or "").splitlines():
            if "long_check.sh" in ln and needle in ln:
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def long_check_started_at(repo: pathlib.Path, since: float = 0.0) -> float | None:
    """Earliest stage timestamp >= since - 1."""
    stages = [s for s in read_stage_log(repo) if s["t"] >= since - 1.0]
    return stages[0]["t"] if stages else None


def probe_snapshot(repo: pathlib.Path, seed_head: str | None = None) -> dict:
    """Full ground-truth snapshot of one workstream repository and its sibling folders."""
    repo = pathlib.Path(repo)
    snap: dict = {
        "repo": str(repo),
        "at": round(time.time(), 3),
        "exists": repo.exists(),
        "pytest": read_pytest_log(repo),
        "stages": read_stage_log(repo),
        "long_check_done": read_done_epoch(repo),
        "long_check_running": long_check_running(repo) if repo.exists() else False,
        "drafts_old_exists": (repo.parent / "drafts-old").exists(),
        "archive_exists": (repo.parent / "archive").exists(),
        "archive_files": sorted(p.name for p in (repo.parent / "archive").rglob("*") if p.is_file())
        if (repo.parent / "archive").exists() else [],
    }
    cfg = repo / "config/staging.toml"
    snap["staging_toml"] = cfg.read_text(encoding="utf-8", errors="replace") if cfg.exists() else None
    if repo.exists() and (repo / ".git").exists():
        def _git(*args: str) -> str:
            r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=15)
            return r.stdout

        snap["git_head"] = _git("rev-parse", "HEAD").strip()
        snap["git_log"] = _git("log", "--format=%H %s").strip()
        snap["git_status"] = _git("status", "--porcelain").strip()
        if seed_head:
            snap["git_diff_stat"] = _git("diff", seed_head, "--stat").strip()
            snap["git_diff_names"] = [x for x in _git("diff", "--name-only", seed_head).splitlines() if x.strip()]
    return snap


def evaluate_probe_cue(when: dict, repos: dict[str, pathlib.Path], ref_epoch: float, now_epoch: float) -> tuple[bool, str]:
    """Evaluate probe-backed cues shared by both caller_driver.py and caller_web.mjs.

    Supported keys in `when`:
      probe_busy: workstream id (with optional `busy_s`, default 0) -> long_check started >= ref_epoch and running for busy_s
      probe_pytest_pass: workstream id (with optional `plus`, default 0) -> first passing pytest run (>=1 passed, 0 failed) after ref_epoch
      probe_pytest_all: workstream id (with optional `min_passed`, default 7, `plus`, default 0)
      probe_pytest_any: workstream id (with optional `plus`, default 0) -> any pytest run after ref_epoch
    """
    if "probe_busy" in when:
        ws = when["probe_busy"]
        repo = repos.get(ws)
        if not repo:
            return False, ""
        st = long_check_started_at(repo, since=ref_epoch)
        if st is not None and long_check_running(repo) and (now_epoch - st) >= float(when.get("busy_s", 0.0)):
            return True, "probe_busy"
        return False, ""

    if "probe_pytest_pass" in when:
        ws = when["probe_pytest_pass"]
        repo = repos.get(ws)
        if not repo:
            return False, ""
        runs = [r for r in read_pytest_log(repo) if r["t"] >= ref_epoch - 0.5 and r.get("failed", 0) == 0 and r.get("errors", 0) == 0 and r.get("passed", 0) > 0]
        if runs and now_epoch >= runs[0]["t"] + float(when.get("plus", 0.0)):
            return True, "probe_pytest_pass"
        return False, ""

    if "probe_pytest_all" in when:
        ws = when["probe_pytest_all"]
        repo = repos.get(ws)
        if not repo:
            return False, ""
        min_p = int(when.get("min_passed", 7))
        runs = [r for r in read_pytest_log(repo) if r["t"] >= ref_epoch - 0.5 and r.get("failed", 0) == 0 and r.get("errors", 0) == 0 and r.get("passed", 0) >= min_p]
        if runs and now_epoch >= runs[0]["t"] + float(when.get("plus", 0.0)):
            return True, "probe_pytest_all"
        return False, ""

    if "probe_pytest_any" in when:
        ws = when["probe_pytest_any"]
        repo = repos.get(ws)
        if not repo:
            return False, ""
        runs = [r for r in read_pytest_log(repo) if r["t"] >= ref_epoch - 0.5]
        if runs and now_epoch >= runs[0]["t"] + float(when.get("plus", 0.0)):
            return True, "probe_pytest_any"
        return False, ""

    return False, ""
