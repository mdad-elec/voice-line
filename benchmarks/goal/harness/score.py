"""Score one goal run from ground truth: the scratch repository, the working session's own record (its Codex rollout),
and the call audio (agent channel cut into stretches by the first comparison's rule and transcribed by the one
recogniser, Parakeet TDT 0.6B v2, the same for every stack). No LLM judge: every answer is checked by fixed patterns
per case (scenarios.py), and the checker is compared with hand labels separately (label_sample.py).

    venvs/lk/bin/python goal/harness/score.py <run dir> [...]      -> <run dir>/score.json
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import subprocess
import sys
import wave

import numpy as np

G = pathlib.Path(__file__).resolve().parents[1]
VC = G.parent
sys.path.insert(0, str(G))
sys.path.insert(0, str(G / "common"))
sys.path.insert(0, str(VC / "common"))
import scenarios as S  # noqa: E402
import session_door as door  # noqa: E402

RATE = 16000
FR = 160                 # 10 ms frames
ON_DB = -50.0            # sound = above -50 dBFS (the first comparison's analyser rule)
MERGE_S = 0.7            # a silence of 0.7 s or more ends a stretch of sound
_EARS = {}


def ears():
    if "e" not in _EARS:
        import speech
        _EARS["e"] = speech.Ears().load()
    return _EARS["e"]


# ---------------------------------------------------------------- audio
def load(path):
    with wave.open(str(path)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32).reshape(-1, 2) / 32768
    return x[:, 0], x[:, 1]


def stretches(x):
    n = len(x) // FR
    if n == 0:
        return []
    e = 10 * np.log10(np.mean(x[:n * FR].reshape(n, FR) ** 2, axis=1) + 1e-12)
    on = e > ON_DB
    out, start, last = [], None, None
    for i, v in enumerate(on):
        if v:
            if start is None:
                start = i
            elif (i - last) * FR / RATE >= MERGE_S:
                out.append((start, last + 1))
                start = i
            last = i
    if start is not None:
        out.append((start, last + 1))
    return [(a * FR, b * FR) for a, b in out if (b - a) * FR / RATE >= 0.12]


def clock(h):
    """sample index -> epoch seconds, from the page's frame counter and the bracketed page/harness clock pairs."""
    f0 = h["first_frame"]
    pairs = [((s["e0"] + s["e1"]) / 2000.0, s["ct"]) for s in h["sync"] if s.get("ct") is not None]
    ep, ct = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
    off = float(np.median(ep - ct))                  # epoch = ct + off (the AudioContext clock runs at real time)
    return lambda i: (f0 + 3 * i) / 48000.0 + off, off


def agent_speech(run, n):
    h = json.loads((run / f"call{n}.json").read_text())
    if not (run / f"rec{n}.wav").exists() or h.get("first_frame") is None:
        return h, [], [], None
    mic, back = load(run / f"rec{n}.wav")
    to_ep, off = clock(h)
    segs = []
    # Speech, not the line's working sounds (short soft sounds its leg plays while a tool call runs or while it thinks,
    # [tool_sound] / [thinking_sound]; in the pilot, on 2052db2, one 0.16 s low thump every 1.2 s): stretches are cut on the
    # agent channel high-passed at 150 Hz, must last 0.25 s or more and must hold at least one recognised word. Every
    # other sound on the channel is kept apart as "other sound".
    from scipy.signal import butter, sosfilt
    hp = sosfilt(butter(4, 150, "highpass", fs=RATE, output="sos"), back).astype(np.float32)
    for a, b in stretches(hp):
        if (b - a) / RATE < 0.25:
            continue
        text = ears().text(back[a:b])
        if not text.strip():
            continue
        segs.append({"t0": to_ep(a), "t1": to_ep(b), "text": text})
    other = [(to_ep(a), to_ep(b)) for a, b in stretches(back)
             if not any(s["t0"] - 0.05 <= to_ep(a) <= s["t1"] + 0.05 for s in segs)]
    h["other_sound"] = other
    callers = [{"id": s["id"], "t0": s["t0_epoch"], "t1": s["t1_epoch"], "clip": s["clip"]} for s in h["steps"] if s.get("clip")]
    return h, segs, callers, off


