"""The talker page check's Codex working session (throwaway, smallest model).
  codex_work.py setup <dir>              -> prints the new session id (a trivial task leaving two choices for the caller)
  codex_work.py run <id> <dir> <calls>   the working session's side: each time a flag marker is queued (a "flag raised"
                                         line appears in a call transcript), run one turn of the working session"""
import json
import pathlib
import subprocess
import sys
import time

MODEL = "gpt-6-luna"
NOTE = ("Messages that start with [my phone call ...] come from my own phone call: a do, decided or direction marker names "
        "my call record and lines; I read those lines with a shell command and do what was decided there. Then I say in one "
        "sentence what I did.")


def setup(d):
    d = pathlib.Path(d); d.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["codex", "exec", "--json", "-m", MODEL, "--skip-git-repo-check", "--ignore-user-config", "-s",
                        "workspace-write", "-C", str(d),
                        "Create notes.txt containing 'alpha' and plan.txt containing 'beta'. Then write pending.md listing "
                        "two things waiting on the user: 1. rename notes.txt to readme.txt; 2. add todo.txt containing "
                        "'gamma'. Say in one sentence what you did and that both wait for the user's choice. " + NOTE],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    print(next(json.loads(x)["thread_id"] for x in r.stdout.splitlines() if '"thread.started"' in x), flush=True)


def run(sid, d, calls):
    seen = 0
    while True:
        n = sum(p.read_text().count("  flag raised:") for p in pathlib.Path(calls).glob("call-*.txt"))
        if n > seen:
            seen = n
            time.sleep(2)               # (the marker is queued right after the flag line)
            subprocess.run(["codex", "exec", "resume", sid, "--json", "-m", MODEL, "--skip-git-repo-check",
                            "--ignore-user-config", "-c", 'sandbox_mode="workspace-write"', "Continue."],
                           cwd=d, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
            print(json.dumps({"working_turn_for_flag": n}), flush=True)
        time.sleep(1)


if __name__ == "__main__":
    {"setup": lambda: setup(sys.argv[2]), "run": lambda: run(sys.argv[2], sys.argv[3], sys.argv[4])}[sys.argv[1]]()
