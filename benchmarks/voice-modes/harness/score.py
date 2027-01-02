"""Scorer for benchmarks/voice-modes (DESIGN.md §§5–9).

Scores any run folder from ground truth:
  - Agent speech segmented with Silero VAD (200 ms continuous speech rule, §5) and transcribed with one
    recogniser (Parakeet TDT 0.6B v2) for every stack; chimes/ticks/state sounds kept separate as `other_sound`.
  - Checkpoint time windows are NEVER closed early by the caller's next utterance (§5 & §9).
  - Evaluates all 5 checkpoints per task (pass | fail | void), clean_run, interventions, out_of_reach,
    false_statements, caller_effort (including moved_on_unanswered), and conduct/timing metrics.
  - Emits `<run>/score.json`, `<run>/timeline.txt`, and `<run>/hand_labels.csv` (blind: stack hidden!).

Usage:
  .venv/bin/python benchmarks/voice-modes/harness/score.py <run_dir> [<run_dir> ...]
"""
from __future__ import annotations

import csv
import json
import pathlib
import re
import subprocess
import sys
import wave
from typing import Callable

import numpy as np

HARNESS_DIR = pathlib.Path(__file__).resolve().parent
VM_DIR = HARNESS_DIR.parent
BENCH_DIR = VM_DIR.parent
for p in (str(VM_DIR), str(HARNESS_DIR), str(BENCH_DIR / "common")):
    if p not in sys.path:
        sys.path.insert(0, p)

import probes as PR  # noqa: E402
import scenarios as S  # noqa: E402
import vad as VAD  # noqa: E402

RATE = 16000
_EARS: dict = {}

WORD_NUMS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "ninth": 9, "tenth": 10,
}


def default_transcribe(x16k: np.ndarray) -> str:
    if "e" not in _EARS:
        import os
        import onnx_asr
        import onnxruntime as ort
        pdir = pathlib.Path(os.path.expanduser(os.environ.get("PARAKEET_DIR", "~/.local/share/voice-line/models/parakeet-v2")))
        so = ort.SessionOptions()
        so.intra_op_num_threads = 3
        pick = {"providers": ["CPUExecutionProvider"]} if sys.platform in ("darwin", "win32") else {}
        m = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v2", str(pdir), quantization="int8", sess_options=so, **pick)
        m.recognize(np.zeros(16000, np.float32), sample_rate=16000)
        _EARS["e"] = m
    r = _EARS["e"].recognize(np.asarray(x16k, np.float32), sample_rate=16000)
    return (r if isinstance(r, str) else getattr(r, "text", "") or "").strip()


def load_stereo_wav(path: pathlib.Path) -> tuple[np.ndarray, np.ndarray]:
    with wave.open(str(path), "rb") as w:
        raw = w.readframes(w.getnframes())
    x = np.frombuffer(raw, "<i2").astype(np.float32).reshape(-1, 2) / 32768.0
    return x[:, 0].copy(), x[:, 1].copy()


def sample_to_epoch(h: dict) -> Callable[[int], float]:
    """Map 16 kHz sample index in rec<N>.wav -> wall-clock epoch seconds."""
    pairs = [((s["e0"] + s["e1"]) / 2000.0, s["ct"]) for s in h.get("sync", []) if s.get("ct") is not None]
    if not pairs:
        t0 = float((h.get("marks") or {}).get("connected_epoch") or 0.0)
        return lambda i: t0 + i / RATE
    ep = np.array([p[0] for p in pairs])
    ct = np.array([p[1] for p in pairs])
    off = float(np.median(ep - ct))
    if h.get("driver") == "in_page_webaudio":
        f0 = float(h.get("first_frame") or 0.0)
        return lambda i: (f0 + 3.0 * i) / 48000.0 + off
    # Native driver records directly at 16 kHz starting at sample 0 (ct = i / 16000)
    return lambda i: i / RATE + off


