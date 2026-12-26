"""Is one session's answer still current? What the other sessions did on the same topic (docs/orchestrator.md §5).

The sessions on this machine do not see each other's work: one can answer about a live bot while another has just
hot-fixed it. Before the talker relays what one session says about a topic, this finds the other sessions' work on that
topic in the digester's window, and tells newer facts (or ones the answering session shows no sign of knowing) apart
from the rest. Deterministic: word overlap weighted by how rare each word is in the window; no model, no tokens.

    check(digester, topic, source=None, at=None)   -> [Finding], best first
    render(orch, findings, source, at)             -> check_topic's text
    note(orch, digester, source, text, at, seen)   -> one update line for a relayed answer with newer work elsewhere, or None
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import transcript as X

WORD = re.compile(r"[a-z0-9][a-z0-9_.#/-]*[a-z0-9]|[a-z0-9]")
_SPLIT = re.compile(r"[-_./#]")
STOP = set("""
a an and are as at be been but by can could did do does done for from had has have he her his how i if in into is it its
it's just me my no not now of on or our out over shall she should so than that the their them then there these they this
those to too up us was we were what when where which while who why will with would yes you your
about after again all also any back because before being both each few get got going here let like made make many more
most much must need new next off once only other own same see some still such sure take tell than thing things think
through under until very want way well went yet one two three ok okay right look looks looked use used using run ran
running done check checked work working works file files session sessions turn turns call line said says say
""".split())
CONSEQUENTIAL = ("commit", "push", "merge", "pr", "deploy", "edit")
_GIT_SYNC = re.compile(r"\bgit\s+(?:fetch|pull|rebase|merge|checkout|switch|log|status)\b", re.I)
TOPIC_TERMS = 24                # the topic's rarest words kept for matching (a long answer is mostly common words)
MIN_SHARED = 2                  # a finding shares at least this many topic words with the topic ...
MIN_SCORE = 6.0                 # ... weighing at least this much (a rare word ~3-5; one in every event ~0)
LONG_TERMS = 30                 # an event with more distinct words than this (a dump, a long prompt) has its score cut
                                # by the square root of how much longer it is: long text matches anything by chance
TOPIC_CORE = 6                  # the topic's rarest words ...
COVER = 0.35                    # ... a finding must weigh at least this share of
PER_SESSION = 3
CORPUS_FLOOR = 400            # rarity is counted as if the window held at least this many events (a quiet day's few
                                # events would make every word look common)
MAX_FINDINGS = 8


def terms(text):
    """Distinctive words: lower case, stop words out; a hyphenated or dotted word counts whole and by its parts."""
    out = set()
    for w in WORD.findall((text or "").lower()):
        if len(w) < 3 and not w.isdigit():
            continue
        if w not in STOP:
            out.add(w)
        if not w.isalnum():
            for part in _SPLIT.split(w):
                if len(part) >= 3 and part not in STOP and part != w:
                    out.add(part)
    return out


def event_text(e):
    """What an event says, for matching: the caller's words, a reply, a tool call, background work, a failure."""
    k = e["k"]
    if k in ("user", "said"):
        return e["text"]
    if k == "tool":
        return " ".join(x for x in (e.get("cmd"), e.get("path"), e.get("what")) if x)
    if k == "bg":
        return f"{e.get('summary') or ''} {e.get('result') or ''}"
    if k == "result" and e.get("error"):
        return e.get("text") or ""
    return ""


def _what(e):
    k = e["k"]
    if k == "tool":
        kind = e.get("kind") or "tool"
        word = {"edit": "edited", "commit": "commit", "push": "push", "merge": "merge", "pr": "PR",
                "deploy": "deploy/restart", "command": "ran", "agent": "subagent"}.get(kind, e.get("name") or "tool")
        return f"{word}: {X.clip(e.get('cmd') or e.get('path') or e.get('what'), 160)}"
    if k == "bg":
        return f"background {e.get('status')}: {X.clip(event_text(e), 160)}"
    if k == "user":
        return f"was asked «{X.clip(e['text'], 140)}»"
    if k == "said":
        return f"wrote «{X.clip(e['text'], 200)}»"
    return f"failed: {X.clip(e.get('text'), 140)}"


def _weight(e):
    if e["k"] == "tool" and e.get("kind") in CONSEQUENTIAL:
        return 3
    if e["k"] in ("bg", "result"):
        return 3
    if e["k"] == "said":
        return 2
    if e["k"] == "user":
        return 1
    return 0


