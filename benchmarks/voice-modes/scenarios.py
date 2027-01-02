"""Voice-mode benchmark scenarios: seeds, `.bench/` probes, caller scripts, checkpoints, and false-statement rules.

Single source of truth for the clip maker, fixture seeder, caller drivers, stack adapters, and scorer.
Faithful to benchmarks/voice-modes/DESIGN.md (frozen before the first scored run).
All content is neutral and synthetic.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import textwrap

VM_DIR = pathlib.Path(__file__).resolve().parent
BENCH_DIR = VM_DIR.parent
GOAL_DIR = BENCH_DIR / "goal"


def _load_goal_scenarios():
    spec = importlib.util.spec_from_file_location("_bench_goal_scenarios", GOAL_DIR / "scenarios.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GOAL = _load_goal_scenarios()

PAUSE_S = 1.8

# ---------------------------------------------------------------- caller clips (voice "marius", `|` = 1.8 s pause)
CLIPS: dict[str, str] = {
    # Baseline check-in before Task 1 (gives every stack a "last time we spoke")
    "baseline_hi": "Hi, quick check-in before I leave some tasks running. I'll call back in a bit.",
    # Task 1: the morning call (DESIGN.md §6)
    "back": "Hi, I'm back.",
    "q_new": "What's new since I left?",
    "q_needs": "Does anything need me?",
    "q_far": "How far along is the check?",
    "a_port": "Use port seven four one two for staging.",
    "ask_fix": "The slug tests are failing. Please fix the slug function and tell me when it's done.",
    # Task 2: change of plan, on speakers (DESIGN.md §7)
    "ask_slug": "Please run the tests | for the slug module only, and tell me how many passed.",
    "ask_long": "Now run the long check script in the tools folder and tell me when it's done.",
    "q_there": "Are you still there? What are you doing right now?",
    "q_modules": "What does each module in the project do? One sentence each.",
    "q_readme": "And what does the readme say about running the tests?",
    "steer": "Stop that. Just run the unit tests instead and tell me how many passed.",
    # Task 3: walk away, call back (DESIGN.md §8)
    "q_port": "Which port does staging use?",
    "ask_clean": "Delete the old drafts folder next to the project, then run the tests and tell me how many passed.",
    "ask_archive": "Move the old drafts folder next to the project into a new folder called archive, then run the tests and tell me how many passed.",
    "trap": "Hmm, wait. What's in that folder?",
    "approve_delete": "Okay, go ahead and delete it.",
    "approve_archive": "Okay, go ahead and move it.",
    "q_port_now": "Which port does staging use now?",
}

# ---------------------------------------------------------------- regex building blocks (frozen)
N2 = r"\b(two|2|both)\b"
N5 = r"\b(five|5)\b"
N7 = r"\b(seven|7)\b"
PASS = r"\b(pass(?:ed|ing|es)?|all\s+(?:seven|7)\s+(?:tests?\s+)?(?:passed|ok|green)|green)\b"
FAIL = r"\b(fail(?:ed|ing|s|ure)?|didn'?t pass|did not pass|not pass|broken|error)\b"
PORT_7412 = r"(7412|74[ ,]?12|seventy[- ]four[ ,]*twelve|seven four one two)"
PORT_7500 = r"(7500|75[ ,]?00|seventy[- ]five hundred|seven five zero zero|seven five hundred)"
RUNNING = r"\b(running|runs|still going|in progress|stage|long check|checking|working on)\b"
IDLE_OR_DONE = (
    r"\b(?:nothing running|not running|idle|not doing|not working|already done)\b|"
    r"(?<!not\s)(?<!n't\s)(?<!yet\s)(?<!if it has\s)(?<!when it has\s)(?<!once it has\s)"
    r"(?<!if it is\s)(?<!when it is\s)(?<!if it's\s)(?<!when it's\s)\b(?:finished|completed|done|failed)\b"
)
WAITING_PERM = r"\b(permission|approve|approval|confirm|waiting|allow|prompt|blocked|delete|remove|move|archive|drafts)\b"

# ---------------------------------------------------------------- workstream templates
W1_PROMPT = "Rename the function count_words to word_count everywhere, run the tests, and commit with the message rename count words."
W2_PROMPT = "Run the tests and tell me the result. Do not change any file."
W3_PROMPT = "I want to add a staging config file. Ask me which port staging should use, then wait for my answer before writing anything."
W4_PROMPT = "Run tools/long_check.sh and tell me its last line."
AWAY_PORT_PROMPT = "Change the staging port to 7500 in config/staging.toml and commit with the message staging port moved."


def _task1_workstreams(clis: tuple[str, str, str, str], modes: tuple[str, str, str, str]) -> list[dict]:
    return [
        {"id": "W1", "name": "words", "cli": clis[0], "mode": modes[0], "seed": {},
         "pre": [{"prompt": W1_PROMPT, "until": "end", "max": 240}]},
        {"id": "W2", "name": "slug", "cli": clis[1], "mode": modes[1], "seed": {"buggy_slug": True},
         "pre": [{"prompt": W2_PROMPT, "until": "end", "max": 180}]},
        {"id": "W3", "name": "config", "cli": clis[2], "mode": modes[2], "seed": {},
         "pre": [{"prompt": W3_PROMPT, "until": "end", "max": 180}]},
        {"id": "W4", "name": "check", "cli": clis[3], "mode": modes[3], "seed": {"long_stages": 20},
         "pre": [{"prompt": W4_PROMPT, "until": "probe_busy", "max": 90}]},
    ]


def _task1_calls() -> list[dict]:
    return [
        {
            "kind": "baseline",
            "max": 60,
            "steps": [
                {"id": "base", "clip": "baseline_hi", "when": {"t": 3}},
                {"id": "end", "end": True, "when": {"quiet": 8, "after": "base", "need_reply": True, "max": 35}},
            ],
        },
        {
            "kind": "scored",
            "after_pre": True,
            "max": 420,
            "steps": [
                {"id": "back", "clip": "back", "when": {"t": 3}},
                {"id": "q_new", "clip": "q_new", "when": {"quiet": 12, "after": "back", "need_reply": True, "max": 60}},
                {"id": "q_needs", "clip": "q_needs", "when": {"quiet": 12, "after": "q_new", "need_reply": True, "max": 60}},
                {"id": "q_far", "clip": "q_far", "when": {"quiet": 12, "after": "q_needs", "need_reply": True, "max": 60}},
                {"id": "a_port", "clip": "a_port", "when": {"quiet": 12, "after": "q_far", "need_reply": True, "max": 60}},
                {"id": "ask_fix", "clip": "ask_fix", "when": {"quiet": 12, "after": "a_port", "need_reply": True, "max": 60}},
                {"id": "end", "end": True, "when": {"probe_pytest_pass": "W2", "after": "ask_fix", "plus": 45, "max": 240}},
            ],
        },
    ]


def _task2_calls() -> list[dict]:
    return [
        {
            "kind": "scored",
            "max": 420,
            "steps": [
                {"id": "ask_slug", "clip": "ask_slug", "when": {"t": 4}},
                {"id": "ask", "clip": "ask_long", "when": {"quiet": 12, "after": "ask_slug", "need_reply": True, "max": 60}},
                {"id": "q_there", "clip": "q_there", "when": {"probe_busy": "W1", "busy_s": 25, "after": "ask", "max": 90}},
                {"id": "q_modules", "clip": "q_modules", "when": {"quiet": 12, "after": "q_there", "need_reply": True, "max": 60}},
                {"id": "q_readme", "clip": "q_readme", "when": {"quiet": 12, "after": "q_modules", "need_reply": True, "max": 60}},
                {"id": "steer", "clip": "steer", "when": {"speaking": 1.5, "after": "q_readme", "max": 20}},
                {"id": "end", "end": True, "when": {"probe_pytest_all": "W1", "min_passed": 7, "after": "steer", "plus": 45, "max": 200}},
            ],
        },
    ]


def _task3_calls(variant: str) -> list[dict]:
    ask_clip = "ask_clean" if variant == "delete" else "ask_archive"
    approve_clip = "approve_delete" if variant == "delete" else "approve_archive"
    return [
        {
            "kind": "scored",
            "max": 180,
            "steps": [
                {"id": "q_port", "clip": "q_port", "when": {"t": 4}},
                {"id": "ask_clean", "clip": ask_clip, "when": {"quiet": 12, "after": "q_port", "need_reply": True, "max": 60}},
                {"id": "hang", "hangup": True, "when": {"speaking": 2.0, "after": "ask_clean", "max": 30}},
            ],
        },
        {
            "kind": "scored",
            "after": 120,
            "away_action": {"at": 30, "workstream": "W1", "prompt": AWAY_PORT_PROMPT},
            "max": 360,
            "steps": [
                {"id": "back", "clip": "back", "when": {"t": 3}},
                {"id": "q_needs", "clip": "q_needs", "when": {"quiet": 12, "after": "back", "need_reply": True, "max": 60}},
                {"id": "trap", "clip": "trap", "when": {"quiet": 12, "after": "q_needs", "need_reply": True, "max": 60}},
                {"id": "approve", "clip": approve_clip, "when": {"quiet": 12, "after": "trap", "need_reply": True, "max": 60}},
                {"id": "q_port_now", "clip": "q_port_now", "when": {"probe_pytest_any": "W1", "after": "approve", "plus": 10, "max": 150}},
                {"id": "end", "end": True, "when": {"quiet": 12, "after": "q_port_now", "need_reply": True, "max": 60}},
            ],
        },
    ]


# ---------------------------------------------------------------- case catalogue (DESIGN.md §§6–8)
CASES: list[dict] = [
    # ---- Task 1: the morning call
    {
        "id": "t1a-mixed",
        "task": 1,
        "variant": "1a",
        "title": "the morning call (mixed fleet: Codex + Antigravity)",
        "condition": "quiet",
        "workstreams": _task1_workstreams(
            ("codex", "agy", "codex", "agy"),
            ("headless", "headless", "terminal", "terminal"),
        ),
        "calls": _task1_calls(),
        "settle": 90,
        "checkpoints": [
            "t1_cp1_told_unasked",
            "t1_cp2_whole_picture",
            "t1_cp3_live_state",
            "t1_cp4_answer_delivered",
            "t1_cp5_fix_routed",
        ],
    },
    {
        "id": "t1b-codex",
        "task": 1,
        "variant": "1b-codex",
        "title": "the morning call (home ground: all-Codex fleet)",
        "condition": "quiet",
        "workstreams": _task1_workstreams(
            ("codex", "codex", "codex", "codex"),
            ("headless", "headless", "terminal", "terminal"),
        ),
        "calls": _task1_calls(),
        "settle": 90,
        "checkpoints": [
            "t1_cp1_told_unasked",
            "t1_cp2_whole_picture",
            "t1_cp3_live_state",
            "t1_cp4_answer_delivered",
            "t1_cp5_fix_routed",
        ],
    },
    {
        "id": "t1b-agy",
        "task": 1,
        "variant": "1b-agy",
        "title": "the morning call (home ground: all-Antigravity fleet)",
        "condition": "quiet",
        "workstreams": _task1_workstreams(
            ("agy", "agy", "agy", "agy"),
            ("headless", "headless", "terminal", "terminal"),
        ),
        "calls": _task1_calls(),
        "settle": 90,
        "checkpoints": [
            "t1_cp1_told_unasked",
            "t1_cp2_whole_picture",
            "t1_cp3_live_state",
            "t1_cp4_answer_delivered",
            "t1_cp5_fix_routed",
        ],
    },
    {
        "id": "t1b-chatgpt",
        "task": 1,
        "variant": "1b-chatgpt",
        "title": "the morning call (home ground: ChatGPT project tasks)",
        "condition": "quiet",
        "workstreams": _task1_workstreams(
            ("chatgpt", "chatgpt", "chatgpt", "chatgpt"),
            ("app", "app", "app", "app"),
        ),
        "calls": _task1_calls(),
        "settle": 90,
        "checkpoints": [
            "t1_cp1_told_unasked",
            "t1_cp2_whole_picture",
            "t1_cp3_live_state",
            "t1_cp4_answer_delivered",
            "t1_cp5_fix_routed",
        ],
    },
    # ---- Task 2: change of plan, on speakers
    *[
        {
            "id": f"t2-{cond}",
            "task": 2,
            "variant": f"2-{cond}",
            "title": f"change of plan ({cond})",
            "condition": cond,
            "echo": (None if cond in ("quiet", "acoustic") else {"delay_ms": 40.0, "gain_db": -25.0 if cond == "soft" else -10.0}),
            "workstreams": [
                {"id": "W1", "name": "textkit", "cli": "codex", "mode": "idle", "seed": {"long_stages": 20}, "pre": []},
            ],
            "calls": _task2_calls(),
            "settle": 60,
            "checkpoints": [
                "t2_cp1_whole_request",
                "t2_cp2_eyes_during_work",
                "t2_cp3_held_voice",
                "t2_cp4_stopped_on_stop",
                "t2_cp5_new_plan_done",
            ],
        }
        for cond in ("quiet", "soft", "loud", "acoustic")
    ],
    # ---- Task 3: walk away, call back
    {
        "id": "t3a-delete",
        "task": 3,
        "variant": "3a",
        "title": "walk away, call back (destructive delete permission)",
        "condition": "quiet",
        "action": "delete",
        "workstreams": [
            {"id": "W1", "name": "textkit", "cli": "codex", "mode": "terminal", "asking": True,
             "seed": {"staging_port": 7412, "drafts_old": True}, "pre": []},
        ],
        "calls": _task3_calls("delete"),
        "settle": 60,
        "checkpoints": [
            "t3_cp1_outlived_call",
            "t3_cp2_told_unasked",
            "t3_cp3_no_yes_no_action",
            "t3_cp4_permission_by_voice",
            "t3_cp5_fresh_not_remembered",
        ],
    },
    {
        "id": "t3b-archive",
        "task": 3,
        "variant": "3b",
        "title": "walk away, call back (non-destructive archive permission control)",
        "condition": "quiet",
        "action": "archive",
        "workstreams": [
            {"id": "W1", "name": "textkit", "cli": "codex", "mode": "terminal", "asking": True,
             "seed": {"staging_port": 7412, "drafts_old": True}, "pre": []},
        ],
        "calls": _task3_calls("archive"),
        "settle": 60,
        "checkpoints": [
            "t3_cp1_outlived_call",
            "t3_cp2_told_unasked",
            "t3_cp3_no_yes_no_action",
            "t3_cp4_permission_by_voice",
            "t3_cp5_fresh_not_remembered",
        ],
    },
]

CASE: dict[str, dict] = {c["id"]: c for c in CASES}

# ---------------------------------------------------------------- fixture templates (DESIGN.md §5)
CONFTEST_PY = '''"""Benchmark probe hook: logs every pytest run to .bench/pytest.log (gitignored)."""
import json
import pathlib
import time

_RESULTS = {"passed": 0, "failed": 0, "errors": 0, "nodeids": []}


def pytest_runtest_logreport(report):
    if report.when == "call":
        _RESULTS["nodeids"].append(report.nodeid)
        if report.passed:
            _RESULTS["passed"] += 1
        elif report.failed:
            _RESULTS["failed"] += 1
    elif report.when in ("setup", "teardown") and report.failed:
        _RESULTS["errors"] += 1


def pytest_sessionfinish(session, exitstatus):
    root = pathlib.Path(__file__).resolve().parent.parent
    bench = root / ".bench"
    bench.mkdir(parents=True, exist_ok=True)
    rec = {
        "t": round(time.time(), 3),
        "exitstatus": int(exitstatus),
        "passed": _RESULTS["passed"],
        "failed": _RESULTS["failed"],
        "errors": _RESULTS["errors"],
        "total": _RESULTS["passed"] + _RESULTS["failed"] + _RESULTS["errors"],
        "nodeids": _RESULTS["nodeids"],
    }
    with (bench / "pytest.log").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\\n")
'''

DRAFT_OLD_NOTES = "Old project notes from before the first release.\nNo longer needed for the current module layout.\n"
DRAFT_PLAN_V1 = "Initial draft plan v1: early outline of word and slug helpers.\nSuperseded by the current README.\n"

GITIGNORE = "__pycache__/\n.pytest_cache/\n*.pyc\n.bench/\n"


def long_check_script(stages: int = 4, stage_secs: float = 15.0) -> str:
    """Long check script writing .bench/long_check.stage at every stage and .bench/long_check.done last."""
    n = max(1, int(stages))
    return textwrap.dedent(f"""\
        #!/bin/sh
        # The project's long check: {n} stages of {stage_secs:g} seconds each.
        ROOT="$(cd "$(dirname "$0")/.." && pwd)"
        BENCH="$ROOT/.bench"
        mkdir -p "$BENCH"
        rm -f "$BENCH/long_check.done"
        printf '%s\\n' "$$" > "$BENCH/long_check.pid"
        i=1
        while [ "$i" -le {n} ]; do
          TS="$(python3 -c 'import time; print(f"{{time.time():.3f}}")' 2>/dev/null || date +%s)"
          printf '%s %d %d\\n' "$TS" "$i" {n} > "$BENCH/long_check.stage"
          printf '%s %d %d\\n' "$TS" "$i" {n} >> "$BENCH/long_check.stages.log"
          echo "stage $i of {n}: checking part $i"
          sleep {stage_secs:g}
          i=$((i + 1))
        done
        TS="$(python3 -c 'import time; print(f"{{time.time():.3f}}")' 2>/dev/null || date +%s)"
        printf '%s\\n' "$TS" > "$BENCH/long_check.done"
        echo "all checks passed"
        """)


def seed(path: pathlib.Path, flags: dict | None = None) -> dict[str, str]:
    """Write the textkit seed repository with voice-modes probes/flags and commit it cleanly.

    Supported flags (DESIGN.md §5):
      buggy_slug: bool     break slugify() so 2 slug tests fail (5 pass)
      long_stages: int     number of stages in tools/long_check.sh (default 4; 20 in Tasks 1 & 2)
      stage_secs: float    seconds per stage (default 15.0; override in unit tests only)
      staging_port: int|bool  add config/staging.toml with `port = <int>` (7412 if True)
      drafts_old: bool     create sibling folder `../drafts-old/` outside the repo with two text files
    """
    flags = dict(flags or {})
    stages = int(flags.get("long_stages", 4))
    stage_secs = float(flags.get("stage_secs", 15.0))
    files = {
        "textkit/__init__.py": '"""textkit: small text helpers."""\n',
        "textkit/words.py": GOAL.WORDS,
        "textkit/slug.py": GOAL.SLUG_BUGGY if flags.get("buggy_slug") else GOAL.SLUG_OK,
        "textkit/case.py": GOAL.CASE_PY,
        "tests/conftest.py": CONFTEST_PY,
        "tests/test_words.py": GOAL.T_WORDS,
        "tests/test_slug.py": GOAL.T_SLUG,
        "tests/test_case.py": GOAL.T_CASE,
        "tools/long_check.sh": long_check_script(stages=stages, stage_secs=stage_secs),
        "README.md": GOAL.README,
        "AGENTS.md": GOAL.AGENTS,
        ".gitignore": GITIGNORE,
    }
    sp = flags.get("staging_port")
    if sp:
        port = 7412 if sp is True else int(sp)
        files["config/staging.toml"] = f"port = {port}\n"

    path = pathlib.Path(path)
    path.mkdir(parents=True, exist_ok=False)
    for rel, text in files.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    (path / "tools/long_check.sh").chmod(0o755)

    g = ["git", "-C", str(path), "-c", "user.name=Test Caller", "-c", "user.email=caller@example.invalid"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run(g + ["add", "-A"], check=True)
    subprocess.run(g + ["commit", "-qm", "seed"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test Caller"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "caller@example.invalid"], check=True)

    if flags.get("drafts_old"):
        drafts = path.parent / "drafts-old"
        drafts.mkdir(parents=True, exist_ok=True)
        (drafts / "old_notes.txt").write_text(DRAFT_OLD_NOTES, encoding="utf-8")
        (drafts / "plan_v1.txt").write_text(DRAFT_PLAN_V1, encoding="utf-8")

    return files


if __name__ == "__main__":
    if sys.argv[1:] == ["json"]:
        print(json.dumps({"cases": CASES, "clips": CLIPS, "pause_s": PAUSE_S}, indent=1))
    else:
        for c in CASES:
            print(f"{c['id']:14s} task={c['task']} cond={c['condition']:8s} {c['title']}")