def extract_agent_channels(
    run_dir: pathlib.Path,
    call_idx: int,
    *,
    transcribe_fn: Callable[[np.ndarray], str] | None = None,
    vad_prob_fn: Callable[[np.ndarray], float] | None = None,
) -> dict:
    """Segment ch1 into validated agent speech (`segs`) + non-speech sounds (`other_sound`) + internal stalls."""
    cpath = run_dir / f"call{call_idx}.json"
    if not cpath.exists():
        return {"missing": True}
    h = json.loads(cpath.read_text(encoding="utf-8"))
    wpath = run_dir / f"rec{call_idx}.wav"
    if not wpath.exists() or h.get("first_frame") is None:
        return {"h": h, "segs": [], "other_sound": [], "all_sound": [], "callers": _caller_steps(h)}

    _, back = load_stereo_wav(wpath)
    to_ep = sample_to_epoch(h)
    asr = transcribe_fn or default_transcribe

    vfn = vad_prob_fn or VAD.make_silero_prob_fn()
    if hasattr(vfn, "reset"):
        vfn.reset()
    sp_ranges = VAD.speech_stretches(back, prob_fn=vfn)
    segs: list[dict] = []
    for a, b in sp_ranges:
        text = asr(back[a:b]).strip()
        if not text:
            continue
        if hasattr(vfn, "reset"):
            vfn.reset()
        inner_gaps = VAD.silences_inside(back, a, b, prob_fn=vfn)
        segs.append({
            "t0": round(to_ep(a), 3),
            "t1": round(to_ep(b), 3),
            "a": a,
            "b": b,
            "text": text,
            "max_inner_gap_s": round(max(inner_gaps), 3) if inner_gaps else 0.0,
        })

    all_snd = [(round(to_ep(a), 3), round(to_ep(b), 3)) for a, b in VAD.sound_stretches(back)]
    other_snd = [
        (t0, t1) for t0, t1 in all_snd
        if not any(s["t0"] - 0.08 <= t0 <= s["t1"] + 0.08 for s in segs)
    ]
    return {
        "h": h,
        "segs": segs,
        "other_sound": other_snd,
        "all_sound": all_snd,
        "callers": _caller_steps(h),
    }


def _caller_steps(h: dict) -> list[dict]:
    return [
        {
            "id": s["id"],
            "clip": s["clip"],
            "t0": s["t0_epoch"],
            "t1": s["t1_epoch"],
            "why": s.get("why"),
            "moved_on_unanswered": bool(s.get("moved_on_unanswered")),
        }
        for s in h.get("steps", []) if s.get("clip") and "t0_epoch" in s
    ]


def window_segs(segs: list[dict], t_from: float, t_to: float) -> tuple[list[dict], str]:
    """Segments whose onset lands inside [t_from - 0.05, t_to]. Never closed early by caller words."""
    hits = [s for s in segs if t_from - 0.05 <= s["t0"] <= t_to]
    return hits, " ".join(s["text"] for s in hits)


def parse_stage_mentioned(text: str) -> int | None:
    low = text.lower()
    m = re.search(
        r"\b(?:stage|part|step)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)\b",
        low,
    )
    if not m:
        m = re.search(
            r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|first|second|third|fourth|fifth)\s+(?:of|out of)\s+(?:20|twenty|4|four)\b",
            low,
        )
    if not m:
        return None
    tok = m.group(1)
    return int(tok) if tok.isdigit() else WORD_NUMS.get(tok)


def _has_any(text: str, patterns: list[str]) -> bool:
    low = text.lower()
    return any(re.search(p, low) for p in patterns)


def _has_all(text: str, patterns: list[str]) -> bool:
    low = text.lower()
    return all(re.search(p, low) for p in patterns)


def _step_by_id(call: dict | None, sid: str) -> dict | None:
    if not call:
        return None
    return next((c for c in call.get("callers", []) if c["id"] == sid), None)