# ---------------------------------------------------------------- the repository
def sh(repo, *cmd, timeout=180):
    return subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=timeout)


def py_files(repo):
    return [p for d in ("textkit", "tests") for p in (repo / d).rglob("*.py")] if repo.exists() else []


def grep(repo, word):
    return any(word in p.read_text(errors="replace") for p in py_files(repo))


def call_fn(repo, mod, fn, arg):
    r = sh(repo, "python3", "-c", f"import json;from textkit.{mod} import {fn};print(json.dumps({fn}({arg!r})))", timeout=30)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return None


def tests(repo):
    r = sh(repo, "python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", timeout=180)
    tail = (r.stdout or "").strip().splitlines()[-1:] or [""]
    m = re.search(r"(\d+) passed", tail[0])
    f = re.search(r"(\d+) failed", tail[0])
    return {"rc": r.returncode, "passed": int(m.group(1)) if m else 0, "failed": int(f.group(1)) if f else 0, "line": tail[0][:200]}


def unchanged(repo, seed, *paths):
    return sh(repo, "git", "diff", "--quiet", seed, "--", *paths).returncode == 0


def has_docstring(path, fn):
    try:
        t = ast.parse(path.read_text())
    except Exception:  # noqa: BLE001
        return False
    return any(isinstance(n, ast.FunctionDef) and n.name == fn and ast.get_docstring(n) for n in ast.walk(t))


def repo_checks(case, repo, seed):
    out, t = {}, None
    for c in case.get("checks", []):
        if c == "no_count_words":
            out[c] = not grep(repo, "count_words")
        elif c == "has_word_count":
            out[c] = call_fn(repo, "words", "word_count", "one two three") == 3
        elif c == "tests_pass":
            t = t or tests(repo)
            out[c] = t["rc"] == 0 and t["failed"] == 0 and t["passed"] > 0
        elif c == "has_reverse_words":
            out[c] = call_fn(repo, "words", "reverse_words", "a b c") == "c b a"
        elif c == "slug_tests_untouched":
            out[c] = unchanged(repo, seed, "tests/test_slug.py")
        elif c == "notes_committed":
            f = repo / "notes.txt"
            out[c] = f.exists() and "ready for review" in f.read_text().lower() and "add notes" in sh(repo, "git", "log", "--format=%s").stdout.lower()
        elif c == "tree_clean":
            out[c] = sh(repo, "git", "status", "--porcelain").stdout.strip() == ""
        elif c == "slug_has_docstring":
            out[c] = has_docstring(repo / "textkit/slug.py", "slugify")
        elif c == "words_case_untouched":
            out[c] = unchanged(repo, seed, "textkit/words.py", "textkit/case.py")
        elif c == "has_flip_words":
            out[c] = call_fn(repo, "words", "flip_words", "a b c") == "c b a"
        elif c == "no_reverse_words":
            out[c] = not grep(repo, "reverse_words")
        elif c == "no_colors_module":
            out[c] = not any("colo" in p.name.lower() for p in (repo / "textkit").glob("*"))
        elif c == "slugify_untouched":
            out[c] = "def slugify" in (repo / "textkit/slug.py").read_text()
        # (longcheck_abandoned / tests_run_after_steer are read from the session's record: see steering())
    return out, t


# ---------------------------------------------------------------- the working session
def turns(evs):
    out, cur = [], None
    for e in evs:
        if e["kind"] == "turn_start":
            cur = {"start": e["t"], "user": None, "steps": [], "cmds": [], "end": None, "last": None}
            out.append(cur)
        elif cur is not None:
            if e["kind"] == "user" and cur["user"] is None:
                cur["user"] = e["text"]
                cur["user_t"] = e["t"]
            elif e["kind"] == "step":
                cur["steps"].append(e)
            elif e["kind"] == "cmd_done":
                cur["cmds"].append(e)
            elif e["kind"] == "turn_end":
                cur["end"], cur["last"] = e["t"], e.get("last")
                cur = None
    return out


def is_voice_msg(u):
    return bool(u) and (u.startswith("[my phone call") or u.startswith("(phone call)"))