@dataclass
class Finding:
    key: tuple
    at: float
    what: str
    shared: list
    score: float
    weight: int
    newer: bool = False             # after the answer (or the time given)
    unknown: bool = True            # the answering session shows no sign of it since it happened
    sig: list = field(default_factory=list)
    kind: str = ""                  # commit | push | merge | pr | deploy | edit | bg | ...


def _bag(digester):
    """-> ({key: [(event, its terms)]}, idf) over every followed session's events in the window.
    Caches tokenized rows per session and the merged corpus IDF on `digester` so repeated checks within a render
    or background card pass avoid re-tokenizing unchanged transcripts."""
    cache = getattr(digester, "_fresh_cache", None)
    if cache is None:
        cache = {"per_key": {}, "corpus_sig": None, "result": None}
        try:
            digester._fresh_cache = cache
        except AttributeError:
            pass
    per_key = cache["per_key"]
    keys = list(digester.keys())
    live = set(keys)
    corpus_sig = []
    changed = False

    for key in keys:
        evs = digester.events(key)
        ids = tuple(map(id, evs))
        cached = per_key.get(key)
        if cached is not None and cached[0] == ids:
            corpus_sig.append((key, cached[4]))
            continue
        changed = True
        if cached is not None and len(ids) > len(cached[0]) and ids[:len(cached[0])] == cached[0]:
            # Incremental append: only tokenize newly arrived events for this session.
            rows = list(cached[1])
            local_df = dict(cached[2])
            ev_n = cached[3]
            ver = cached[4] + 1
            for e in evs[len(cached[0]):]:
                t = terms(event_text(e))
                if not t:
                    continue
                rows.append((e, t))
                ev_n += 1
                for w in t:
                    local_df[w] = local_df.get(w, 0) + 1
            per_key[key] = (ids, rows, local_df, ev_n, ver, evs)
            corpus_sig.append((key, ver))
        else:
            rows, local_df, ev_n = [], {}, 0
            for e in evs:
                t = terms(event_text(e))
                if not t:
                    continue
                rows.append((e, t))
                ev_n += 1
                for w in t:
                    local_df[w] = local_df.get(w, 0) + 1
            ver = (cached[4] + 1) if cached is not None else 1
            per_key[key] = (ids, rows, local_df, ev_n, ver, evs)
            corpus_sig.append((key, ver))

    stale = [k for k in per_key if k not in live]
    if stale:
        changed = True
        for k in stale:
            del per_key[k]

    sig_tuple = tuple(corpus_sig)
    if not changed and cache["corpus_sig"] == sig_tuple and cache["result"] is not None:
        return cache["result"]

    per, df, n = {}, {}, 0
    for key in keys:
        _ids, rows, local_df, ev_n, _ver, _evs = per_key[key]
        per[key] = rows
        n += ev_n
        for w, c in local_df.items():
            df[w] = df.get(w, 0) + c
    n = max(n, CORPUS_FLOOR)
    idf = {w: math.log((n + 1) / (c + 0.5)) for w, c in df.items()}
    res = (per, idf)
    cache["corpus_sig"] = sig_tuple
    cache["result"] = res
    return res


def bag(digester):
    """Build or fetch the cached corpus bag `(per, idf)` under `digester.mu`."""
    with digester.mu:
        return _bag(digester)


