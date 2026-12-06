"""The setup's self-test: does a message reach a Claude Code session the way the line sends one, queued and steered?

A throwaway headless session in an empty temporary folder, never saved (--no-session-persistence), on the model given (the
cheapest): a first message that runs a short shell command, then, while that runs, one message with no priority (the CLI
queues it: docs/cli-commands.md) and one with priority "now" (it steers). Each is confirmed by the CLI's own replay of the
message as it takes it in (--replay-user-messages), not by what the model answers.

    run(cli, model) -> (ok, [lines to show])"""
from __future__ import annotations

import json
import queue
import subprocess
import tempfile
import threading
import time

FIRST = "Run the shell command `sleep 6`, then reply with the single word ONE."
QUEUED = "voice-line self-test, queued: reply with the single word TWO."
STEERED = "voice-line self-test, steered: reply with the single word THREE."


def command(cli, model):
    cli = [cli] if isinstance(cli, str) else list(cli)
    return cli + ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                  "--replay-user-messages", "--no-session-persistence", "--model", model, "--tools", "Bash",
                  "--allowedTools", "Bash(sleep:*)", "--setting-sources", ""]


def _msg(text, priority=None):
    m = {"type": "user", "message": {"role": "user", "content": text}}
    if priority:
        m["priority"] = priority
    return json.dumps(m) + "\n"


def run(cli, model, timeout=90.0, first_wait=30.0):
    """first_wait: at most this long for the first message's tool call to start before the other two are sent."""
    lines, seen = [], queue.Queue()
    with tempfile.TemporaryDirectory(prefix="voice-line-selftest-") as folder:
        try:
            p = subprocess.Popen(command(cli, model), cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            return False, [f"could not start {cli}: {e}"]

        def read():
            for raw in p.stdout:
                try:
                    seen.put(json.loads(raw))
                except ValueError:
                    continue
        threading.Thread(target=read, daemon=True).start()
        replayed, end = [], time.monotonic() + timeout

        def until(pred, limit):
            while time.monotonic() < limit:
                try:
                    e = seen.get(timeout=0.2)
                except queue.Empty:
                    continue
                if e.get("type") == "user" and e.get("isReplay"):
                    c = (e.get("message") or {}).get("content")
                    replayed.append(c if isinstance(c, str) else json.dumps(c))
                if pred(e):
                    return True
            return False
        try:
            p.stdin.write(_msg(FIRST))
            p.stdin.flush()
            until(lambda e: e.get("type") == "assistant" and any(
                b.get("type") == "tool_use" for b in (e.get("message") or {}).get("content") or []),
                time.monotonic() + first_wait)
            p.stdin.write(_msg(QUEUED))
            p.stdin.flush()
            time.sleep(0.5)
            p.stdin.write(_msg(STEERED, "now"))
            p.stdin.flush()
            until(lambda e: QUEUED in replayed and STEERED in replayed, end)
        except (BrokenPipeError, OSError) as e:
            lines.append(f"the session stopped early: {type(e).__name__}")
        finally:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
    ok = True
    for label, text in (("queued", QUEUED), ("steered", STEERED)):
        got = text in replayed
        ok &= got
        lines.append(f"{label} message: {'confirmed (the CLI took it in)' if got else 'not confirmed'}")
    return ok, lines