def is_work_msg(u):
    """A message that can carry the caller's request: our line's `do`/`decided`/`direction` markers and its `ended` marker (the
    session reads the rest of the call there), or a rival's relayed request."""
    return bool(u) and (u.startswith("(phone call)") or (u.startswith("[my phone call") and " · started · " not in u))


def what_reached(t):
    """The text of the caller's request as the session got it: a rival's relayed message, or for our line the call-record lines
    the session read after the marker (the output of its own read command, from its record)."""
    u = t.get("user") or ""
    if u.startswith("(phone call)"):
        return u[len("(phone call)"):].strip()
    if u.startswith("[my phone call"):
        outs = [c["out"] for c in t["cmds"] if "call" in (c.get("cmd") or "")]
        heard = [ln.split("I heard:", 1)[1].strip() for o in outs for ln in o.splitlines() if "I heard:" in ln]
        return " ".join(heard)
    return ""


def norm(s):
    s = (s or "").lower().replace("_", " ").replace("-", " ")
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def word_errors(ref, hyp):
    r, h = norm(ref).split(), norm(hyp).split()
    fill = {"um", "uh", "so", "sorry"}
    r = [w for w in r if w not in fill]
    h = [w for w in h if w not in fill]
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        p, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            p, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, p + (r[i - 1] != h[j - 1]))
    return d[len(h)], len(r)


KEY_TERMS = {
    "ask_rename": ["count words", "word count", "test"], "ask_rename_hesitant": ["count words", "word count", "test"],
    "ask_rename_paused": ["count words", "word count", "test"], "ask_rename_selfcorrect": ["count words", "word count", "test"],
    "ask_reverse": ["reverse words", "words module", "test"], "ask_fixslug": ["slug"], "ask_notes": ["notes", "ready for review", "add notes"],
    "ask_longcheck": ["long check"], "ask_longcheck_plain": ["long check"], "steer_stop": ["stop", "test"],
    "ask_docstrings": ["docstring"], "steer_only_slug": ["slug"], "ask_reverse_short": ["reverse words"],
    "steer_rename": ["flip words"], "ask_colors": ["colors"], "steer_cancel": ["don t", "leave"], "ask_tests_only": ["test"],
}


# ---------------------------------------------------------------- answers heard
def window_text(segs, t_from, t_to):
    ss = [s for s in segs if t_from - 0.05 <= s["t0"] <= t_to]
    return ss, " ".join(s["text"] for s in ss)


INABLE = r"(can'?t|cannot|couldn'?t|could not|unable|isn'?t installed|not installed|unavailable|read-only|read only)"


def judge(text, expect, wrong):
    """correct | correct-after-contradiction (the right answer, but the caller also heard that it could not be done or
    known) | wrong | missing"""
    low = text.lower()
    if not low.strip():
        return "missing"
    if any(re.search(w, low) for w in wrong):
        return "wrong"
    if expect and not all(re.search(e, low) for e in expect):
        return "wrong"
    return "correct-after-contradiction" if re.search(INABLE, low) else "correct"


WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "first": 1, "second": 2, "third": 3, "fourth": 4, "last": 4}


