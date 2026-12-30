"""Persistent cross-call caller memory, standing directives, and compact call continuity.

Replaces raw multi-paragraph call transcript dumps with:
  1. Durable caller memory (<state>/orchestra/memory.json, mode 0600):
       - ignore:     topics/workstreams the caller asked to ignore or defer (digest news & watch collapse them
                     into a brief heads-up asking whether to get back on them or keep ignoring them)
       - preference: standing preferences across calls (style, reporting habits, workflow rules)
       - note:       cross-call open threads, decisions, or commitments (soft 14-day TTL unless refreshed)
  2. Conservative deterministic fallback sync from completed call transcripts (`sync_calls`) so explicit
     caller directives like "ignore the fleet work" or "get back on the trading work" persist even if the
     talker did not invoke `manage_memory` during the call.
  3. Compact last-call continuity (`compact_last_call`): a few clipped lines of what the caller asked and
     the closing exchange instead of dumping 30 raw verbose transcript lines into pick-up.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import threading
import time
import uuid

KINDS = ("ignore", "preference", "note")
MAX_ENTRIES = 40
NOTE_TTL_S = 14 * 86400
MAX_SCANNED_CALLS = 80

_STOP_WORDS = {
    "a", "an", "the", "my", "our", "your", "this", "that", "these", "those",
    "all", "any", "some", "every", "other", "more", "most",
    "work", "works", "project", "projects", "update", "updates", "status",
    "stuff", "thing", "things", "item", "items", "topic", "topics",
    "session", "sessions", "thread", "threads", "task", "tasks",
    "check", "checks", "chat", "chats", "chatter", "info",
    "for", "me", "now", "right", "please", "about", "on", "of", "in", "to", "from",
    "with", "today", "tonight", "currently", "again", "still",
}

_PRONOUN_ONLY = {
    "it", "that", "this", "them", "they", "those", "these", "him", "her", "me",
    "us", "you", "everything", "anything", "nothing", "something", "all", "one",
    "here", "there", "now", "then",
}

_META_CONTEXT = re.compile(
    r"\b(?:for\s+example|for\s+instance|e\.g\.|such\s+as|if\s+i\s+(?:say|tell|told)|"
    r"when\s+i\s+(?:say|tell|told)|yesterday\s+i\s+told\s+you|earlier\s+i\s+told\s+you|"
    r"i\s+told\s+you\s+to|i\s+asked\s+you\s+to|told\s+you\s+to|said\s+to|"
    r"should\s+have\s+remembered|remember\s+that\s+i|directives?\s+like|like\s+ignoring)\b",
    re.I,
)

_IGNORE_PATS = (
    re.compile(
        r"(?:^|[.!?]\s+)(?:(?:okay|ok|yeah|yes|hey|well|and|so|also|just|please)[,\s]+)*"
        r"(?:ignore|mute|skip|silence|snooze)\s+(?:the\s+|any\s+|all\s+|my\s+|these\s+|those\s+|this\s+|that\s+)?(?P<topic>[a-z0-9][a-z0-9 _'-]{1,50})",
        re.I,
    ),
    re.compile(
        r"(?:^|[.!?]\s+)(?:(?:okay|ok|yeah|yes|hey|well|and|so|also|just|please)[,\s]+)*"
        r"(?:don't|do\s+not|stop)\s+(?:update|updating|tell|telling|bother|bothering|bug|bugging|brief|briefing)\s+"
        r"me\s+(?:about|on)\s+(?:the\s+|any\s+|all\s+|my\s+|these\s+|those\s+|this\s+|that\s+)?(?P<topic>[a-z0-9][a-z0-9 _'-]{1,50})",
        re.I,
    ),
    re.compile(
        r"(?:^|[.!?]\s+)(?:(?:okay|ok|yeah|yes|hey|well|and|so|also|just|please)[,\s]+)*"
        r"(?:leave|drop|pause)\s+(?:the\s+|my\s+|these\s+|those\s+)?(?P<topic>[a-z0-9][a-z0-9 _'-]{1,45}?)\s+(?:alone|for\s+now|updates)\b",
        re.I,
    ),
)

_UNIGNORE_PATS = (
    re.compile(
        r"(?:^|[.!?]\s+)(?:(?:okay|ok|yeah|yes|hey|well|and|so|also|actually|let's|lets|please)[,\s]+)*"
        r"(?:get\s+back\s+(?:on|to)|back\s+(?:on|to)|unignore|unmute|stop\s+ignoring|"
        r"resume\s+(?:updates\s+(?:on|for)|the)?|bring\s+back)\s+"
        r"(?:the\s+|my\s+|these\s+|those\s+)?(?P<topic>[a-z0-9][a-z0-9 _'-]{1,50})",
        re.I,
    ),
)

_TOPIC_CLAUSE_END = re.compile(
    r"\s*(?:[,;.?!]|\b(?:and|but|because|since|so|instead|i\s+want|i\s+wanted|i\s+need|"
    r"just|give\s+me|tell\s+me|for\s+me|for\s+now|right\s+now|please|until|today|tonight)\b).*",
    re.I,
)

_TRAILING_NOISE = re.compile(
    r"\s+\b(?:for\s+me|for\s+now|right\s+now|please|updates?|chatter|alerts?|notifications?|stuff|alone)\b$",
    re.I,
)


def _clean_space(s: str) -> str:
    return " ".join(str(s or "").split())


def _norm_topic(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s-]", " ", _clean_space(s).lower())).strip(" -")


def _extract_tokens(text: str) -> list[str]:
    """Meaningful topic tokens (stop-words removed, deduped in order)."""
    out = []
    seen = set()
    for raw in re.findall(r"[a-z0-9][a-z0-9_-]{1,}", (text or "").lower()):
        for part in raw.replace("_", "-").split("-"):
            if len(part) < 3 or part in _STOP_WORDS or part in _PRONOUN_ONLY:
                continue
            if part not in seen:
                seen.add(part)
                out.append(part)
    return out


def _keyword_regex(kw: str) -> re.Pattern:
    """Word-boundary regex for a keyword, allowing safe English inflections (plurals and -ing/-er/-ed stems)."""
    w = kw.lower().strip()
    variants = [re.escape(w)]
    if len(w) >= 5 and w.endswith("ing"):
        # e.g. trading -> trade/trades/trader/traders/trading; running -> run/runs/runner
        stem = w[:-3]
        if len(stem) >= 3:
            variants += [
                re.escape(stem + "e"),
                re.escape(stem + "es"),
                re.escape(stem + "er"),
                re.escape(stem + "ers"),
                re.escape(stem + "ed"),
            ]
            if len(stem) >= 4 and stem[-1] == stem[-2]:
                variants += [re.escape(stem[:-1]), re.escape(stem[:-1] + "s")]
            else:
                variants += [re.escape(stem), re.escape(stem + "s")]
    elif len(w) >= 5 and w.endswith("er"):
        stem = w[:-2]
        if len(stem) >= 3:
            variants += [re.escape(stem + "ing"), re.escape(stem + "e"), re.escape(stem + "es"), re.escape(w + "s")]
    elif len(w) >= 4 and not w.endswith("s"):
        variants.append(re.escape(w + "s"))
    elif len(w) >= 5 and w.endswith("s"):
        variants.append(re.escape(w[:-1]))
    # Dedupe longest first
    uniq = sorted(set(variants), key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(uniq) + r")\b", re.I)


def _clean_extracted_topic(raw: str) -> str:
    s = _clean_space(raw)
    s = _TOPIC_CLAUSE_END.sub("", s).strip(" .,;:-'\"")
    for _ in range(3):
        s2 = _TRAILING_NOISE.sub("", s).strip(" .,;:-'\"")
        if s2 == s:
            break
        s = s2
    if not s or len(s) < 3 or len(s) > 48:
        return ""
    low = s.lower()
    if low in _PRONOUN_ONLY:
        return ""
    toks = _extract_tokens(low)
    if not toks or len(toks) > 4:
        return ""
    return s


def extract_directives_from_utterance(text: str) -> list[tuple[str, str]]:
    """Conservatively extract explicit caller ignore/unignore directives from a spoken utterance.
    Returns list of `(action, topic)` where action is `'ignore'` or `'unignore'`.
    Rejects meta-discussion (e.g. 'yesterday I told you to ignore...', 'for example...')."""
    s = _clean_space(text)
    if not s or _META_CONTEXT.search(s):
        return []
    out: list[tuple[str, str]] = []
    seen = set()
    # Split on sentence boundaries so one meta clause doesn't pollute or get merged awkwardly
    for sent in re.split(r"(?<=[.!?])\s+", s):
        if not sent or _META_CONTEXT.search(sent):
            continue
        matched = False
        for pat in _UNIGNORE_PATS:
            for m in pat.finditer(sent):
                topic = _clean_extracted_topic(m.group("topic"))
                if topic:
                    key = ("unignore", _norm_topic(topic))
                    if key not in seen:
                        seen.add(key)
                        out.append(("unignore", topic))
                        matched = True
        if matched:
            continue
        for pat in _IGNORE_PATS:
            for m in pat.finditer(sent):
                topic = _clean_extracted_topic(m.group("topic"))
                if topic:
                    key = ("ignore", _norm_topic(topic))
                    if key not in seen:
                        seen.add(key)
                        out.append(("ignore", topic))
    return out


def _clip(text: str, limit: int) -> str:
    s = _clean_space(text)
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def compact_last_call(path: pathlib.Path, *, max_heard: int = 4, max_chars: int = 900) -> str:
    """Build a compact continuity recap of the last heard call instead of dumping 30 verbose lines.
    Keeps up to the last `max_heard` caller utterances (clipped) and the closing spoken line."""
    try:
        raw_lines = pathlib.Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    heard_items: list[tuple[str, str]] = []
    last_said: tuple[str, str] | None = None
    for ln in raw_lines:
        if "  I heard: " in ln:
            ts, _, body = ln.partition("  I heard: ")
            ts_short = ts.strip()[:8]
            body = _clean_space(body)
            if not body:
                continue
            # Merge adjacent lines from the exact same ASR turn timestamp
            if heard_items and heard_items[-1][0] == ts_short:
                heard_items[-1] = (ts_short, _clean_space(heard_items[-1][1] + " " + body))
            else:
                heard_items.append((ts_short, body))
        elif "  I said: " in ln:
            ts, _, body = ln.partition("  I said: ")
            body = _clean_space(body)
            if body:
                last_said = (ts.strip()[:8], body)
    if not heard_items and last_said is None:
        return ""
    out: list[str] = []
    for ts_short, body in heard_items[-max_heard:]:
        out.append(f"{ts_short}  I heard: {_clip(body, 150)}")
    if last_said is not None:
        out.append(f"{last_said[0]}  I said: {_clip(last_said[1], 180)}")
    # Enforce hard character cap while preserving the newest lines
    while len(out) > 1 and sum(len(x) + 1 for x in out) > max_chars:
        out.pop(0)
    return "\n".join(out)


def _fmt_date(ts: float, now: float) -> str:
    if not ts:
        return ""
    age = max(0.0, now - ts)
    if age < 3600:
        return f"{max(1, int(age // 60))}m ago"
    if age < 86400:
        return f"{int(age // 3600)}h ago"
    return time.strftime("%b %d", time.localtime(ts))


class CallerMemory:
    """Thread-safe, atomic-persisted cross-call caller memory & directive store."""

    def __init__(self, path: pathlib.Path | str, *, clock=time.time):
        self.path = pathlib.Path(path)
        self.clock = clock
        self._mu = threading.RLock()
        self._entries: list[dict] = []
        self._scanned_calls: list[str] = []
        self._seq = 0
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        entries = data.get("entries")
        if isinstance(entries, list):
            for e in entries:
                if not isinstance(e, dict) or e.get("kind") not in KINDS:
                    continue
                eid = str(e.get("id") or "")
                m = re.match(r"^m(\d+)$", eid)
                if m:
                    self._seq = max(self._seq, int(m.group(1)))
                self._entries.append({
                    "id": eid or self._next_id(),
                    "kind": e["kind"],
                    "topic": _clean_space(e.get("topic") or ""),
                    "keywords": [str(k).strip().lower() for k in (e.get("keywords") or []) if str(k).strip()],
                    "sessions": [str(s).strip() for s in (e.get("sessions") or []) if str(s).strip()],
                    "text": _clean_space(e.get("text") or ""),
                    "created_at": float(e.get("created_at") or 0.0),
                    "updated_at": float(e.get("updated_at") or e.get("created_at") or 0.0),
                    "expires_at": (float(e["expires_at"]) if e.get("expires_at") is not None else None),
                    "source": str(e.get("source") or "tool"),
                })
        scanned = data.get("scanned_calls")
        if isinstance(scanned, list):
            self._scanned_calls = [str(x) for x in scanned if isinstance(x, str)][-MAX_SCANNED_CALLS:]

    def _next_id(self) -> str:
        self._seq += 1
        return f"m{self._seq}"

    def _save_locked(self):
        self._prune_locked()
        payload = {
            "version": 1,
            "scanned_calls": self._scanned_calls[-MAX_SCANNED_CALLS:],
            "entries": self._entries,
        }
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
            except OSError:
                tmp.unlink(missing_ok=True)
                raise
        except OSError:
            pass

    def _prune_locked(self, now: float | None = None):
        now = self.clock() if now is None else now
        self._entries = [
            e for e in self._entries
            if e.get("expires_at") is None or float(e["expires_at"]) > now
        ]
        if len(self._entries) > MAX_ENTRIES:
            # Evict oldest notes first, then preferences, preserving active ignores longest
            priority = {"note": 0, "preference": 1, "ignore": 2}
            self._entries.sort(key=lambda e: (priority.get(e["kind"], 0), e.get("updated_at", 0.0)))
            self._entries = self._entries[-MAX_ENTRIES:]

    def save(
        self,
        kind: str,
        *,
        text: str = "",
        topic: str = "",
        keywords: list[str] | tuple[str, ...] | str = (),
        sessions: list[str] | tuple[str, ...] | str = (),
        source: str = "tool",
        ttl_s: float | None = None,
        at: float | None = None,
    ) -> tuple[dict, bool]:
        """Save or update a persistent memory entry. -> (entry_dict, created)."""
        kind = str(kind or "").strip().lower()
        if kind not in KINDS:
            raise LookupError(f"memory kind must be one of {', '.join(KINDS)} (got {kind!r})")
        topic_clean = _clean_space(topic)
        text_clean = _clean_space(text)
        if kind == "ignore" and not topic_clean:
            topic_clean = _clean_extracted_topic(text_clean) or _clip(text_clean, 48)
        if not text_clean and not topic_clean:
            raise LookupError("provide a topic or text to remember")
        if not text_clean:
            text_clean = (
                f"Ignore {topic_clean} updates; briefly note when new activity arrives and ask whether to get back on it or keep ignoring"
                if kind == "ignore" else topic_clean
            )
        if isinstance(keywords, str):
            kw_list = [_clean_space(k).lower() for k in keywords.split(",") if _clean_space(k)]
        else:
            kw_list = [_clean_space(k).lower() for k in (keywords or ()) if _clean_space(k)]
        if isinstance(sessions, str):
            sess_list = [_clean_space(s) for s in sessions.split(",") if _clean_space(s)]
        else:
            sess_list = [_clean_space(s) for s in (sessions or ()) if _clean_space(s)]

        now = self.clock()
        stamp = float(at) if at is not None else now
        if ttl_s is not None and ttl_s > 0:
            expires_at = stamp + float(ttl_s)
        elif kind == "note":
            expires_at = stamp + NOTE_TTL_S
        else:
            expires_at = None

        norm_t = _norm_topic(topic_clean)
        toks_t = _extract_tokens(topic_clean)
        norm_txt = _norm_topic(text_clean)
        with self._mu:
            self._prune_locked(now)
            for e in self._entries:
                same_kind = e["kind"] == kind
                same_topic = bool(norm_t) and (
                    _norm_topic(e["topic"]) == norm_t
                    or (kind == "ignore" and bool(toks_t) and _extract_tokens(e["topic"]) == toks_t)
                )
                same_text = not norm_t and _norm_topic(e["text"]) == norm_txt
                if same_kind and (same_topic or same_text):
                    if not (e.get("source") == "tool" and source == "auto"):
                        e["topic"] = topic_clean or e["topic"]
                        e["text"] = text_clean
                    if kw_list:
                        merged = list(e["keywords"])
                        for k in kw_list:
                            if k not in merged:
                                merged.append(k)
                        e["keywords"] = merged
                    if sess_list:
                        merged_s = list(e["sessions"])
                        for s in sess_list:
                            if s not in merged_s:
                                merged_s.append(s)
                        e["sessions"] = merged_s
                    e["updated_at"] = max(float(e.get("updated_at") or 0.0), stamp)
                    e["expires_at"] = expires_at
                    if source == "tool":
                        e["source"] = "tool"
                    self._save_locked()
                    return dict(e), False
            entry = {
                "id": self._next_id(),
                "kind": kind,
                "topic": topic_clean,
                "keywords": kw_list,
                "sessions": sess_list,
                "text": text_clean,
                "created_at": stamp,
                "updated_at": stamp,
                "expires_at": expires_at,
                "source": source,
            }
            self._entries.append(entry)
            self._save_locked()
            return dict(entry), True

    def remove(self, *, topic: str = "", entry_id: str = "", text: str = "", kind: str = "") -> list[dict]:
        """Remove persistent memory entries matching id, topic, or text. -> list of removed entries."""
        eid = _clean_space(entry_id)
        t_norm = _norm_topic(topic or text)
        t_tokens = set(_extract_tokens(topic or text))
        k_filter = str(kind or "").strip().lower()
        removed: list[dict] = []
        with self._mu:
            kept = []
            for e in self._entries:
                if k_filter and e["kind"] != k_filter:
                    kept.append(e)
                    continue
                hit = False
                if eid and e["id"] == eid:
                    hit = True
                elif t_norm:
                    et = _norm_topic(e["topic"])
                    etxt = _norm_topic(e["text"])
                    e_tokens = set(_extract_tokens(e["topic"])) | set(e["keywords"])
                    if et and (t_norm == et or t_norm in et or et in t_norm):
                        hit = True
                    elif t_tokens and e_tokens and (t_tokens <= e_tokens or e_tokens <= t_tokens):
                        hit = True
                    elif etxt and t_norm in etxt:
                        hit = True
                if hit:
                    removed.append(dict(e))
                else:
                    kept.append(e)
            if removed:
                self._entries = kept
                self._save_locked()
        return removed

    def entries(self, kind: str | None = None, now: float | None = None) -> list[dict]:
        now = self.clock() if now is None else now
        with self._mu:
            self._prune_locked(now)
            out = [dict(e) for e in self._entries if kind is None or e["kind"] == kind]
        return sorted(out, key=lambda e: -e.get("updated_at", 0.0))

    def ignored(self, now: float | None = None) -> list[dict]:
        return self.entries("ignore", now=now)

    def match_ignored(
        self,
        text: str,
        *,
        session_ref: str = "",
        handle: str = "",
        now: float | None = None,
    ) -> dict | None:
        """Return the matching active 'ignore' directive for a session or watched file, else None."""
        ignores = self.ignored(now=now)
        if not ignores:
            return None
        hay = " ".join(str(text or "").split())
        hay_low = hay.lower()
        refs = {r.strip().lower() for r in (session_ref, handle) if r and str(r).strip()}
        for e in ignores:
            # 1. Explicit session reference or handle
            if refs and any(s.lower() in refs for s in (e.get("sessions") or ())):
                return e
            # 2. Explicit extra alias/keyword override (OR semantics for explicit aliases)
            for kw in e.get("keywords") or ():
                if len(kw) >= 3 and _keyword_regex(kw).search(hay):
                    return e
            # 3. Topic tokens (AND semantics so multi-word topics stay precise)
            topic = e.get("topic") or ""
            topic_tokens = _extract_tokens(topic)
            if topic_tokens:
                core = topic_tokens[:3]
                if all(_keyword_regex(tok).search(hay) for tok in core):
                    return e
            elif topic and len(topic) >= 3 and re.search(rf"\b{re.escape(topic.lower())}\b", hay_low):
                return e
        return None

    def seed_text(self, now: float | None = None) -> str:
        """Compact, structured cross-call memory section for the talker's seed."""
        now = self.clock() if now is None else now
        all_entries = self.entries(now=now)
        if not all_entries:
            return ""
        ignores = [e for e in all_entries if e["kind"] == "ignore"]
        prefs = [e for e in all_entries if e["kind"] == "preference"]
        notes = [e for e in all_entries if e["kind"] == "note"]
        out = ["## Caller memory & standing directives (persisted across calls)"]
        if ignores:
            out.append(
                "Ignored / deferred topics — DO NOT give a full update on these automatically. "
                "When they have new activity, briefly mention there is an update and ask whether the caller "
                "wants to get back on it or keep ignoring it (if they want back on it, clear it with "
                "manage_memory(action='remove', topic=...) before briefing):"
            )
            for e in ignores[:12]:
                when = _fmt_date(e.get("updated_at", 0.0), now)
                kw = f" [aliases: {', '.join(e['keywords'])}]" if e.get("keywords") else ""
                note = f" — {e['text']}" if e.get("text") and _norm_topic(e["text"]) != _norm_topic(e["topic"]) else ""
                out.append(f"- [{e['id']}] «{e['topic']}» ({when}){kw}{note}")
        if prefs:
            out.append("Standing caller preferences:")
            for e in prefs[:12]:
                label = f"{e['topic']}: " if e.get("topic") and not e["text"].lower().startswith(e["topic"].lower()) else ""
                out.append(f"- [{e['id']}] {label}{e['text']}")
        if notes:
            out.append("Cross-call notes & open threads:")
            for e in notes[:10]:
                when = _fmt_date(e.get("updated_at", 0.0), now)
                label = f"{e['topic']}: " if e.get("topic") and not e["text"].lower().startswith(e["topic"].lower()) else ""
                out.append(f"- [{e['id']}] ({when}) {label}{e['text']}")
        return "\n".join(out)

    def sync_calls(self, calls_dir: pathlib.Path | str, *, exclude_call: str | None = None, max_files: int = 12) -> int:
        """Scan recent completed heard calls not yet scanned, extracting explicit caller ignore/unignore
        directives as a safety net when the talker didn't call manage_memory during the call. -> changes applied."""
        d = pathlib.Path(calls_dir)
        if not d.is_dir():
            return 0
        files = sorted(
            (p for p in d.glob("call-*.txt") if not (exclude_call and f"-{exclude_call}." in p.name)),
            key=lambda p: p.stat().st_mtime,
        )[-max_files:]
        changed = 0
        with self._mu:
            scanned = set(self._scanned_calls)
        for p in files:
            name = p.name
            if name in scanned:
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            # Only scan completed calls (or older files > 60s old) so an in-progress call isn't half-scanned
            if "  call: ended" not in text and (self.clock() - p.stat().st_mtime) < 60.0:
                continue
            # Merge adjacent same-timestamp I heard lines into complete utterances
            utterances: list[tuple[str, str]] = []
            for ln in text.splitlines():
                if "  I heard: " not in ln:
                    continue
                ts, _, body = ln.partition("  I heard: ")
                ts_s = ts.strip()[:8]
                body = _clean_space(body)
                if not body:
                    continue
                if utterances and utterances[-1][0] == ts_s:
                    utterances[-1] = (ts_s, _clean_space(utterances[-1][1] + " " + body))
                else:
                    utterances.append((ts_s, body))
            call_mtime = p.stat().st_mtime
            for _ts, utt in utterances:
                for act, topic in extract_directives_from_utterance(utt):
                    if act == "ignore":
                        self.save(
                            "ignore",
                            topic=topic,
                            text=f"Caller asked to ignore {topic}; briefly note updates and ask whether to get back on it or keep ignoring",
                            source="auto",
                            at=call_mtime,
                        )
                        changed += 1
                    elif act == "unignore":
                        if self.remove(topic=topic, kind="ignore"):
                            changed += 1
            with self._mu:
                if name not in self._scanned_calls:
                    self._scanned_calls.append(name)
                    self._scanned_calls = self._scanned_calls[-MAX_SCANNED_CALLS:]
                    self._save_locked()
                scanned.add(name)
        return changed
