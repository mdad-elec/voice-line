"""What the line heard, said and did: the call records (state/calls/call-*.txt) as rows for the /calls page, and what the
line's own work is doing now. Read only; the records are written by call_record.CallRecord, one event per line:

    HH:MM:SS.mmmZ  <what>: <text>
"""
from __future__ import annotations

import pathlib
import re

from . import page_state as P

ROW = re.compile(r"^(\d\d:\d\d:\d\d(?:\.\d+)?Z)  ([^:]+): ?(.*)$")
KINDS = {"I heard": "heard", "I also heard": "heard-alt", "I said": "said", "I did not say": "unsaid",
         "I was cut before saying": "cut", "my tool": "tool", "update from the computer": "update",
         "update entry": "update-entry", "update not delivered": "update-entry", "fault": "fault", "timing": "timing"}
CALL_FILE = re.compile(r"^call-(\d{8}T\d{6}Z)-([A-Za-z0-9]+)\.txt$")
LIST_MAX = 30
ROWS_MAX = 2000


def calls(calls_dir, limit=LIST_MAX):
    """-> [{call, started, size, heard, said}] newest first."""
    out = []
    d = pathlib.Path(calls_dir)
    if not d.is_dir():
        return out
    for p in sorted(d.glob("call-*.txt"), reverse=True)[:limit]:
        m = CALL_FILE.match(p.name)
        if not m:
            continue
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        out.append({"call": m.group(2), "started": m.group(1), "ended": "  call: ended" in text,
                    "heard": text.count("  I heard: "), "said": text.count("  I said: "),
                    "first": _first_heard(text)})
    return out


def _first_heard(text):
    for ln in text.splitlines():
        m = ROW.match(ln)
        if m and m.group(2) == "I heard":
            return P.mask(m.group(3))[:80]
    return ""


def rows(calls_dir, call):
    """-> [{at, kind, what, text}] of one call's record, or None when there is no such call."""
    if not re.fullmatch(r"[A-Za-z0-9]+", call or ""):
        return None
    ps = list(pathlib.Path(calls_dir).glob(f"call-*-{call}.txt"))
    if not ps:
        return None
    out = []
    try:
        lines = ps[0].read_text(errors="replace").splitlines()
    except OSError:
        return None
    for ln in lines[-ROWS_MAX:]:
        m = ROW.match(ln)
        if not m:
            continue
        what = m.group(2).strip()
        out.append({"at": m.group(1), "kind": KINDS.get(what, "event"), "what": what, "text": P.mask(m.group(3))})
    return out


def work(orch):
    """What the line's own work is doing now: the sessions it runs (in the background, no window) and the sessions it
    sent to on this call, with where each is and how to open it; and what it knew at the last pick-up."""
    if orch is None:
        return {"runs": [], "news": []}
    with orch.mu:
        runs = list(orch.runs.items())
        driven = [k for k in getattr(orch, "driven", ()) if k not in orch.runs]
    out = []
    for (cli, sid), run in runs:
        if not sid or not isinstance(sid, str):
            continue
        try:
            how, opener = orch.where(cli, sid)
        except Exception:  # noqa: BLE001
            how, opener = "", ""
        out.append({"session": orch.handle(cli, sid), "title": _title(orch, cli, sid), "cli": cli,
                    "state": "running" if run.alive() else "ended", "tools": run.tools,
                    "said": P.mask(run.texts[-1])[:300] if run.texts else "", "where": how, "open": opener,
                    "waiting": bool(run.asks)})
    for cli, sid in driven:
        try:
            how, opener = orch.where(cli, sid)
        except Exception:  # noqa: BLE001
            how, opener = "", ""
        out.append({"session": orch.handle(cli, sid), "title": _title(orch, cli, sid), "cli": cli, "state": "sent to",
                    "tools": None, "said": "", "where": how, "open": opener, "waiting": False})
    dg = getattr(orch, "digester", None)
    news = [P.mask(x) for x in (getattr(dg, "last_head", None) or [])]
    return {"runs": out, "news": news}


def _title(orch, cli, sid):
    try:
        return orch.title_of(f"{cli}:{sid}") or sid
    except Exception:  # noqa: BLE001
        return sid
