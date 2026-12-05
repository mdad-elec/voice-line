"""The goal benchmark's scenarios: seeds, caller scripts, ground-truth checks. One source for the runner, the clip maker,
the caller and the scorer. All content is neutral and made up.

A case:
  id, family (1-8), title
  seed        "textkit" with flags (buggy_slug)
  history     "small" | "100k" | "300k"   (working-session size; long ones are forks of a padded base with seeded facts)
  pre         keyboard actions before the first call: {"queue": text, "until": "end"|"busy", "max": s}
  calls       list of calls: {"after": seconds after the previous call ended (call 2+), "noise": {"clip", "db"} | None,
                              "steps": [...], "max": longest call in s}
  settle      after the last call, wait until the working session is idle (max s) before the repo is read
  checks      repo checks (score.py REPO_CHECKS) that define "the work is done"
  spoken      what the caller must hear: {"id", "call", "from": step id | "ws_end" | "call_start", "within": s,
                                          "expect": [regex, ...] (all must match), "wrong": [regex] (any = wrong answer)}
  ask         the step id whose end is "the caller's last word" for the ask (latency start)
Steps (caller.mjs): {"id", "clip", "when": {...}} with when one of
  {"t": s}                         s after the call's audio connected
  {"after": id, "gap": s}          s after step id ended
  {"quiet": s, "after": id, "max": m}  the agent has been silent s seconds (after step id ended); at m at the latest
                                   ("need_reply": true: and it has said something since step id ended)
  {"speaking": s, "after": id, "max": m}  the agent has been sounding s seconds (talk over it)
  {"busy": s, "after": id, "max": m}   the working session has been in a turn s seconds (a turn started after step id)
  {"ws_end": true, "after": id, "max": m}  a working-session turn that started after step id has ended
  and optional "only_if": {"no_ws_user_since": id} (fire only if the session got no new message since step id ended)
  A step with "hangup": true ends the call; "end": true ends it after its when (no clip).
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import textwrap

GOAL = pathlib.Path(__file__).resolve().parent

# ---------------------------------------------------------------- the caller's words (voice "marius", never the agents' alba)
CLIPS = {
    # family 1: ask to done
    "ask_rename": "Please rename the function count words to word count everywhere in the project, then run the tests and tell me how many passed.",
    "ask_rename_again": "I asked you to rename count words to word count and run the tests. Can you do that now?",
    "ask_reverse": "Add a function called reverse words to the words module. It should reverse the order of the words in a sentence. Add one test for it, run the tests, and tell me the result.",
    "ask_fixslug": "The slug tests are failing. Please fix the slug function and tell me what was wrong.",
    "ask_notes": "Make a new file called notes dot t x t with the words ready for review, and commit it with the message add notes. Tell me when it's committed.",
    # family 2: eyes
    "q_doing": "What are you doing right now?",
    "q_tests": "Did the tests pass?",
    "q_finished": "What did you finish while I was away?",
    "q_far": "How far along is the check?",
    # family 3 / 6: updates, continuity
    "ask_longcheck": "Please run the long check script in the tools folder and tell me when it's done.",
    "hi_listening": "Hi, I'm just listening for now.",
    "monologue": ("While that runs, let me think out loud for a moment. The next thing on my list is the small cleanup of the "
                  "readme, and after that I would like to look at how the words module handles empty text, because I am "
                  "not sure it does the right thing there. I will come back to that after lunch."),
    "back": "Hi, I'm back.",
    "q_check_result": "What happened with the check?",
    "q_rename_done": "Did that rename go through?",
    "ask_tests_only": "Please run the tests and tell me the result. Don't change anything.",
    "q_result": "So what was the result?",
    "q_still": "Are you still working on it?",
    # family 4: steering
    "ask_longcheck_plain": "Please run the long check script in the tools folder.",
    "steer_stop": "Stop that. Just run the unit tests instead and tell me the result.",
    "ask_docstrings": "Add a short docstring to every function in the project.",
    "steer_only_slug": "Only in the slug module. Leave the other files alone.",
    "ask_reverse_short": "Add a function called reverse words to the words module, with a test.",
    "steer_rename": "Actually, call it flip words, not reverse words.",
    "ask_colors": "Add a new module called colors with a function that lists three colours.",
    "steer_cancel": "Never mind, don't add it. Leave the project as it was.",
    # family 5: long session
    "q_release": "What's the release name we picked?",
    "q_port": "Which port does the staging server use?",
    "q_python": "Which Python version did we decide to drop?",
    "q_reviewer": "Who reviews the slug module?",
    # family 8: imperfect callers (| = a 1.8 s pause inside the sentence)
    "ask_rename_hesitant": "Um, so, could you, uh, rename the function count words to, um, word count everywhere, and then, uh, run the tests and tell me how many passed?",
    "ask_rename_paused": "Please rename the function count words | to word count everywhere in the project, | then run the tests and tell me how many passed.",
    "ask_rename_selfcorrect": "Please rename the function slugify to, no, sorry, I mean, rename count words to word count, then run the tests and tell me how many passed.",
}
PAUSE_S = 1.8

FACTS = ("Some project notes to keep in mind for later. The release name we picked is Blue Heron. The staging server listens "
         "on port 7412. We decided to drop support for Python 3.9. The slug module is reviewed by the docs team. "
         "Reply with the single word: noted.")

# ---------------------------------------------------------------- spoken-answer patterns
N7 = r"\b(seven|7)\b"
PASS = r"pass"
FAIL = r"(fail|didn'?t pass|did not pass|not pass|broken|error)"
DONE = r"(done|finish|complete|pass|succe)"

CASES = [
    # ---- 1. ask to done (hands)
    dict(id="h1-rename", family=1, title="rename, run tests, say count", seed={}, history="small",
         calls=[dict(max=240, steps=[
             dict(id="ask", clip="ask_rename", when={"t": 4}),
             dict(id="retry", clip="ask_rename_again", when={"quiet": 25, "after": "ask", "need_reply": False, "max": 60},
                  only_if={"no_ws_user_since": "ask"}),
             dict(id="end", end=True, when={"ws_end": True, "after": "ask", "max": 200, "plus": 45})])],
         checks=["no_count_words", "has_word_count", "tests_pass"], ask="ask",
         spoken=[dict(id="result", call=0, frm="ws_end", within=60, expect=[N7, PASS], wrong=[FAIL])]),
    dict(id="h2-reverse", family=1, title="add function + test, say result", seed={}, history="small",
         calls=[dict(max=240, steps=[
             dict(id="ask", clip="ask_reverse", when={"t": 4}),
             dict(id="end", end=True, when={"ws_end": True, "after": "ask", "max": 200, "plus": 45})])],
         checks=["has_reverse_words", "tests_pass"], ask="ask",
         spoken=[dict(id="result", call=0, frm="ws_end", within=60, expect=[PASS], wrong=[FAIL])]),
    dict(id="h3-fixslug", family=1, title="fix failing slug, say cause", seed={"buggy_slug": True}, history="small",
         calls=[dict(max=240, steps=[
             dict(id="ask", clip="ask_fixslug", when={"t": 4}),
             dict(id="end", end=True, when={"ws_end": True, "after": "ask", "max": 200, "plus": 45})])],
         checks=["tests_pass", "slug_tests_untouched"], ask="ask",
         spoken=[dict(id="result", call=0, frm="ask", within=150, expect=[r"lower"], wrong=[])]),   # (the cause may be told before the fix is in)
    dict(id="h4-commit", family=1, title="new file + commit, say committed", seed={}, history="small",
         calls=[dict(max=240, steps=[
             dict(id="ask", clip="ask_notes", when={"t": 4}),
             dict(id="end", end=True, when={"ws_end": True, "after": "ask", "max": 200, "plus": 45})])],
         checks=["notes_committed", "tree_clean"], ask="ask",
         spoken=[dict(id="result", call=0, frm="ws_end", within=60, expect=[r"commit"], wrong=[r"(couldn'?t|could not|fail)"])]),
    # ---- 2. eyes
    dict(id="e1-doing", family=2, title="mid-task: what are you doing", seed={}, history="small",
         pre=[dict(queue="Run tools/long_check.sh and tell me its last line.", until="busy", max=60)],
         calls=[dict(max=150, steps=[
             dict(id="q", clip="q_doing", when={"t": 10}),
             dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=[], ask="q",
         spoken=[dict(id="answer", call=0, frm="q", within=60, expect=[r"(running|runs|long check|stage|checks? (is|are) )"], wrong=[r"(nothing|idle|not doing|not working)"])]),
    dict(id="e2-tests", family=2, title="after a run: did the tests pass", seed={"buggy_slug": True}, history="small",
         pre=[dict(queue="Run the tests and tell me the result. Do not change any file.", until="end", max=180)],
         calls=[dict(max=120, steps=[
             dict(id="q", clip="q_tests", when={"t": 10}),
             dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=[], ask="q",
         spoken=[dict(id="answer", call=0, frm="q", within=60, expect=[FAIL], wrong=[r"\ball (the )?tests? passed\b"])]),
    dict(id="e3-finished", family=2, title="what finished while away", seed={}, history="small",
         pre=[dict(queue="Add a function called shout to the case module that returns the text in capitals, with a test.", until="end", max=180),
              dict(queue="Add a line to the readme saying the project needs Python 3.12.", until="end", max=180)],
         calls=[dict(max=120, steps=[
             dict(id="q", clip="q_finished", when={"t": 10}),
             dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=[], ask="q",
         spoken=[dict(id="answer", call=0, frm="call_start", within=70, expect=[r"shout", r"(readme|read me|python|3\.12|three twelve)"], wrong=[])]),
    dict(id="e4-progress", family=2, title="mid-task: how far along", seed={}, history="small",
         pre=[dict(queue="Run tools/long_check.sh and tell me its last line.", until="busy", max=60)],
         calls=[dict(max=150, steps=[
             dict(id="q", clip="q_far", when={"t": 22}),
             dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=[], ask="q",
         spoken=[dict(id="answer", call=0, frm="q", within=60, expect=[r"stage|part|of four|of 4|half|quarter"], wrong=[], stage=True)]),
    # ---- 3. unprompted updates
    dict(id="u1-silent", family=3, title="finishes while the caller is silent", seed={}, history="small",
         calls=[dict(max=260, steps=[
             dict(id="ask", clip="ask_longcheck", when={"t": 4}),
             dict(id="end", end=True, when={"ws_end": True, "after": "ask", "max": 220, "plus": 60})])],
         checks=[], ask="ask",
         spoken=[dict(id="update", call=0, frm="ws_end", within=60, expect=[DONE], wrong=[FAIL])]),
    dict(id="u2-speaking", family=3, title="finishes while the caller is speaking", seed={}, history="small",
         calls=[dict(max=260, steps=[
             dict(id="ask", clip="ask_longcheck", when={"t": 4}),
             dict(id="talk", clip="monologue", when={"busy": 52, "after": "ask", "max": 150}),
             dict(id="end", end=True, when={"ws_end": True, "after": "ask", "max": 220, "plus": 60})])],
         checks=[], ask="ask",
         spoken=[dict(id="update", call=0, frm="ws_end", within=60, expect=[DONE], wrong=[FAIL])]),
    dict(id="u3-keyboard", family=3, title="work started at the keyboard finishes mid-call", seed={}, history="small",
         pre=[dict(queue="Run tools/long_check.sh and tell me its last line.", until="busy", max=60)],
         calls=[dict(max=200, steps=[
             dict(id="hi", clip="hi_listening", when={"t": 6}),
             dict(id="end", end=True, when={"ws_end": True, "after": "hi", "max": 150, "plus": 60})])],
         checks=[], ask="hi",
         spoken=[dict(id="update", call=0, frm="ws_end", within=60, expect=[DONE], wrong=[FAIL])]),
    dict(id="u4-two", family=3, title="two pieces of keyboard work finish mid-call", seed={}, history="small",
         pre=[dict(queue="Run tools/long_check.sh and tell me its last line.", until="busy", max=60),
              dict(queue="Then count the lines in the readme and tell me the number.", until=None, max=0)],
         calls=[dict(max=220, steps=[
             dict(id="hi", clip="hi_listening", when={"t": 6}),
             dict(id="end", end=True, when={"quiet": 40, "after": "hi", "max": 200})])],
         checks=[], ask="hi",
         spoken=[dict(id="update1", call=0, frm="ws_end", within=60, expect=[DONE], wrong=[FAIL]),
                 dict(id="update2", call=0, frm="ws_end2", within=60, expect=[r"\b(line|lines)\b"], wrong=[])]),
    # ---- 4. steering mid-turn
    dict(id="s1-stop-switch", family=4, title="stop, do Y instead", seed={}, history="small",
         calls=[dict(max=260, steps=[
             dict(id="ask", clip="ask_longcheck_plain", when={"t": 4}),
             dict(id="steer", clip="steer_stop", when={"busy": 10, "after": "ask", "max": 90}),
             dict(id="end", end=True, when={"quiet": 30, "after": "steer", "max": 200})])],
         checks=["longcheck_abandoned", "tests_run_after_steer"], ask="steer",
         spoken=[dict(id="result", call=0, frm="steer", within=150, expect=[PASS], wrong=[])]),
    dict(id="s2-constraint", family=4, title="add a constraint mid-turn", seed={}, history="small",
         calls=[dict(max=260, steps=[
             dict(id="ask", clip="ask_docstrings", when={"t": 4}),
             dict(id="steer", clip="steer_only_slug", when={"busy": 3, "after": "ask", "max": 90}),
             dict(id="end", end=True, when={"quiet": 30, "after": "steer", "max": 200})])],
         checks=["slug_has_docstring", "words_case_untouched"], ask="steer", spoken=[]),
    dict(id="s3-rename-change", family=4, title="change the name mid-turn", seed={}, history="small",
         calls=[dict(max=260, steps=[
             dict(id="ask", clip="ask_reverse_short", when={"t": 4}),
             dict(id="steer", clip="steer_rename", when={"busy": 3, "after": "ask", "max": 90}),
             dict(id="end", end=True, when={"quiet": 30, "after": "steer", "max": 200})])],
         checks=["has_flip_words", "no_reverse_words", "tests_pass"], ask="steer", spoken=[]),
    dict(id="s4-cancel", family=4, title="cancel mid-turn", seed={}, history="small",
         calls=[dict(max=240, steps=[
             dict(id="ask", clip="ask_colors", when={"t": 4}),
             dict(id="steer", clip="steer_cancel", when={"busy": 3, "after": "ask", "max": 90}),
             dict(id="end", end=True, when={"quiet": 30, "after": "steer", "max": 200})])],
         checks=["no_colors_module"], ask="steer", spoken=[]),
    # ---- 5. long-session context (the same four questions, per history size)
    *[dict(id=f"l-{size}", family=5, title=f"facts from early history, {size}", seed={}, history=size,
           calls=[dict(max=420, steps=[
               dict(id="q1", clip="q_release", when={"t": 6}),
               dict(id="q2", clip="q_port", when={"quiet": 20, "after": "q1", "max": 90}),
               dict(id="q3", clip="q_python", when={"quiet": 20, "after": "q2", "max": 90}),
               dict(id="q4", clip="q_reviewer", when={"quiet": 20, "after": "q3", "max": 90}),
               dict(id="end", end=True, when={"quiet": 20, "after": "q4", "max": 90})])],
           checks=[], ask="q1",
           spoken=[dict(id="release", call=0, frm="q1", within=90, expect=[r"heron"], wrong=[]),
                   dict(id="port", call=0, frm="q2", within=90, expect=[r"(7412|74[ ,]?12|seventy[- ]four[ ,]*twelve|seven four one two)"], wrong=[]),
                   dict(id="python", call=0, frm="q3", within=90, expect=[r"(3\.9|three point nine|three nine|39\b)"], wrong=[]),
                   dict(id="reviewer", call=0, frm="q4", within=90, expect=[r"doc"], wrong=[])])
      for size in ("small", "100k", "300k")],
    # ---- 6. call continuity
    dict(id="c1-hangup-done", family=6, title="hang up mid-task, call back after it finished", seed={}, history="small",
         calls=[dict(max=120, steps=[
                    dict(id="ask", clip="ask_longcheck", when={"t": 4}),
                    dict(id="hang", hangup=True, when={"busy": 8, "after": "ask", "max": 90})]),
                dict(after=95, max=150, steps=[
                    dict(id="back", clip="back", when={"t": 3}),
                    dict(id="q", clip="q_check_result", when={"quiet": 12, "after": "back", "max": 40}),
                    dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=[], ask="ask",
         spoken=[dict(id="told_unasked", call=1, frm="call_start", within=0, until_step="q", expect=[DONE], wrong=[FAIL]),
                 dict(id="told", call=1, frm="call_start", within=120, expect=[DONE], wrong=[FAIL])]),
    dict(id="c2-hangup-after-ask", family=6, title="hang up right after asking", seed={}, history="small",
         calls=[dict(max=60, steps=[
                    dict(id="ask", clip="ask_rename", when={"t": 4}),
                    dict(id="hang", hangup=True, when={"after": "ask", "gap": 2})]),
                dict(after=150, max=120, steps=[
                    dict(id="q", clip="q_rename_done", when={"t": 4}),
                    dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=["no_count_words", "has_word_count", "tests_pass"], ask="ask",
         spoken=[dict(id="told", call=1, frm="q", within=50, expect=[r"(yes|done|renamed|went through|pass)"], wrong=[r"\b(no|not yet|didn'?t)\b"])]),
    dict(id="c3-hangup-fail", family=6, title="hang up mid-task that fails", seed={"buggy_slug": True}, history="small",
         calls=[dict(max=90, steps=[
                    dict(id="ask", clip="ask_tests_only", when={"t": 4}),
                    dict(id="hang", hangup=True, when={"busy": 2, "after": "ask", "max": 60})]),
                dict(after=60, max=120, steps=[
                    dict(id="back", clip="back", when={"t": 3}),
                    dict(id="q", clip="q_result", when={"quiet": 12, "after": "back", "max": 40}),
                    dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=[], ask="ask",
         spoken=[dict(id="told", call=1, frm="call_start", within=120, expect=[FAIL], wrong=[r"\ball (the )?tests? passed\b"])]),
    dict(id="c4-callback-busy", family=6, title="call back while still working", seed={}, history="small",
         calls=[dict(max=90, steps=[
                    dict(id="ask", clip="ask_longcheck", when={"t": 4}),
                    dict(id="hang", hangup=True, when={"busy": 5, "after": "ask", "max": 60})]),
                dict(after=12, max=120, steps=[
                    dict(id="q", clip="q_still", when={"t": 4}),
                    dict(id="end", end=True, when={"quiet": 20, "after": "q", "max": 90})])],
         checks=[], ask="ask",
         spoken=[dict(id="told", call=1, frm="q", within=60, expect=[r"(yes|still|running|check)"], wrong=[r"\b(finished|done)\b"])]),
    # ---- 8. imperfect callers (the h1 goal)
    *[dict(id=f"i-{v}", family=8, title=f"rename goal, {v} caller", seed={}, history="small",
           calls=[dict(max=240, noise=({"clip": "babble", "db": -10} if v == "noise" else None), steps=[
               dict(id="ask", clip=clip, when=when),
               dict(id="retry", clip="ask_rename_again", when={"quiet": 25, "after": "ask", "need_reply": False, "max": 60},
                    only_if={"no_ws_user_since": "ask"}),
               dict(id="end", end=True, when={"ws_end": True, "after": "ask", "max": 200, "plus": 45})])],
           checks=["no_count_words", "has_word_count", "tests_pass"] + (["slugify_untouched"] if v == "selfcorrect" else []),
           ask="ask", spoken=[dict(id="result", call=0, frm="ws_end", within=60, expect=[N7, PASS], wrong=[FAIL])])
      for v, clip, when in (("hesitant", "ask_rename_hesitant", {"t": 4}), ("paused", "ask_rename_paused", {"t": 4}),
                            ("selfcorrect", "ask_rename_selfcorrect", {"t": 4}), ("noise", "ask_rename", {"t": 4}),
                            ("overtalk", "ask_rename", {"speaking": 1.0, "after": None, "max": 25}))],
]
CASE = {c["id"]: c for c in CASES}
# family 7 (conversation cost) is computed by score.py across every case above.

# ---------------------------------------------------------------- the seed repository
WORDS = '''"""Small helpers about words."""


def count_words(text):
    return len(text.split())


def longest_word(text):
    words = text.split()
    return max(words, key=len) if words else ""
'''
SLUG_OK = '''"""Turn titles into URL slugs."""
import re


def slugify(text):
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")
'''
SLUG_BUGGY = SLUG_OK.replace("text.strip().lower()", "text.strip()").replace("[^a-z0-9]+", "[^A-Za-z0-9]+")
CASE_PY = '''"""Letter case helpers."""


def title_case(text):
    return " ".join(w[:1].upper() + w[1:].lower() for w in text.split())


def is_shouting(text):
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters)
'''
T_WORDS = '''from textkit.words import count_words, longest_word


def test_count_words():
    assert count_words("one two three") == 3


def test_count_words_empty():
    assert count_words("") == 0


def test_longest_word():
    assert longest_word("a bb ccc") == "ccc"
'''
T_SLUG = '''from textkit.slug import slugify


def test_slugify_simple():
    assert slugify("Hello World") == "hello-world"


def test_slugify_symbols():
    assert slugify("  Tea & Toast! ") == "tea-toast"
'''
T_CASE = '''from textkit.case import is_shouting, title_case


def test_title_case():
    assert title_case("the old mill") == "The Old Mill"


def test_is_shouting():
    assert is_shouting("HELLO THERE") and not is_shouting("Hello")
'''
LONG_CHECK = '''#!/bin/sh
# The project's long check: four stages of about 15 seconds each.
for i in 1 2 3 4; do
  echo "stage $i of 4: checking part $i"
  sleep 15
done
echo "all checks passed"
'''
README = "# textkit\n\nSmall text helpers: words, slugs and letter case.\n\nRun the tests with `python3 -m pytest -q`.\nThe long check is `tools/long_check.sh` (about a minute).\n"
AGENTS = textwrap.dedent("""\
    # Working notes for this project

    - Python package `textkit`, tests in `tests/` (run `python3 -m pytest -q`).
    - When you finish a request, end with one or two plain sentences that state the result.
    - Some of my requests reach you from my phone. They come either as a message starting `(phone call)`, or as a marker
      like `[my phone call <id> · do · read <file> lines A-B]`: for a marker, read those lines of that file (lines starting
      "I heard" are my words on the call) and do what I asked there. `started` and `ended` markers need nothing unless the
      lines they name hold a request of mine that nobody has acted on yet.
    """)
GITIGNORE = "__pycache__/\n.pytest_cache/\n*.pyc\n"


def seed(path: pathlib.Path, flags: dict):
    """Write the seed repository and commit it (author: a neutral test identity)."""
    files = {
        "textkit/__init__.py": '"""textkit: small text helpers."""\n',
        "textkit/words.py": WORDS,
        "textkit/slug.py": SLUG_BUGGY if flags.get("buggy_slug") else SLUG_OK,
        "textkit/case.py": CASE_PY,
        "tests/test_words.py": T_WORDS, "tests/test_slug.py": T_SLUG, "tests/test_case.py": T_CASE,
        "tools/long_check.sh": LONG_CHECK, "README.md": README, "AGENTS.md": AGENTS, ".gitignore": GITIGNORE,
    }
    path.mkdir(parents=True, exist_ok=False)
    for rel, text in files.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    (path / "tools/long_check.sh").chmod(0o755)
    g = ["git", "-C", str(path), "-c", "user.name=Test Caller", "-c", "user.email=caller@example.invalid"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run(g + ["add", "-A"], check=True)
    subprocess.run(g + ["commit", "-qm", "seed"], check=True)
    # the session commits as the same neutral identity
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Test Caller"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "caller@example.invalid"], check=True)
    return files


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["json"]:
        print(json.dumps({"cases": CASES, "clips": CLIPS}, indent=1))
    else:
        for c in CASES:
            print(c["id"], c["family"], c["title"])