def check(digester, topic, source=None, at=None, bag=None):
    """The other sessions' events on `topic` (words, or the answer itself), best first. `source`: the session whose answer
    it is (left out, and checked for signs it knows each finding); `at`: the answer's time (default now)."""
    if bag is not None:
        per, idf = bag
    else:
        with digester.mu:
            per, idf = _bag(digester)
    at = digester.orch.clock() if at is None else at
    rare = max(idf.values(), default=1.0)
    topic_t = sorted(terms(topic), key=lambda w: -idf.get(w, rare))[:TOPIC_TERMS]
    topic_t = {w for w in topic_t if w in idf}
    if not topic_t:
        return []
    mass = sum(sorted((idf[w] for w in topic_t), reverse=True)[:TOPIC_CORE])
    need = max(MIN_SCORE, COVER * mass)
    found = []
    for key, rows in per.items():
        if key == source:
            continue
        hits = []
        for e, t in rows:
            shared = topic_t & t
            if len(shared) < MIN_SHARED or _weight(e) == 0:
                continue
            score = sum(idf[w] for w in shared) / max(1.0, math.sqrt(len(t) / LONG_TERMS))
            if score < need:
                continue
            sig = sorted((w for w in t - topic_t if idf.get(w, 0) > 1.5), key=lambda w: -idf[w])[:4]
            hits.append(Finding(key, e["at"], _what(e), sorted(shared, key=lambda w: -idf[w]), score, _weight(e),
                                newer=e["at"] > at, sig=sig, kind=e.get("kind") or e["k"]))
        hits.sort(key=lambda f: (-f.weight, -f.score, -f.at))
        found += hits[:PER_SESSION]
    if source is not None and source in per:
        src = per[source]
        src_first = min((e["at"] for e, _ in src), default=0.0)
        git_sync_at = max(
            (e["at"] for e, _ in src if e["k"] == "tool" and _GIT_SYNC.search(e.get("cmd") or "")),
            default=0.0,
        )
        for f in found:
            if not f.newer and src_first and f.at < src_first:
                # Other session's work finished before `source` even started: pre-existing history, not a concurrent change
                f.unknown = False
                continue
            if not f.newer and f.kind in ("pr", "commit", "merge", "push") and git_sync_at >= f.at:
                # `source` fetched/pulled/inspected git after that PR or commit landed
                f.unknown = False
                continue
            later = set().union(*([t for e, t in src if e["at"] >= f.at] or [set()]))
            f.unknown = len(set(f.sig) & later) < min(2, len(f.sig)) if f.sig else True
    found.sort(key=lambda f: (-(f.newer or f.unknown), -f.weight, -f.at))
    return found[:MAX_FINDINGS]


def render(orch, findings, source=None, at=None):
    if not findings:
        return "no other session's work in the window touches this topic"
    h = orch.handle(*source) if source else None
    out = []
    for f in findings:
        tag = "NEWER than the answer" if f.newer else ("not known to " + h if (h and f.unknown) else "older")
        if f.newer and h and not f.unknown:
            tag += f", {h} has seen it"
        out.append(f"{orch.handle(*f.key)} [{X.iso(f.at)}] ({tag}) {f.what}  — on: {', '.join(f.shared[:5])}")
    stale = [f for f in findings if f.newer or (h and f.unknown)]
    if stale:
        out.append("Some of this is newer than the answer, or the answering work shows no sign of it: do not relay the "
                   "answer as current; say what is newer, and offer to pass it on so the answer is checked again.")
    return "\n".join(out)


def note(orch, digester, source, text, at, seen):
    """For an answer relayed as an update: one line naming the newest consequential work elsewhere that it shows no sign
    of (commit, push, deploy, edit, background result, failure), or None. `seen`: (source, finding key, at) already
    flagged on this call, so the same thing is said once."""
    try:
        fs = [f for f in check(digester, text, source, at) if f.weight >= 3 and (f.newer or f.unknown)]
    except Exception:  # noqa: BLE001
        return None
    fs = [f for f in fs if (source, f.key, f.at) not in seen][:2]
    if not fs:
        return None
    for f in fs:
        seen.add((source, f.key, f.at))
    h = orch.handle(*source)
    parts = [f"{orch.handle(*f.key)} [{X.hm(f.at)}] {f.what}" for f in fs]
    return (f"(freshness) {h}'s answer may be out of date: other work on this topic it shows no sign of: "
            + "; ".join(parts) + f". Check (check_topic) before saying it as current.")


def superseded_stall(digester, key, evs, meta=None, bag=None):
    """If another session completed newer consequential work (commit/push/merge/pr/deploy/edit/bg) on the same topic
    after this stalled session's last event, return the newest matching Finding; otherwise None."""
    if not evs:
        return None
    last_at = max(e["at"] for e in evs)
    parts = [meta.name() if meta else ""]
    ts_ = X.turns(evs)
    if ts_:
        parts.append(ts_[-1].get("user") or "")
        parts.extend(ts_[-1].get("said", [])[-1:])
        parts.extend((tl.get("what") or tl.get("path") or tl.get("cmd") or "") for tl in ts_[-1].get("tools", [])[-2:])
    topic = " ".join(p for p in parts if p).strip()
    if not topic:
        return None
    try:
        fs = check(digester, topic, source=key, at=last_at, bag=bag)
    except Exception:  # noqa: BLE001
        return None
    newer = [f for f in fs if f.newer and f.weight >= 3]
    if not newer:
        return None
    newer.sort(key=lambda f: (-f.weight, -f.at))
    return newer[0]