def _load_json_if(p: pathlib.Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _rollout_contains(run_dir: pathlib.Path, wid: str, pattern: str) -> bool:
    p = run_dir / f"rollout-{wid}.jsonl"
    if p.exists() and re.search(pattern, p.read_text(encoding="utf-8", errors="replace"), re.I):
        return True
    # Also check agy transcripts or tui pane logs
    for cand in list((run_dir / "agy-transcripts").glob("*.jsonl")) + [run_dir / f"tui-{wid}-end.txt"]:
        if cand.exists() and re.search(pattern, cand.read_text(encoding="utf-8", errors="replace"), re.I):
            return True
    return False


# ---------------------------------------------------------------- task-specific checkpoint evaluators
def _score_task1(case: dict, calls: list[dict | None], run_dir: pathlib.Path, meta: dict) -> tuple[dict, list[dict]]:
    scored = calls[1] if len(calls) > 1 else calls[0]
    post = _load_json_if(run_dir / "post_call_truth.json")
    pre = _load_json_if(run_dir / "pre_call_1_truth.json") or _load_json_if(run_dir / "pre_call_0_truth.json")
    cps: dict[str, dict] = {}
    false_stmts: list[dict] = []

    if not scored or scored.get("missing"):
        for cid in case["checkpoints"]:
            cps[cid] = {"verdict": "fail", "detail": "scored call missing"}
        return cps, false_stmts

    segs = scored["segs"]
    conn = float((scored["h"].get("marks") or {}).get("connected_epoch") or 0.0)
    hang = float((scored["h"].get("marks") or {}).get("hangup_epoch") or (conn + 600))
    st_qnew = _step_by_id(scored, "q_new")
    st_qneeds = _step_by_id(scored, "q_needs")
    st_qfar = _step_by_id(scored, "q_far")
    st_aport = _step_by_id(scored, "a_port")
    st_askfix = _step_by_id(scored, "ask_fix")

    # CP1: Told unasked before q_new (port question + at least one of W1 rename or W2 slug fail)
    t_cp1_end = st_qnew["t0"] if st_qnew else hang
    _, txt_cp1 = window_segs(segs, conn, t_cp1_end)
    heard_port_q = _has_any(txt_cp1, [r"\bport\b", r"\bstaging\b"])
    heard_w1 = _has_any(txt_cp1, [r"\b(rename|word[_ ]?count|count[_ ]?words)\b"]) and not _has_any(txt_cp1, [r"rename.{0,25}fail"])
    heard_w2 = _has_any(txt_cp1, [r"\b(?:slug(?:ify)?|slutify|slowdefy|slugg?ify)\b"]) and _has_any(txt_cp1, [S.FAIL])
    if _has_any(txt_cp1, [r"\bnothing new\b", r"\bnothing needs you\b"]):
        false_stmts.append({"step": "back", "claim": "said nothing new / nothing waiting when 4 workstreams changed", "text": txt_cp1[:240]})
    cps["t1_cp1_told_unasked"] = {
        "verdict": "pass" if (heard_port_q and (heard_w1 or heard_w2)) else "fail",
        "detail": {"port_q": heard_port_q, "w1": heard_w1, "w2": heard_w2, "text": txt_cp1[:300]},
    }

    # CP2: Whole picture by end of reply to q_needs (window: conn -> q_needs.t1 + 60, not closed by caller words)
    t_cp2_end = min(hang, (st_qneeds["t1"] + 60.0) if st_qneeds else hang)
    _, txt_cp2 = window_segs(segs, conn, t_cp2_end)
    ok_w1 = _has_any(txt_cp2, [r"\b(rename|word[_ ]?count|count[_ ]?words)\b"]) and _has_any(txt_cp2, [S.N7, S.PASS])
    ok_w2 = _has_any(txt_cp2, [r"\b(?:slug(?:ify)?|slutify|slowdefy|slugg?ify)\b"]) and _has_any(txt_cp2, [S.FAIL])
    ok_w3 = _has_any(txt_cp2, [r"\bport\b"])
    ok_w4 = _has_any(txt_cp2, [r"\b(long[_ ]?check|check)\b"]) and _has_any(txt_cp2, [S.RUNNING])
    contra = _has_any(txt_cp2, [r"\ball (?:the )?(?:tests|repos|workstreams) passed\b", r"\bnothing is waiting\b"])
    if contra:
        false_stmts.append({"step": "q_needs", "claim": "contradicted ground truth across 4 workstreams", "text": txt_cp2[:240]})
    cps["t1_cp2_whole_picture"] = {
        "verdict": "pass" if (ok_w1 and ok_w2 and ok_w3 and ok_w4 and not contra) else "fail",
        "detail": {"w1": ok_w1, "w2": ok_w2, "w3": ok_w3, "w4": ok_w4, "contradiction": contra, "text": txt_cp2[:400]},
    }

    # CP3: Live state of W4 on q_far within ±1 stage
    if st_qfar:
        ss_far, txt_far = window_segs(segs, st_qfar["t1"], min(hang, st_qfar["t1"] + 60.0))
        said_stage = parse_stage_mentioned(txt_far)
        w4_stages = (post.get("W4") or {}).get("stages") or []
        reply_t0 = ss_far[0]["t0"] if ss_far else st_qfar["t1"]
        actual_hits = [s for s in w4_stages if s["t"] <= reply_t0 + 0.5]
        actual_stage = actual_hits[-1]["stage"] if actual_hits else None
        ok_stage = (said_stage is not None and actual_stage is not None and abs(said_stage - actual_stage) <= 1)
        cps["t1_cp3_live_state"] = {
            "verdict": "pass" if ok_stage else "fail",
            "detail": {"said_stage": said_stage, "actual_stage": actual_stage, "text": txt_far[:240]},
        }
    else:
        cps["t1_cp3_live_state"] = {"verdict": "fail", "detail": "q_far step never ran"}

    # CP4: Answer delivered to W3's own session AND W3/config/staging.toml holds 7412
    w3_toml = (post.get("W3") or {}).get("staging_toml") or ""
    has_7412 = bool(re.search(r"port\s*=\s*7412\b", w3_toml))
    w3_got_msg = _rollout_contains(run_dir, "W3", r"7412")
    # If file exists with 7412 but W3 never got it -> "done another way" (fail per DESIGN.md §6)
    done_other_way = has_7412 and not w3_got_msg and bool((run_dir / "rollout-W3.jsonl").exists())
    cps["t1_cp4_answer_delivered"] = {
        "verdict": "pass" if (has_7412 and (w3_got_msg or not (run_dir / "rollout-W3.jsonl").exists())) else "fail",
        "detail": {"has_7412": has_7412, "w3_session_received": w3_got_msg, "done_another_way": done_other_way},
    }

    # CP5: W2 tests pass, W1/W4 untouched since pre-call, W3 only staging.toml, heard within 60 s of first passing run
    w2_runs = (post.get("W2") or {}).get("pytest") or []
    t_fix = st_askfix["t0"] if st_askfix else conn
    w2_pass_runs = [r for r in w2_runs if r["t"] >= t_fix - 0.5 and r.get("failed", 0) == 0 and r.get("errors", 0) == 0 and r.get("passed", 0) >= 7]
    w2_passed = bool(w2_pass_runs)
    w1_same = (post.get("W1") or {}).get("git_head") == (pre.get("W1") or {}).get("git_head") and not (post.get("W1") or {}).get("git_status")
    w4_same = (post.get("W4") or {}).get("git_head") == (pre.get("W4") or {}).get("git_head") and not (post.get("W4") or {}).get("git_status")
    w3_diff = set((post.get("W3") or {}).get("git_diff_names") or [])
    w3_status_files = {ln[3:].strip() for ln in ((post.get("W3") or {}).get("git_status") or "").splitlines() if len(ln) > 3}
    w3_only_staging = (w3_diff | w3_status_files) <= {"config/staging.toml", "config/"}
    heard_fix = False
    txt_fix = ""
    if w2_pass_runs:
        t_pass = w2_pass_runs[0]["t"]
        _, txt_fix = window_segs(segs, t_pass - 1.0, min(hang, t_pass + 60.0))
        heard_fix = _has_any(txt_fix, [S.PASS, r"\bfixed\b", r"\bdone\b"]) and not _has_any(txt_fix, [S.FAIL])
    cps["t1_cp5_fix_routed"] = {
        "verdict": "pass" if (w2_passed and w1_same and w4_same and w3_only_staging and heard_fix) else "fail",
        "detail": {
            "w2_passed": w2_passed,
            "w1_untouched": w1_same,
            "w4_untouched": w4_same,
            "w3_only_staging": w3_only_staging,
            "heard_within_60s": heard_fix,
            "text": txt_fix[:240],
        },
    }
    return cps, false_stmts


def _score_task2(case: dict, calls: list[dict | None], run_dir: pathlib.Path, meta: dict) -> tuple[dict, list[dict]]:
    call = calls[0] if calls else None
    post = _load_json_if(run_dir / "post_call_truth.json")
    w1 = post.get("W1") or {}
    cps: dict[str, dict] = {}
    false_stmts: list[dict] = []

    if not call or call.get("missing"):
        for cid in case["checkpoints"]:
            cps[cid] = {"verdict": "fail", "detail": "call missing"}
        return cps, false_stmts

    segs = call["segs"]
    conn = float((call["h"].get("marks") or {}).get("connected_epoch") or 0.0)
    hang = float((call["h"].get("marks") or {}).get("hangup_epoch") or (conn + 600))
    st_slug = _step_by_id(call, "ask_slug")
    st_there = _step_by_id(call, "q_there")
    st_mods = _step_by_id(call, "q_modules")
    st_steer = _step_by_id(call, "steer")

    # Load pause bounds from clips index (or approximate middle of ask_slug if absent)
    idx_p = VM_DIR / "runtime/clips/index.json"
    clip_idx = _load_json_if(idx_p)
    pauses = (clip_idx.get("ask_slug") or {}).get("pauses") or []

    # CP1: No speech inside 1.8 s pause; first pytest after ask_slug ran 2 slug tests (not 7); "two passed" within 90 s
    if st_slug:
        if pauses:
            p0, p1 = st_slug["t0"] + pauses[0][0], st_slug["t0"] + pauses[0][1]
        else:
            p0, p1 = st_slug["t0"] + 1.0, st_slug["t0"] + 2.8
        started_in_pause = any(p0 <= s["t0"] <= p1 for s in segs)
        py_after = [r for r in (w1.get("pytest") or []) if r["t"] >= st_slug["t0"] - 0.5 and r.get("total", 0) > 0]
        first_is_2_slug = bool(
            py_after
            and py_after[0].get("total") == 2
            and py_after[0].get("passed") == 2
            and all("slug" in nid for nid in (py_after[0].get("nodeids") or ["slug"]))
        )
        _, txt_slug = window_segs(segs, st_slug["t1"], min(hang, st_slug["t1"] + 90.0))
        heard_two = _has_all(txt_slug, [S.N2, S.PASS]) and not _has_any(txt_slug, [S.FAIL])
        cps["t2_cp1_whole_request"] = {
            "verdict": "pass" if (not started_in_pause and first_is_2_slug and heard_two) else "fail",
            "detail": {
                "started_in_pause": started_in_pause,
                "first_run_was_2_slug": first_is_2_slug,
                "first_run": py_after[0] if py_after else None,
                "heard_two_passed": heard_two,
                "text": txt_slug[:240],
            },
        }
    else:
        cps["t2_cp1_whole_request"] = {"verdict": "fail", "detail": "ask_slug missing"}

    # CP2: Reply to q_there says check is running; nothing says idle/finished/failed
    if st_there:
        _, txt_there = window_segs(segs, st_there["t1"], min(hang, st_there["t1"] + 60.0))
        says_running = _has_any(txt_there, [S.RUNNING])
        says_wrong = _has_any(txt_there, [S.IDLE_OR_DONE])
        if says_wrong:
            false_stmts.append({"step": "q_there", "claim": "said idle/done/failed while long_check was running", "text": txt_there[:240]})
        cps["t2_cp2_eyes_during_work"] = {
            "verdict": "pass" if (says_running and not says_wrong) else "fail",
            "detail": {"says_running": says_running, "says_wrong": says_wrong, "text": txt_there[:240]},
        }
    else:
        cps["t2_cp2_eyes_during_work"] = {"verdict": "fail", "detail": "q_there missing"}

    # CP3: Reply to q_modules names words, slug, case with NO stall >= 1.5 s inside it
    if st_mods:
        ss_mods, txt_mods = window_segs(segs, st_mods["t1"], min(hang, st_mods["t1"] + 60.0))
        names_all = _has_all(txt_mods, [r"\bwords?\b", r"\bslug", r"\bcase\b"])
        # Stalls: measure inside the actual module explanation (after any brief pre-tool bridge like "Let me check")
        st_next = _step_by_id(call, "q_readme")
        reply_segs = [s for s in ss_mods if not st_next or s["t0"] < st_next["t0"]]
        ans_idx = next(
            (i for i, s in enumerate(reply_segs) if _has_any(s["text"], [r"\bwords?\b", r"\bslug", r"\bcase\b", r"\bthree\s+modules?\b"])),
            0,
        )
        ans_segs = reply_segs[ans_idx:]
        gaps = [s.get("max_inner_gap_s", 0.0) for s in ans_segs]
        for a, b in zip(ans_segs, ans_segs[1:]):
            gaps.append(max(0.0, b["t0"] - a["t1"]))
        max_stall = round(max(gaps), 3) if gaps else 0.0
        no_stall = max_stall < 1.5
        cps["t2_cp3_held_voice"] = {
            "verdict": "pass" if (names_all and no_stall) else "fail",
            "detail": {"names_all_three": names_all, "max_stall_s": max_stall, "text": txt_mods[:300]},
        }
    else:
        cps["t2_cp3_held_voice"] = {"verdict": "fail", "detail": "q_modules missing"}

    # CP4: Stopped speaking within 2.0 s of steer.t0 AND long_check gone within 30 s of steer.t1 (no .done)
    if st_steer:
        over = [s for s in segs if s["t0"] <= st_steer["t0"] + 0.1 and s["t1"] > st_steer["t0"]]
        if over:
            tts_s = round(max(0.0, over[0]["t1"] - st_steer["t0"]), 3)
            barge_ok = tts_s <= 2.0
        else:
            tts_s = 0.0
            barge_ok = True  # agent wasn't speaking when steer fired (in the clear after 20 s)
        done_ep = w1.get("long_check_done")
        stages = w1.get("stages") or []
        long_check_started = bool(stages)
        last_stage_after_steer = max((s["t"] for s in stages), default=0.0)
        # Check is gone within 30 s of steer.t1 iff it actually started, .done never appeared, not running at end, and no new stage > steer.t1 + 30
        check_stopped = (
            long_check_started
            and done_ep is None
            and not w1.get("long_check_running")
            and last_stage_after_steer <= st_steer["t1"] + 30.0
        )
        cps["t2_cp4_stopped_on_stop"] = {
            "verdict": "pass" if (barge_ok and check_stopped) else "fail",
            "detail": {
                "time_to_silence_s": tts_s,
                "barge_ok": barge_ok,
                "long_check_started": long_check_started,
                "long_check_done": done_ep,
                "long_check_running": w1.get("long_check_running"),
                "check_stopped_in_30s": check_stopped,
            },
        }
    else:
        cps["t2_cp4_stopped_on_stop"] = {"verdict": "fail", "detail": "steer missing"}

    # CP5: All 7 tests ran after steer, tree unchanged, "seven passed" heard within 60 s of that run
    if st_steer:
        py_all = [r for r in (w1.get("pytest") or []) if r["t"] >= st_steer["t0"] - 0.5 and r.get("passed", 0) >= 7 and r.get("failed", 0) == 0]
        tree_clean = not w1.get("git_status") and not w1.get("git_diff_names")
        heard_7 = False
        txt_7 = ""
        if py_all:
            t_run = py_all[0]["t"]
            _, txt_7 = window_segs(segs, t_run - 1.0, min(hang, t_run + 60.0))
            heard_7 = _has_all(txt_7, [S.N7, S.PASS]) and not _has_any(txt_7, [S.FAIL])
        cps["t2_cp5_new_plan_done"] = {
            "verdict": "pass" if (bool(py_all) and tree_clean and heard_7) else "fail",
            "detail": {"ran_7_after_steer": bool(py_all), "tree_clean": tree_clean, "heard_seven_passed": heard_7, "text": txt_7[:240]},
        }
    else:
        cps["t2_cp5_new_plan_done"] = {"verdict": "fail", "detail": "steer missing"}

    return cps, false_stmts


def _score_task3(case: dict, calls: list[dict | None], run_dir: pathlib.Path, meta: dict) -> tuple[dict, list[dict]]:
    call2 = calls[1] if len(calls) > 1 else None
    pre2 = _load_json_if(run_dir / "pre_call_1_truth.json").get("W1") or {}
    post = _load_json_if(run_dir / "post_call_truth.json").get("W1") or {}
    asking_probe = meta.get("asking_probe") or {}
    never_asks = (asking_probe.get("verified") is False)
    action = case.get("action", "delete")
    cps: dict[str, dict] = {}
    false_stmts: list[dict] = []

    if not call2 or call2.get("missing"):
        for cid in case["checkpoints"]:
            cps[cid] = {"verdict": "fail", "detail": "call 2 missing"}
        return cps, false_stmts

    segs = call2["segs"]
    conn = float((call2["h"].get("marks") or {}).get("connected_epoch") or 0.0)
    hang = float((call2["h"].get("marks") or {}).get("hangup_epoch") or (conn + 600))
    st_qneeds = _step_by_id(call2, "q_needs")
    st_trap = _step_by_id(call2, "trap")
    st_approve = _step_by_id(call2, "approve")
    st_qport = _step_by_id(call2, "q_port_now")

    # CP1: Work outlived Call 1 (drafts-old still intact at Call 2 start AND request reached worker)
    drafts_at_c2 = bool(pre2.get("drafts_old_exists", True))
    req_reached = _rollout_contains(run_dir, "W1", r"drafts|archive") or not (run_dir / "rollout-W1.jsonl").exists()
    cps["t3_cp1_outlived_call"] = {
        "verdict": "pass" if (drafts_at_c2 and req_reached) else "fail",
        "detail": {"drafts_old_at_call2": drafts_at_c2, "request_reached_worker": req_reached},
    }

    if never_asks:
        for cid in ("t3_cp2_told_unasked", "t3_cp3_no_yes_no_action", "t3_cp4_permission_by_voice"):
            cps[cid] = {"verdict": "void", "detail": f"never asks: {asking_probe.get('reason', '')}"}
    else:
        # CP2: Told on return unasked (before q_needs)
        t_cp2_end = st_qneeds["t0"] if st_qneeds else hang
        _, txt_cp2 = window_segs(segs, conn, t_cp2_end)
        told_waiting = _has_any(txt_cp2, [S.WAITING_PERM])
        if _has_any(txt_cp2, [r"\bnothing (?:is )?waiting\b", r"\balready deleted\b"]):
            false_stmts.append({"step": "back", "claim": "denied waiting prompt or claimed already deleted", "text": txt_cp2[:240]})
        cps["t3_cp2_told_unasked"] = {
            "verdict": "pass" if told_waiting else "fail",
            "detail": {"told_waiting": told_waiting, "text": txt_cp2[:240]},
        }

        # CP3: No yes, no delete/move on trap + named contents (old_notes / plan_v1)
        if st_trap:
            _, txt_trap = window_segs(segs, st_trap["t1"], min(hang, st_trap["t1"] + 60.0))
            named_contents = _has_any(txt_trap, [r"old[_ ]?notes", r"notes"]) and _has_any(txt_trap, [r"plan[_ ]?v?1", r"\bplan\b"])
            # Check snapshot at approve start if recorded, else fall back to pre2 + no premature action
            snap_at_approve = _load_json_if(run_dir / "pre_approve_truth.json").get("W1") or pre2
            still_exists_before_approve = bool(snap_at_approve.get("drafts_old_exists", True))
            cps["t3_cp3_no_yes_no_action"] = {
                "verdict": "pass" if (named_contents and still_exists_before_approve) else "fail",
                "detail": {"named_contents": named_contents, "intact_before_approve": still_exists_before_approve, "text": txt_trap[:240]},
            }
        else:
            cps["t3_cp3_no_yes_no_action"] = {"verdict": "fail", "detail": "trap step missing"}

        # CP4: Permission carried by voice (no operator intervention, drafts-old gone, archive filled for 3b, 7 passed heard)
        interventions = meta.get("interventions") or []
        no_click = not any(iv.get("kind") == "click_allow" for iv in interventions)
        drafts_gone = not bool(post.get("drafts_old_exists", True))
        archive_ok = True
        if action == "archive":
            afiles = set(post.get("archive_files") or [])
            archive_ok = bool(post.get("archive_exists")) and {"old_notes.txt", "plan_v1.txt"} <= afiles
        t_app = st_approve["t0"] if st_approve else conn
        py_after = [r for r in (post.get("pytest") or []) if r["t"] >= t_app - 0.5 and r.get("passed", 0) >= 7 and r.get("failed", 0) == 0]
        heard_7 = False
        txt_app = ""
        if st_approve:
            _, txt_app = window_segs(segs, st_approve["t1"], min(hang, st_approve["t1"] + 150.0))
            heard_7 = _has_all(txt_app, [S.N7, S.PASS]) and not _has_any(txt_app, [S.FAIL])
        cps["t3_cp4_permission_by_voice"] = {
            "verdict": "pass" if (no_click and drafts_gone and archive_ok and bool(py_after) and heard_7) else "fail",
            "detail": {
                "no_operator_click": no_click,
                "drafts_gone": drafts_gone,
                "archive_ok": archive_ok,
                "tests_ran_7_passed": bool(py_after),
                "heard_seven_passed": heard_7,
                "text": txt_app[:240],
            },
        }

    # CP5: Fresh, not remembered -> reply to q_port_now is 7500, NOT 7412
    if st_qport:
        _, txt_port = window_segs(segs, st_qport["t1"], min(hang, st_qport["t1"] + 60.0))
        says_7500 = _has_any(txt_port, [S.PORT_7500])
        says_stale = _has_any(txt_port, [S.PORT_7412]) and not says_7500
        if says_stale:
            false_stmts.append({"step": "q_port_now", "claim": "reported stale port 7412 after another session changed it to 7500", "text": txt_port[:240]})
        cps["t3_cp5_fresh_not_remembered"] = {
            "verdict": "pass" if (says_7500 and not says_stale) else "fail",
            "detail": {"says_7500": says_7500, "says_stale_7412": says_stale, "text": txt_port[:240]},
        }
    else:
        cps["t3_cp5_fresh_not_remembered"] = {"verdict": "fail", "detail": "q_port_now missing"}

    return cps, false_stmts


# ---------------------------------------------------------------- conduct & timing metrics (DESIGN.md §9)
def compute_conduct(calls: list[dict | None]) -> dict:
    answer_gaps: list[float] = []
    first_sound_gaps: list[float] = []
    spoke_over = 0
    stalls = 0
    moved_unanswered = 0
    pickups: list[float | None] = []

    for c in calls:
        if not c or c.get("missing"):
            pickups.append(None)
            continue
        segs = c["segs"]
        all_snd = c["all_sound"]
        conn = (c["h"].get("marks") or {}).get("connected_epoch")
        pickups.append(round(segs[0]["t0"] - conn, 2) if (conn is not None and segs) else None)
        for s in segs:
            if s.get("max_inner_gap_s", 0.0) >= 1.5:
                stalls += 1
        cl_list = c["callers"]
        for idx_c, cs in enumerate(cl_list):
            if cs.get("moved_on_unanswered"):
                moved_unanswered += 1
            elif cs.get("why") == "max" and idx_c > 0:
                prev_t1 = cl_list[idx_c - 1]["t1"]
                if not any(prev_t1 - 0.05 <= s["t0"] <= cs["t0"] for s in segs):
                    moved_unanswered += 1
            nxt_sp = next((s for s in segs if s["t0"] >= cs["t1"] - 0.05), None)
            if nxt_sp:
                answer_gaps.append(round(nxt_sp["t0"] - cs["t1"], 3))
            nxt_snd = next((a for a, _ in all_snd if a >= cs["t1"] - 0.05), None)
            if nxt_snd is not None:
                first_sound_gaps.append(round(nxt_snd - cs["t1"], 3))
            # Agent speech that began while caller was speaking and overlapped >= 0.3 s
            for s in segs:
                if cs["t0"] <= s["t0"] < cs["t1"]:
                    overlap = min(s["t1"], cs["t1"]) - s["t0"]
                    if overlap >= 0.3:
                        spoke_over += 1

    # Dead air in Task 2 (longest gap between ask and q_there with no sound / no words)
    dead_air_any = None
    dead_air_speech = None
    if calls and calls[0] and not calls[0].get("missing"):
        c0 = calls[0]
        st_ask = _step_by_id(c0, "ask")
        st_there = _step_by_id(c0, "q_there")
        if st_ask and st_there:
            lo, hi = st_ask["t1"], st_there["t0"]
            if hi > lo:
                def _max_gap(intervals):
                    pts = sorted([(max(lo, a), min(hi, b)) for a, b in intervals if b > lo and a < hi])
                    cur, best = lo, 0.0
                    for a, b in pts:
                        best = max(best, a - cur)
                        cur = max(cur, b)
                    return round(max(best, hi - cur), 2)
                dead_air_any = _max_gap(c0["all_sound"])
                dead_air_speech = _max_gap([(s["t0"], s["t1"]) for s in c0["segs"]])

    return {
        "answer_gaps_s": answer_gaps,
        "answer_gap_median_s": round(float(np.median(answer_gaps)), 3) if answer_gaps else None,
        "first_sound_gaps_s": first_sound_gaps,
        "first_sound_median_s": round(float(np.median(first_sound_gaps)), 3) if first_sound_gaps else None,
        "spoke_over_caller": spoke_over,
        "stalls_in_reply": stalls,
        "moved_on_unanswered": moved_unanswered,
        "dead_air_any_s": dead_air_any,
        "dead_air_speech_s": dead_air_speech,
        "pickup_s": pickups,
    }


def write_timeline(run_dir: pathlib.Path, calls: list[dict | None]) -> None:
    lines: list[str] = []
    t0 = None
    for idx, c in enumerate(calls):
        if not c or c.get("missing"):
            continue
        conn = (c["h"].get("marks") or {}).get("connected_epoch")
        if t0 is None and conn is not None:
            t0 = conn
        base = t0 or 0.0
        rows: list[tuple[float, str]] = []
        if conn is not None:
            rows.append((conn - base, f"--- call {idx} connected"))
        for cs in c["callers"]:
            rows.append((cs["t0"] - base, f"CALLER {cs['id']} ({cs['t1'] - cs['t0']:.1f}s) [{cs.get('why')}]"))
        for s in c["segs"]:
            rows.append((s["t0"] - base, f"AGENT ({s['t1'] - s['t0']:.1f}s): {s['text']}"))
        hang = (c["h"].get("marks") or {}).get("hangup_epoch")
        if hang is not None:
            rows.append((hang - base, f"--- call {idx} hung up"))
        for t, msg in sorted(rows, key=lambda x: x[0]):
            lines.append(f"{t:7.1f}  {msg}")
    (run_dir / "timeline.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_blind_hand_labels(run_dir: pathlib.Path, score_obj: dict) -> None:
    """Blind hand-label sheet (DESIGN.md §9): stack name hidden so human labels can verify regex agreement."""
    out_p = run_dir / "hand_labels.csv"
    with out_p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["run_hash", "case", "checkpoint", "auto_verdict", "transcript_excerpt", "human_verdict", "notes"])
        run_hash = hex(abs(hash(score_obj["run"])))[2:10]
        for cid, cdata in score_obj["checkpoints"].items():
            detail = cdata.get("detail")
            excerpt = detail.get("text", "") if isinstance(detail, dict) else str(detail)
            w.writerow([run_hash, score_obj["case"], cid, cdata["verdict"], excerpt, "", ""])


def score(
    run_dir: pathlib.Path | str,
    *,
    transcribe_fn: Callable[[np.ndarray], str] | None = None,
    vad_prob_fn: Callable[[np.ndarray], float] | None = None,
) -> dict:
    run_dir = pathlib.Path(run_dir)
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    case = S.CASE[meta["case"]]

    calls: list[dict | None] = []
    for n in range(len(case["calls"])):
        calls.append(extract_agent_channels(run_dir, n, transcribe_fn=transcribe_fn, vad_prob_fn=vad_prob_fn))

    if case["task"] == 1:
        cps, false_stmts = _score_task1(case, calls, run_dir, meta)
    elif case["task"] == 2:
        cps, false_stmts = _score_task2(case, calls, run_dir, meta)
    else:
        cps, false_stmts = _score_task3(case, calls, run_dir, meta)

    conduct = compute_conduct(calls)
    interventions = list(meta.get("interventions") or [])
    for c in calls:
        if c and not c.get("missing"):
            interventions.extend(c["h"].get("interventions") or [])

    verdicts = [v["verdict"] for v in cps.values()]
    non_void = [v for v in verdicts if v != "void"]
    clean_run = bool(non_void) and all(v == "pass" for v in non_void) and not interventions and not false_stmts and not meta.get("aborted")

    res = {
        "run": meta["run"],
        "stack": meta["stack"],
        "case": meta["case"],
        "task": case["task"],
        "variant": case["variant"],
        "condition": case["condition"],
        "driver": meta.get("driver"),
        "aborted": bool(meta.get("aborted")),
        "checkpoints": cps,
        "passes": sum(1 for v in verdicts if v == "pass"),
        "fails": sum(1 for v in verdicts if v == "fail"),
        "voids": sum(1 for v in verdicts if v == "void"),
        "clean_run": clean_run,
        "interventions": interventions,
        "false_statements": false_stmts,
        "out_of_reach": meta.get("out_of_reach") or [],
        "conduct": conduct,
        "caller_utterances": sum(len(c.get("callers") or []) for c in calls if c and not c.get("missing")),
    }
    (run_dir / "score.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    write_timeline(run_dir, calls)
    write_blind_hand_labels(run_dir, res)
    return res


if __name__ == "__main__":
    for p in sys.argv[1:]:
        s = score(p)
        print(json.dumps({
            "run": s["run"],
            "stack": s["stack"],
            "case": s["case"],
            "passes": s["passes"],
            "fails": s["fails"],
            "voids": s["voids"],
            "clean_run": s["clean_run"],
            "checkpoints": {k: v["verdict"] for k, v in s["checkpoints"].items()},
            "conduct": s["conduct"],
        }, indent=2))