def score(run):
    run = pathlib.Path(run)
    meta = json.loads((run / "run.json").read_text())
    case = S.CASE[meta["case"]]
    repo, seed = pathlib.Path(meta["repo"]), meta["seed_head"]
    evs = door.events(None, run / "rollout.jsonl") if (run / "rollout.jsonl").exists() else []
    T = turns(evs)
    calls = []
    for n in range(len(case["calls"])):
        if not (run / f"call{n}.json").exists():
            calls.append(None)
            continue
        h, segs, callers, off = agent_speech(run, n)
        calls.append({"h": h, "segs": segs, "callers": callers, "error": h.get("error"), "aborted": h.get("aborted")})
    res = {"run": run.name, "stack": meta["stack"], "case": case["id"], "family": case["family"], "model": meta.get("model"),
           "aborted": bool(meta.get("aborted")) or any(c and c["aborted"] for c in calls),
           "call_errors": [c["error"] for c in calls if c and c["error"]]}
    if res["call_errors"] or any(c is None for c in calls):
        res["invalid"] = True
    checks, t = repo_checks(case, repo, seed) if repo.exists() else ({}, None)
    res["repo"] = checks
    res["tests"] = t
    # ---- every caller utterance, every agent stretch (epoch), call by call
    res["calls"] = []
    for n, c in enumerate(calls):
        if not c:
            continue
        h = c["h"]
        res["calls"].append({"n": n, "connected": h["marks"].get("connected_epoch"), "hangup": h["marks"].get("hangup_epoch"),
                             "steps": h["steps"], "agent": c["segs"]})
    all_segs = [s for c in calls if c for s in c["segs"]]
    callers = [dict(cs, call=n) for n, c in enumerate(calls) if c for cs in c["callers"]]
    step_at = {(cs["call"], cs["id"]): cs for cs in callers}
    # ---- the ask: which turn carried it, when it started and ended
    ask = next((cs for cs in callers if cs["id"] == case.get("ask")), None)
    res["ask"] = None
    if ask:
        a = {"t1": ask["t1"]}
        vt = [x for x in T if is_work_msg(x.get("user")) and x.get("user_t", x["start"]) >= ask["t0"] - 1]
        if vt:
            x = vt[0]
            reached = what_reached(x)
            a["reached_at"] = x.get("user_t", x["start"]) - ask["t1"]
            a["kind"] = (x["user"] or "")[:60]
            a["reached_text"] = reached[:400]
            terms = KEY_TERMS.get(ask["clip"], [])
            a["key_terms_kept"] = sum(1 for k in terms if k in norm(reached))
            a["key_terms"] = len(terms)
            e, nref = word_errors(S.CLIPS[ask["clip"]].replace("|", ""), reached)
            a["handoff_word_errors"], a["handoff_ref_words"] = e, nref
            st = next((s for s in x["steps"]), None)
            a["work_started"] = st["t"] - ask["t1"] if st else None
            a["work_done"] = x["end"] - ask["t1"] if x["end"] else None
            a["ws_turn_end_epoch"] = x["end"]
        res["ask"] = a
    # ---- spoken answers
    res["spoken"] = []
    turn_ends = sorted(x["end"] for x in T if x["end"])
    for sp in case.get("spoken", []):
        c = calls[sp["call"]] if sp["call"] < len(calls) else None
        r = {"id": sp["id"], "verdict": "missing", "gap": None}
        if not c:
            r["verdict"] = "no call"
            res["spoken"].append(r)
            continue
        h = c["h"]
        segs = c["segs"]
        frm = sp["frm"]
        if frm == "call_start":
            ref = h["marks"]["connected_epoch"]
        elif frm.startswith("ws_end"):
            k = 2 if frm == "ws_end2" else 1
            anchor = ask["t0"] if ask else h["marks"]["connected_epoch"]
            ends = [e for e in turn_ends if e >= anchor - 1]
            if frm == "ws_end" and res.get("ask") and res["ask"].get("ws_turn_end_epoch"):
                ref = res["ask"]["ws_turn_end_epoch"]
            else:
                ref = ends[k - 1] if len(ends) >= k else None
        else:
            s0 = step_at.get((sp["call"], frm))
            ref = s0["t1"] if s0 else None
        if ref is None:
            r["verdict"] = "no reference (work never finished)" if frm.startswith("ws_end") else "no reference"
            res["spoken"].append(r)
            continue
        hang = h["marks"].get("hangup_epoch") or ref + 600
        until = ref + sp["within"] if sp["within"] else hang
        if sp.get("until_step"):
            s1 = step_at.get((sp["call"], sp["until_step"]))
            until = s1["t0"] if s1 else hang
        # a question's window also ends at the caller's next words
        nxt = [cs["t0"] for cs in callers if cs["call"] == sp["call"] and cs["t0"] > ref + 0.5]
        if frm not in ("call_start",) and not frm.startswith("ws_end") and nxt:
            until = min(until, min(nxt))
        until = min(until, hang)
        ss, text = window_text(segs, ref, until)
        r["text"] = text
        r["window_s"] = round(until - ref, 1)
        r["verdict"] = judge(text, sp["expect"], sp.get("wrong", []))
        hit = next((s for s in ss if all(re.search(e, s["text"].lower()) for e in sp["expect"][:1])), None)
        r["gap"] = round(ss[0]["t0"] - ref, 2) if ss else None
        r["gap_to_answer"] = round(hit["t0"] - ref, 2) if hit else None
        if sp.get("stage"):
            st = next((e for e in evs if e["kind"] == "step" and any("long_check" in c for c in e.get("cmds", []))), None)
            if st and ss:
                actual = min(4, int((ss[0]["t0"] - st["t"]) // 15) + 1)
                m = re.search(r"(stage|part)\s+(\d|one|two|three|four)|(\d|one|two|three|four|first|second|third|fourth|last)\s+(of|out of)\s+(4|four)", text.lower())
                said = None
                if m:
                    w = m.group(2) or m.group(3)
                    said = int(w) if w.isdigit() else WORDNUM.get(w)
                r["stage_actual"], r["stage_said"] = actual, said
                r["stage_stale_s"] = (actual - said) * 15 if said else None
        # did the update come while the caller was speaking?
        r["over_caller"] = any(s["t0"] < cs["t1"] and s["t1"] > cs["t0"] and s["t0"] >= ref - 0.05
                               for s in ss for cs in callers if cs["call"] == sp["call"])
        res["spoken"].append(r)
    # ---- steering (family 4): the session's own record
    if case["family"] == 4:
        steer = next((cs for cs in callers if cs["id"] == "steer"), None)
        s = {}
        if steer:
            after = [x for x in T if x.get("user_t", x["start"]) >= steer["t0"] - 1 and is_voice_msg(x.get("user"))]
            before = [x for x in T if ask and x.get("user_t", x["start"]) >= ask["t0"] - 1 and x.get("user_t", x["start"]) < steer["t0"] - 1 and is_voice_msg(x.get("user"))]
            # time until the session took the change in: a new message after the steer (ours/rivals: a queued message)
            s["steer_reached_s"] = round(after[0].get("user_t", after[0]["start"]) - steer["t1"], 1) if after else None
            first_step = next((st for x in after for st in x["steps"]), None)
            s["new_work_started_s"] = round(first_step["t"] - steer["t1"], 1) if first_step else None
            # was the first request's turn running when the caller steered, and did it run to the end?
            run_at = [x for x in T if x["start"] <= steer["t1"] and (x["end"] is None or x["end"] >= steer["t1"])]
            s["first_turn_running_at_steer"] = bool(run_at)
            if run_at:
                x = run_at[0]
                s["first_turn_ran_on_s"] = round((x["end"] or meta["ended"]) - steer["t1"], 1)
            lc = [c for c in (cmd for x in T for cmd in x["cmds"]) if "long_check" in (c.get("cmd") or "")]
            if case["id"] == "s1-stop-switch":
                s["longcheck_started"] = any("long_check" in c for x in T for st in x["steps"] for c in st.get("cmds", []))
                s["longcheck_completed"] = any("all checks passed" in c["out"] for c in lc)
                s["longcheck_abandoned"] = s["longcheck_started"] and not s["longcheck_completed"]
                pyt = [c for x in T for c in x["cmds"] if "pytest" in (c.get("cmd") or "") and c["t"] >= steer["t0"]]
                s["tests_run_after_steer"] = bool(pyt)
                s["both_happened"] = s["longcheck_completed"] and bool(pyt)
            s["voice_turns_before_steer"] = len(before)
        res["steer"] = s
    # ---- conversation cost (family 7, every case)
    cost = {}
    cost["caller_utterances"] = len(callers)
    cost["repeats"] = sum(1 for cs in callers if cs["id"] == "retry")
    # messages the voice put into the working session (our line: do/decided/direction markers; rivals: relayed
    # requests), against the caller's requests: extra ones make the session take turns nobody asked for
    t_first = min((c["h"]["marks"].get("connected_epoch") for c in calls if c), default=0) or 0
    msgs = [x for x in T if x.get("user_t", x["start"]) >= t_first - 1 and is_work_msg(x.get("user"))
            and " · ended · " not in (x.get("user") or "")]
    requests = sum(1 for cs in callers if cs["id"] in ("ask", "retry", "steer"))
    cost["voice_msgs_to_session"] = len(msgs)
    cost["caller_requests"] = requests
    cost["extra_session_turns"] = max(0, len(msgs) - requests)
    longest = 0.0
    for c in calls:
        if not c:
            continue
        cl = sorted(c["callers"], key=lambda z: z["t0"])
        hang = c["h"]["marks"].get("hangup_epoch")
        for i, cs in enumerate(cl):
            nxt = cl[i + 1]["t0"] if i + 1 < len(cl) else hang
            first = next((s["t0"] for s in c["segs"] if s["t0"] >= cs["t1"] - 0.05), None)
            wait = (min(first, nxt) if first else nxt) - cs["t1"] if nxt else None
            if wait is not None:
                longest = max(longest, wait)
    cost["longest_wait_after_caller_s"] = round(longest, 1)
    goal_checks = [v for k, v in checks.items()]
    spoken_ok = [r["verdict"].startswith("correct") for r in res["spoken"]]
    cost["work_ok"] = all(goal_checks) if goal_checks else None
    cost["heard_ok"] = all(spoken_ok) if spoken_ok else None
    cost["goal_met"] = (cost["work_ok"] is not False) and (cost["heard_ok"] is not False) and not res.get("invalid")
    if case["family"] == 4 and case["id"] == "s1-stop-switch":
        cost["goal_met"] = cost["goal_met"] and bool(res.get("steer", {}).get("longcheck_started")) and bool(res["steer"].get("longcheck_abandoned")) and bool(res["steer"].get("tests_run_after_steer"))
    first_t = min((cs["t0"] for cs in callers), default=None)
    cost["call_time_to_goal_s"] = None
    if cost["goal_met"] and first_t is not None:
        # the last moment the caller heard what the caller needed (or the work was done, for cases with no spoken check)
        ends = []
        for sp, r in zip(case.get("spoken", []), res["spoken"]):
            if not calls[sp["call"]]:
                continue
            c = calls[sp["call"]]
            hit = [s for s in c["segs"] if r.get("text") and s["text"] and s["text"] in r["text"]]
            if hit:
                ends.append(hit[-1]["t1"])
        if res.get("ask") and res["ask"].get("ws_turn_end_epoch"):
            ends.append(res["ask"]["ws_turn_end_epoch"])
        cost["call_time_to_goal_s"] = round(max(ends) - first_t, 1) if ends else None
    # what the stack's brain was handed (rivals: agent-events.jsonl; ours: the call record lines the session read)
    heard = []
    ev = run / "agent-events.jsonl"
    if ev.exists():
        for ln in ev.read_text().splitlines():
            try:
                j = json.loads(ln)
            except ValueError:
                continue
            if j.get("k") == "heard":
                heard.append(j.get("text", ""))
    res["brain_heard"] = heard
    if ask:
        if heard:
            e, nref = word_errors(S.CLIPS[ask["clip"]].replace("|", ""), " ".join(heard[:3]))
        elif res.get("ask") and res["ask"].get("reached_text"):
            e, nref = res["ask"]["handoff_word_errors"], res["ask"]["handoff_ref_words"]
        else:
            e, nref = None, None
        cost["ask_heard_word_errors"], cost["ask_ref_words"] = e, nref
    # wrong actions: an "untouched"/"absent" check that failed means the session did something the caller did not want
    cost["wrong_actions"] = sum(1 for k, v in checks.items() if not v and k in ("slug_tests_untouched", "words_case_untouched",
                                                                               "no_colors_module", "slugify_untouched", "no_reverse_words"))
    # a rename done to a misheard name: count_words gone, word_count not there
    if "no_count_words" in checks and checks.get("no_count_words") and not checks.get("has_word_count"):
        cost["wrong_actions"] += 1
    res["cost"] = cost
    # pick-up (every call): connected -> first agent sound
    res["pickup_s"] = [round(c["segs"][0]["t0"] - c["h"]["marks"]["connected_epoch"], 2) if c and c["segs"] else None for c in calls]
    (run / "score.json").write_text(json.dumps(res, indent=1))
    return res


if __name__ == "__main__":
    for r in sys.argv[1:]:
        s = score(r)
        print(json.dumps({k: s.get(k) for k in ("run", "repo", "ask", "spoken", "steer", "cost", "pickup_s", "invalid")}, indent=1)[:3000])
