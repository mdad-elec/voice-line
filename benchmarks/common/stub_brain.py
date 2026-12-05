"""The one stub brain every stack gets (no model). Fixed timing, fixed replies.

    first token  STUB_FIRST_S after the request (default 0.300 s)
    then         one token (a word with its trailing space) every 1/STUB_TOKENS_PER_S s (default 20 tokens/s)
    the reply    STUB_REPLY_SENTENCES sentences from SENTENCES, in a fixed rotation (default 2)
    the pick-up  STUB_PICKUP_SENTENCES sentences (default 1), PICKUP first

Every request is logged as one JSON line to STUB_LOG (kind pickup|turn|other, the text the brain was handed, the time on
this process's monotonic clock): the hearing-accuracy measure reads what each stack handed its brain from there.
Stdlib only, so every stack's venv can import it.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import os
import threading
import time

FIRST_S = float(os.environ.get("STUB_FIRST_S", "0.3"))
TOKENS_PER_S = float(os.environ.get("STUB_TOKENS_PER_S", "20"))
REPLY_SENTENCES = int(os.environ.get("STUB_REPLY_SENTENCES", "2"))
PICKUP_SENTENCES = int(os.environ.get("STUB_PICKUP_SENTENCES", "1"))
LOG = os.environ.get("STUB_LOG", "")

PICKUP = "Hello, the test line is open and ready."
# Neutral made-up sentences (no orders, approvals or names), 8 to 11 words each.
SENTENCES = [
    "The blue kettle sits on the third shelf by the window.",
    "A small boat drifted past the old stone bridge at noon.",
    "Seven paper lanterns hung along the quiet garden path.",
    "The library clock chimed twice before the rain began.",
    "A green bicycle leaned against the bakery wall all morning.",
    "Two gray pigeons shared a crust of bread on the step.",
    "The orchard smelled of apples after the evening breeze.",
    "Fresh snow covered the hills behind the little station.",
    "A yellow kite climbed slowly over the sandy beach.",
    "The museum hall was cool and nearly empty that day.",
]

_rot = itertools.count()
_lock = threading.Lock()


def reply_text(kind: str) -> str:
    if kind == "pickup":
        n = PICKUP_SENTENCES
        return " ".join([PICKUP] + [SENTENCES[i % len(SENTENCES)] for i in range(n - 1)])
    with _lock:
        start = next(_rot)
    return " ".join(SENTENCES[(start + i) % len(SENTENCES)] for i in range(REPLY_SENTENCES))


def tokens(text: str) -> list[str]:
    w = text.split(" ")
    return [x + (" " if i < len(w) - 1 else "") for i, x in enumerate(w)]


def log(kind: str, text: str, stack: str = "", extra: dict | None = None) -> None:
    if not LOG:
        return
    row = {"t": time.monotonic(), "wall": time.time(), "kind": kind, "text": text, "stack": stack, **(extra or {})}
    with _lock, open(LOG, "a") as f:
        f.write(json.dumps(row) + "\n")


async def astream(kind: str):
    """Async generator of the reply's tokens with the fixed timing (cancel it to stop)."""
    toks = tokens(reply_text(kind))
    await asyncio.sleep(FIRST_S)
    gap = 1.0 / TOKENS_PER_S
    t0 = time.monotonic()
    for i, t in enumerate(toks):
        if i:
            await asyncio.sleep(max(0.0, t0 + i * gap - time.monotonic()))
        yield t


def stream(kind: str, stop: threading.Event | None = None):
    """Blocking generator of the same tokens with the same timing (for a subprocess stand-in)."""
    toks = tokens(reply_text(kind))
    t0 = time.monotonic() + FIRST_S
    for i, t in enumerate(toks):
        while time.monotonic() < t0 + i / TOKENS_PER_S:
            if stop is not None and stop.is_set():
                return
            time.sleep(0.005)
        if stop is not None and stop.is_set():
            return
        yield t
