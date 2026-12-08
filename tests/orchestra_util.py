"""Shared by the orchestra tests: the fake CLIs as executables on a temporary bin folder, and a wait."""
import json
import os
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
FAKE = HERE / "fake_cli.py"


def fake_bin(folder):
    """-> {cli: path of an executable that runs tests/fake_cli.py as that CLI}."""
    folder = pathlib.Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for cli in ("claude", "codex", "opencode", "agy", "gemini"):
        p = folder / cli
        p.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" {cli} "$@"\n')
        p.chmod(0o755)
        out[cli] = str(p)
    return out


def wait(cond, secs=10.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def logged(path):
    try:
        return [json.loads(x) for x in pathlib.Path(path).read_text().splitlines() if x.strip()]
    except FileNotFoundError:
        return []


def env_log(path):
    os.environ["FAKE_CLI_LOG"] = str(path)
