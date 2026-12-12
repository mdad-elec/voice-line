"""search_sessions: find what any session said, was asked, ran or sent, across every CLI's transcripts, newest first.

Why (mdad 2026-12-12): asked to read out the latest Telegram message a trading session sent him, the line grepped a raw
tool-output file and could not; asked where the voice-identification work was, it said it could find none, though a
session had built and merged it the day before. A session's words are in its transcript: what it wrote, what it was
asked, and the full input of every tool call (a Telegram send is a shell command whose text is the message). This reads
those rows whole, matches every word of the query, and returns each hit with its session, time and a readable excerpt,
so the talker can quote the exact text or read that turn with read_session at=<time>."""
from __future__ import annotations

import json
import os
import time

READ_TAIL = 6 << 20         # the last 6 MB of a transcript are read (its recent weeks; older turns: read_session)
EXCERPT = 700
PER_SESSION = 2
SKIP_TYPES = ("api-request", "attachment", "file-history", "summary", "system")   # (raw request copies and bookkeeping)


def _texts(row):
    """A transcript row (any CLI's JSON) -> [(who, text)]: prose, prompts, and tool-call inputs in full."""
    out = []
    m = row.get("message") if isinstance(row.get("message"), dict) else {}
    c = m.get("content", row.get("content"))
    role = row.get("type") or row.get("role") or row.get("source") or ""
    if isinstance(c, str):
        out.append((role, c))
    elif isinstance(c, list):
        for b in c:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text":
                out.append((role, b.get("text", "")))
            elif t == "tool_use":
                out.append(("tool call " + str(b.get("name", "")), json.dumps(b.get("input"), ensure_ascii=False)))
            elif t == "tool_result":
                rc = b.get("content")
                rc = " ".join(x.get("text", "") for x in rc if isinstance(x, dict)) if isinstance(rc, list) else str(rc or "")
                out.append(("tool result", rc))
    for tc in row.get("tool_calls") or []:           # (Antigravity steps)
        if isinstance(tc, dict):
            out.append(("tool call " + str(tc.get("name") or tc.get("tool_name") or ""),
                        json.dumps(tc.get("args") or tc.get("arguments") or {}, ensure_ascii=False)))
    if not out:
        for k in ("text", "prompt", "output", "summary"):
            if isinstance(row.get(k), str):
                out.append((role, row[k]))
    return out


def _when(row, fallback):
    """The row's own time, in local time (transcripts write UTC with a Z, or an offset)."""
    from datetime import datetime
    for k in ("timestamp", "created_at", "time", "ts"):
        v = row.get(k)
        if isinstance(v, str) and len(v) >= 19:
            try:
                return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                return v[:19].replace("T", " ")
    return fallback


def _excerpt(text, words):
    low = text.lower()
    i = min((low.find(w) for w in words if low.find(w) >= 0), default=0)
    start = max(0, i - EXCERPT // 3)
    s = " ".join(text[start:start + EXCERPT].split())
    return ("…" if start else "") + s + ("…" if start + EXCERPT < len(text) else "")


def files(orch, since_s):
    """-> [(cli, sid, path)] of every session transcript written to within since_s."""
    cut = time.time() - since_s
    out = []
    for cli, store in orch.stores.items():
        try:
            ps = store.paths() or {}
        except Exception:  # noqa: BLE001
            continue
        for sid, v in ps.items():
            path = v[0] if isinstance(v, tuple) else v
            if cli == "agy" and hasattr(store, "step_log"):
                path = store.step_log(sid) or path
            try:
                if path and os.path.getmtime(path) >= cut:
                    out.append((cli, sid, path))
            except OSError:
                continue
    return out


def search(orch, query, since_s=2 * 86400, limit=8):
    words = [w for w in (query or "").lower().split() if w]
    if not words:
        return "what to search for? give a few words that the text would contain."
    hits = []
    for cli, sid, path in files(orch, since_s):
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                if size > READ_TAIL:
                    f.seek(size - READ_TAIL)
                    f.readline()
                data = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(path)))
        for line in data.splitlines():
            low = line.lower()
            if not all(w in low for w in words):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or str(row.get("type", "")).startswith(SKIP_TYPES):
                continue
            for who, text in _texts(row):
                if text and all(w in text.lower() for w in words):
                    hits.append((_when(row, mtime), cli, sid, who, _excerpt(text, words)))
                    break
    if not hits:
        return f"nothing in the sessions of the last {since_s / 86400:g} days contains all of: {' '.join(words)}."
    hits.sort(key=lambda h: h[0], reverse=True)
    per, kept = {}, []
    for h in hits:                          # (at most PER_SESSION per session, so one busy transcript does not hide the rest)
        n = per.get(h[2], 0)
        if n < PER_SESSION:
            per[h[2]] = n + 1
            kept.append(h)
    hits = kept
    out = [f"{len(hits)} match{'es' if len(hits) != 1 else ''}, newest first"
           + (f" (the {limit} newest shown)" if len(hits) > limit else "") + ":"]
    for when, cli, sid, who, ex in hits[:limit]:
        out.append(f"- {orch.handle(cli, sid)} · {when} · {who}: {ex}")
    out.append("(times are the transcript's own; read_session <session> at=<time> reads that turn whole.)")
    return "\n".join(out)
