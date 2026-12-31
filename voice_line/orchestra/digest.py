"""Digests of the active and recent sessions, from their own transcripts, kept warm; and whole-transcript reading
(docs/orchestrator.md, §5). Deterministic extraction: no model, no tokens.

    Digester(orch, hours)        follows every session active in the last `hours` (all CLIs that keep a transcript)
      .refresh()                 parses only what was appended since the last look; new events also queue for watch()
      .render(since, budget)     the seed's digest part: each session active since `since`, newest and most consequential
                                 first, within `budget` tokens
      .watch()                   -> update lines for what changed since the last watch (during a call)
    read(orch, cli, sid, ...)    read_session's text: a page of the full transcript by time or turns
"""
from __future__ import annotations

import inspect
import os
import re
import threading
import time

from . import index as ix
from . import transcript as X
from . import waiting as W

ACTIVE_S = 1800            # a session running now or written to within this is active: its digest goes deep
DEEP_RESULT = 160          # a tool result in an active session's recent turns
PER_SESSION = 8             # a session's newest consequential lines in its digest
BIG = ("pr", "commit", "push", "merge", "deploy")
RESULT_CUT = 300            # a tool result in a page of read_session
TURN_CUT = 4000             # ... in one whole turn (at=)
UNLIMITED = 10 ** 9         # a read asked for with no limit (chars=0)
READ_MAX_CHARS = 16000      # hard character budget for a multi-turn read_session page (~4k tokens)
QUIET_REPLIES = {"NO_REPLY", "HEARTBEAT_OK"}     # a routine check's "nothing to say": not news
# The line's own nudge to a session it runs ("your background work is still running", runs.BG_WAIT) starts a turn whose
# reply is about the nudge, not the work: never the headline. (2026-12-11: the fast-trader session wrote "Codex's verdict
# is NO-GO", then answered three nudges; the pick-up quoted only "Nothing I started is still running", and the caller
# was never told the verdict.)
LINE_NUDGES = ("Your background work (",)
OUTSIDE_S = 5.0                 # watched folders and outside Codex runs are looked at this often
VERDICT = re.compile(r"\b(NO[- ]GO|GO|verdict|review(?:ed)?|reply|replied|blockers?|PASS(?:ED)?|FAIL(?:ED)?|"
                     r"approved|rejected|fixed|deployed|installed|restarted|merged|implemented|completed|"
                     r"updated|findings|concluded|report)\b", re.I)
RESULT_SUMMARY_CHARS = 1600     # generous budget so multi-item fix/finding reports preserve all items faithfully


def headline(ex):
    """-> (the exchange whose words say what came of the work, its last words) for a session's latest exchanges: the last
    one not started by the line's own nudge, else the last."""
    nudged, prev = [], False
    for t in ex:                            # (its answer can land in a turn of its own, with no prompt, after the nudge's)
        prev = str(t["user"]).startswith(LINE_NUDGES) or (prev and not t["user"])
        nudged.append(prev)
    for t, n in zip(reversed(ex), reversed(nudged)):
        if t["said"] and not n and t["said"][-1].strip() not in QUIET_REPLIES:
            return t, t["said"][-1]
    t = ex[-1] if ex else None
    return t, (t["said"][-1] if t and t["said"] else "")
STALL_S = 900.0             # a turn quiet this long without an end has stopped (as transcript.running reads it)
# A launch is the WHOLE result's own opening line (an agent launch, a background command), never text quoted further in:
# 2026-12-10 a `grep` whose output held another transcript's "running in background with ID: …" was told as stalled work.
_LAUNCH = re.compile(r"(?s)\A\s*(?:Async agent launched\b.*?agentId:\s*([A-Za-z0-9]+)|"
                     r"(?:Command )?running in background with ID:\s*([A-Za-z0-9]+))")
_STILL = re.compile(r"(?i)waiting on its own background work|still running")
_COMPACT_HANDOFF = re.compile(r"^\s*This session is being continued from a previous conversation\b", re.I)


def _stall_tag(line):
    """A stall line without its changing age: the same stall is told once."""
    return re.sub(r"\d+ (h \d+ )?min ago", "", line)


def failed_end(t):
    """A finished turn that ended on a failure -> a short line, else None: its last tool call's result was an error (the
    session gave up there). Told under «Failed», ahead of plain finished work."""
    if not t["ended"] or not t["tools"]:
        return None
    last = t["tools"][-1]
    r = t["results"].get(last.get("id"))
    if not (r and r.get("error")):
        return None
    n = sum(1 for x in t["results"].values() if x.get("error"))
    what = f'{last.get("name")} ({X.clip(last.get("what") or "", 60)})' if last.get("what") else str(last.get("name"))
    more = f" ({n} failed calls in that turn)" if n > 1 else ""
    return f"ended on a failed {what}: {X.clip(r.get('text') or '', 120)}{more}"


def unfinished(evs, now, stall_s=None):
    """What a session left unfinished -> [line]: its last turn stopped without ending and has been quiet longer than
    `stall_s` (the process died, hung or was interrupted mid-work), and background work it started (an agent, a
    background command) that never came back, or whose last notice says it is still waiting on its own work."""
    stall_s = STALL_S if stall_s is None else stall_s
    out = []
    ts_ = X.turns(evs)
    if ts_ and (ts_[-1]["user"] or ts_[-1]["said"] or ts_[-1]["tools"]) and not ts_[-1]["ended"]:
        t = ts_[-1]
        crashed = W.turn_crashed(t)
        is_stalled = (now - t["last"] > stall_s) or (crashed is not None and now - t["last"] > 30.0)
        # Claude Code auto-compaction writes a synthetic continuation user row with no tools/reply: not a dropped turn
        if is_stalled and not (not t["tools"] and not t["said"] and _COMPACT_HANDOFF.match(t["user"] or "")):
            last = ""
            if crashed is not None:
                ctl, cres = crashed
                what = f"{ctl['name']} ({X.clip(ctl['what'], 80)})" if ctl and ctl.get("what") else (ctl["name"] if ctl else "a tool call")
                err_lines = [ln.strip() for ln in (cres.get("text") or "").splitlines()
                             if ln.strip() and not ln.strip().startswith(("Created At:", "Completed At:"))]
                err_txt = X.clip(" ".join(err_lines) or " ".join((cres.get("text") or "").split()), 160)
                last = f"; failed: {what} — {err_txt}"
                verb = "crashed mid-work"
            else:
                verb = "stopped mid-work"
                if t["tools"]:
                    tl = t["tools"][-1]
                    last = f"; its last step: {tl['name']}" + (f" ({X.clip(tl['what'], 100)})" if tl["what"] else "")
                elif t["said"]:
                    last = f"; it last wrote «{X.clip(t['said'][-1], 120)}»"
            out.append(f"{verb} {X.age(now - t['last'])} ago and never finished that turn"
                       + (f" (asked «{X.clip(t['user'], 100)}»)" if t["user"] else "") + last)
    tools = {e["id"]: e for e in evs if e["k"] == "tool"}
    started = {}
    for e in evs:
        if e["k"] == "result" and not e["error"]:
            m = _LAUNCH.search(e["text"] or "")
            if m:
                started[m.group(1) or m.group(2)] = (e["at"], tools.get(e["id"]))
    for e in evs:
        if started and e["k"] in ("result", "notice", "user", "said"):     # (an agent's hand-back as a message)
            for task in [t for t in started if f'from="{t}"' in (e.get("text") or "")]:
                del started[task]
        if e["k"] == "bg" and e["task"] in started:
            if _STILL.search(e["summary"] or "") and len(e["result"] or "") < 600:      # (a progress notice, not its report)
                started[e["task"]] = (e["at"], started[e["task"]][1])
            else:
                del started[e["task"]]
    for _task, (at, tool) in sorted(started.items(), key=lambda kv: kv[1][0]):
        what = X.clip((tool or {}).get("what") or "background work", 100)
        out.append(f"background work «{what}» last heard from {X.age(now - at)} ago and never reported finished")
    return out


def unfinished_for(orch, key, evs, now, stall_s=None):
    """Unfinished stalls for `key`, excluding stalls already dismissed/acknowledged at this session's current last event."""
    if not evs:
        return []
    if orch is not None and hasattr(orch, "stall_dismissed"):
        last_at = max(e["at"] for e in evs)
        if orch.stall_dismissed(key[0], key[1], last_at):
            return []
    return unfinished(evs, now, stall_s=stall_s)


def _short(path):
    return ix._short(path)


def _base(p):
    return os.path.basename(str(p).rstrip("/")) or str(p)


def counts(evs, turns_):
    tools = [e for e in evs if e["k"] == "tool"]
    results = {e["id"]: e for e in evs if e["k"] == "result"}
    edited = list(dict.fromkeys(_base(e["path"]) for e in tools if e["kind"] == "edit" and e["path"]))
    c = {k: sum(1 for e in tools if e["kind"] == k) for k in ("command", "agent") + BIG}
    c["failures"] = sum(1 for e in tools if results.get(e["id"], {}).get("error"))
    c["bg"] = sum(1 for e in evs if e["k"] == "bg")
    c["exchanges"] = sum(1 for t in turns_ if X.is_exchange(t))
    parts = [f"{c['exchanges']} exchanges"]
    if edited:
        parts.append(f"{len(edited)} files edited ({', '.join(edited[:3])}{', …' if len(edited) > 3 else ''})")
    for k, word in (("command", "commands"), ("commit", "commits"), ("push", "pushes"), ("merge", "merges"),
                    ("pr", "PR actions"), ("deploy", "deploys/restarts"), ("agent", "subagents started"),
                    ("failures", "failed tool calls"), ("bg", "background results")):
        if c[k]:
            parts.append(f"{c[k]} {word}")
    return c, ", ".join(parts)


def items(evs, tools_by_id=None):
    """(at, weight, line) for the digest: consequential calls, failures (at the failed result; its call looked up in
    `tools_by_id` when it came in an earlier look), background results, the caller's prompts, its replies."""
    tools = dict(tools_by_id or {})
    tools.update({e["id"]: e for e in evs if e["k"] == "tool"})
    failed = {e["id"] for e in evs if e["k"] == "result" and e["error"]}
    out = []
    for e in evs:
        if e["k"] == "tool" and e["id"] not in failed:
            if e["kind"] in BIG:
                out.append((e["at"], 3, f"{e['kind']}: {X.clip(e['cmd'] or e['what'], 160)}"))
            elif e["kind"] == "agent":
                out.append((e["at"], 2, f"started a subagent: {X.clip(e['what'], 140)}"))
        elif e["k"] == "result" and e["error"]:
            t = tools.get(e["id"])
            what = f"{t['name']} ({t['what']})" if t else "a tool call"
            out.append((e["at"], 3, f"failed: {what} — {X.clip(e['text'], 160)}"))
        elif e["k"] == "bg":
            out.append((e["at"], 3, f"background {e['status']}: {X.clip(e['summary'], 140)}"
                        + (f" — {X.clip(e['result'], 200)}" if e["result"] else "")))
        elif e["k"] == "user":
            out.append((e["at"], 2, f"the user asked «{X.clip(e['text'], 140)}»"))
        elif e["k"] == "said":
            out.append((e["at"], 1, f"wrote «{X.clip(e['text'], 200)}»"))
    return out


class Digester:
    def __init__(self, orch, hours=24.0, active_tokens=2500):
        self.orch, self.hours, self.active_tokens = orch, hours, active_tokens
        self.followers = {}             # (cli, id) -> transcript.Follower
        self.opencode = {}              # id -> (updated, events)
        self.unseen = {}                # (cli, id) -> [events] not yet given by watch()
        self.told = set()               # (key, prompt) already told as waiting on this call
        self.stalls_told = set()        # (key, line head) already told as stopped unfinished (in the seed or an update)
        self.news_stalls = {}           # "cli:sid" -> last_ts of stalls included in the latest news() head
        self.last_head = None           # the head of the last seed (what was new at the last pick-up), for /calls
        self.warmed = None              # when the last refresh ended (None: never; the first pass is the slow one)
        self.last_watch_at = None       # when watch(refresh=True) or start_call() last swept all sessions on a call
        self.outside = None             # outside.Outside: reply files in watched folders, Codex runs outside the sessions
        self.mu = threading.RLock()

    def floor(self, now=None):
        return (self.orch.clock() if now is None else now) - self.hours * 3600

    def refresh(self, now=None):
        floor = self.floor(now)
        with self.mu:
            live = set()
            for cli in ("claude", "codex", "agy", "gemini"):
                if cli not in self.orch.clis or cli not in self.orch.stores:
                    continue
                st = self.orch.stores[cli]
                try:
                    recent = [s for s in st.list(400) if s.last >= floor and s.path] if st.available() else []
                except Exception:  # noqa: BLE001
                    recent = []
                for s in recent:
                    key = (cli, s.id)
                    live.add(key)
                    f = self.followers.get(key)
                    try:
                        if f is None or f.path != str(s.path):
                            f = self.followers[key] = X.Follower(cli, s.path, floor)
                            if self.warmed is not None:     # (became active since the last look: what is new of it)
                                new = [e for e in f.events if e["at"] >= self.warmed - 1]
                                if new:
                                    self.unseen.setdefault(key, []).extend(new)
                            continue
                        new = f.poll()
                        f.trim(floor)
                    except OSError:
                        continue
                    if new:
                        self.unseen.setdefault(key, []).extend(new)
            if "opencode" in self.orch.clis:
                self._opencode(floor, live)
            for key in [k for k in self.followers if k not in live]:
                del self.followers[key]
            self.warmed = self.orch.clock() if now is None else now

    def _opencode(self, floor, live):
        st = self.orch.stores["opencode"]
        try:
            recent = [s for s in st.list() if s.last >= floor] if st.available() else []
        except Exception:  # noqa: BLE001
            return
        for s in recent:
            key = ("opencode", s.id)
            live.add(key)
            old = self.opencode.get(s.id)
            if old and old[0] == s.last:
                continue
            exp = st.export(s.id)
            evs = X.opencode_events(exp) if isinstance(exp, dict) else []
            if old:
                seen = len(old[1])
                self.unseen.setdefault(key, []).extend(evs[seen:])
            self.opencode[s.id] = (s.last, evs)

    def events(self, key):
        if key[0] == "opencode":
            return list(self.opencode.get(key[1], (0, []))[1])
        f = self.followers.get(key)
        return list(f.events) if f else []

    def keys(self):
        return list(self.followers) + [("opencode", sid) for sid in self.opencode]

    def meta(self, key):
        try:
            return self.orch.stores[key[0]].find(key[1])
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------------------------------- the seed's digests
    def digest(self, key, since, now, writers=None):
        """-> (weight, last activity, lines) or None when nothing happened in it since `since` and it is not running."""
        all_evs = self.events(key)
        evs = [e for e in all_evs if e["at"] >= since]
        run = X.running(all_evs, now)
        cli, sid = key
        wmap = writers.get(cli) if writers is not None else None
        s = self.meta(key)
        if not hasattr(self.orch, "waits_of"):
            waits = []
        elif wmap is not None:
            waits = self.orch.waits_of(cli, sid, evs=all_evs, meta=s, writer=wmap.get(sid))
        else:
            waits = self.orch.waits_of(cli, sid, evs=all_evs, meta=s)
        ts_all = X.turns(all_evs)
        crashed_all = bool(ts_all and W.turn_crashed(ts_all[-1]) is not None)
        stalls = [] if (run and not crashed_all) else unfinished_for(self.orch, key, all_evs, now)[:3]
        if not evs and not run and not waits and not stalls:
            return None
        h = self.orch.handle(cli, sid)
        state, w = self.orch.state_of(cli, sid, writers=wmap, meta=s)
        where = {"running": "running here", "running-terminal": "running in a terminal or app",
                 "open-terminal": "open in a terminal or app", "running?": "seems busy"}.get(state, "")
        title = s.name() if s else sid
        head = f'{h} {cli} "{X.clip(title, 70)}" ({_short(s.folder) if s else "?"})' + (f", {where}" if where else "")
        lines = [head]
        for w in waits:
            lines.append(f"  WAITING ON YOU: {w.line(now)}")
        if not waits:
            q = W.asked_you(all_evs)
            if q and evs:
                lines.append(f"  its last reply asked you: «{q}»")
        if run:
            lines.append(f"  {run}")
        for u in stalls:
            lines.append(f"  UNFINISHED: {u}")
        aim = s.first if s and s.first and s.first != s.title else ""
        prompts = [e["text"] for e in evs if e["k"] == "user"]
        if aim or prompts:
            lines.append("  " + " · ".join(x for x in (f"aim: «{X.clip(aim, 120)}»" if aim else "",
                                                         f"lately: «{X.clip(prompts[-1], 120)}»" if prompts else "") if x))
        c, said = counts(evs, X.turns(evs))
        lines.append(f"  since {X.hm(since)}: {said}")
        known = {e["id"]: e for e in all_evs if e["k"] == "tool"}
        all_its = items(evs, known)
        its = sorted(all_its, key=lambda i: (-i[1], -i[0]))[:PER_SESSION]
        lines += [f"  [{X.hm(at)}] {text}" for at, _w, text in sorted(its, key=lambda i: -i[0])]
        if len(all_its) > PER_SESSION:
            lines.append(f"  … more: read_session {h} since={X.iso(since)}")
        last = max([e["at"] for e in evs] or [s.last if s else 0])
        if run or now - last < ACTIVE_S:
            lines += self.deep(all_evs, self.active_tokens * 4)
        weight = (3 if run else 0) + (2 if any(c[k] for k in BIG) or c["failures"] else 0) + (1 if c["bg"] else 0) + \
            (5 if waits else 0) + (4 if stalls else 0)
        return weight, last, lines

    @staticmethod
    def deep(evs, chars):
        """An active session's current and recent turns in full (the caller's words, its words, each tool call with a short
        result, background work), newest last, within `chars`: enough to talk about it, not just its last replies."""
        ex = [t for t in X.turns(evs) if X.is_exchange(t)]
        blocks = []
        used = 0
        for t in reversed(ex):
            block = ["    " + ln for ln in _turn(t, full=True, cut=DEEP_RESULT)]
            size = sum(len(x) + 1 for x in block)
            if blocks and used + size > chars:
                break
            if size > chars:                    # (the current turn alone is longer: its start and its newest part)
                tail, room = [], chars - len(block[0]) - 8
                for ln in reversed(block[1:]):
                    if room - len(ln) - 1 < 0:
                        break
                    tail.insert(0, ln)
                    room -= len(ln) + 1
                block = block[:1] + ["    …"] + tail
                size = sum(len(x) + 1 for x in block)
            blocks.insert(0, block)
            used += size
        if not blocks:
            return []
        return [f"  its recent turns in full ({len(blocks)} of {len(ex)}):"] + [ln for b in blocks for ln in b]

    def _ignored_for_session(self, key, meta=None):
        """Return active caller 'ignore' directive matching this session's identity (title/folder/handle/ref), else None."""
        fn = getattr(self.orch, "ignored_directive_for", None)
        if fn is None:
            return None
        cli, sid = key
        s = meta if meta is not None else self.meta(key)
        name = s.name() if s else ""
        folder_base = os.path.basename((s.folder or "").rstrip("/")) if s and s.folder else ""
        identity = f"{name} {folder_base}".strip()
        h = self.orch.handle(cli, sid)
        return fn(identity, session_ref=f"{cli}:{sid}", handle=h)

    def render(self, since, budget_tokens=4000, now=None, card_of=None, writers=None):
        """The seed's part from the sessions: the head (what is new since `since`), then each active session's digest,
        or its live state card when `card_of` is given (orchestra.seed = "cards": card_of(key, now) -> text)."""
        now = self.orch.clock() if now is None else now
        card_takes_writers = (card_of is not None and "writers" in inspect.signature(card_of).parameters)
        with self.mu:
            ks = self.keys()
            clis = {k[0] for k in ks}
            if writers is None:
                writers = (self.orch._writers_all(clis) if hasattr(self.orch, "_writers_all")
                           else {c: self.orch._writers(c) for c in clis})
            ds = []
            for k in ks:
                if self._ignored_for_session(k) is not None:
                    continue
                d = self.digest(k, since, now, writers=writers)
                if d and card_of is not None:
                    try:
                        c = card_of(k, now, writers=writers) if card_takes_writers else card_of(k, now)
                    except Exception:  # noqa: BLE001 (its digest, then)
                        c = None
                    if c:
                        d = (d[0], d[1], c.splitlines())
                if d:
                    ds.append(d)
            head = self.news(ks, since, now, writers)
        self.last_head = [f"(at the pick-up of {X.hm(now)})"] + head
        ds.sort(key=lambda d: (-d[0], -d[1]))
        budget = budget_tokens * 4
        if sum(len(x) + 1 for x in head) > budget * 0.6:        # (the head first, but within part of the budget)
            kept, size = [], 0
            for ln in head:
                if size + len(ln) + 1 > budget * 0.6 - 40:
                    kept.append("- … (more: list_sessions)")
                    break
                kept.append(ln)
                size += len(ln) + 1
            head = kept
        out = head + ([f"## Active and recent sessions: their state cards ({X.hm(since)} to {X.hm(now)})",
                       "Each card as of the pick-up, every line with its time; running and most consequential first. "
                       "read_cards for a card now, read_session for the whole story."] if card_of is not None else
                      [f"## Active and recent sessions: what each did since the last call ({X.hm(since)}; now {X.hm(now)})",
                       "From each session's own transcript, running and most consequential first. read_session for the "
                       "whole story (since=, full=true)."])
        shown = 0
        used = sum(len(x) + 1 for x in out)
        for _w, _last, lines in ds:
            block = sum(len(x) + 1 for x in lines)
            if used + block > budget:
                room = []
                for ln in lines:
                    if used + len(ln) + 1 > budget - 60:
                        break
                    room.append(ln)
                    used += len(ln) + 1
                if room:
                    out += room + ["  … (read_session for more)"]
                    shown += 1
                break
            out += lines
            used += block
            shown += 1
        if shown < len(ds):
            out.append(f"{len(ds) - shown} more sessions were active (their index lines; read_session).")
        if not ds:
            out.append("No session did anything since then.")
        return "\n".join(out)

    def news(self, ks, since, now, writers=None):
        """The head of the seed: what is new since the last call the caller heard, by what it means for him: waiting on him,
        failed, stopped unfinished, finished, running now. Each session once, under its most pressing state.
        Sessions or watched files matching an active caller 'ignore' directive are collapsed into a brief muted bucket."""
        cats = {"wait": [], "failed": [], "stalled": [], "done": [], "run": []}
        muted: dict[str, list[str]] = {}
        shown_stalls = {}
        for key in ks:
            evs = self.events(key)
            if not evs:
                continue
            cli, sid = key
            s = self.meta(key)
            wmap = writers.get(cli) if writers is not None else None
            label = f'{self.orch.handle(cli, sid)} "{X.clip(s.name() if s else sid, 60)}"'
            ign = self._ignored_for_session(key, s)
            if not hasattr(self.orch, "waits_of"):
                waits = []
            elif wmap is not None:
                waits = self.orch.waits_of(cli, sid, evs=evs, meta=s, writer=wmap.get(sid))
            else:
                waits = self.orch.waits_of(cli, sid, evs=evs, meta=s)
            run = X.running(evs, now)
            if waits:
                if ign is not None:
                    muted.setdefault(ign["topic"], []).append(f"{label} (waiting on you: {waits[0].kind})")
                else:
                    cats["wait"].append(f"- {label}: {waits[0].line(now)}")
                continue
            stalls = [] if run else unfinished_for(self.orch, key, evs, now)
            if stalls:
                from . import freshness as F
                sup = F.superseded_stall(self, key, evs, meta=s)
                if sup is None:
                    if ign is not None:
                        muted.setdefault(ign["topic"], []).append(f"{label} (stopped unfinished)")
                    else:
                        cats["stalled"].append(f"- {label}: " + "; ".join(stalls[:2]))
                        shown_stalls[f"{cli}:{sid}"] = max(e["at"] for e in evs)
                continue
            if run:
                if ign is not None:
                    muted.setdefault(ign["topic"], []).append(f"{label} (running now)")
                else:
                    cats["run"].append(f"- {label}: {run}")
                continue
            ex = [t for t in X.turns(evs) if X.is_exchange(t)]
            if ex and ex[-1]["ended"] and ex[-1]["last"] >= since and \
                    not (ex[-1]["said"] and ex[-1]["said"][-1].strip() in QUIET_REPLIES):
                t = ex[-1]
                bad = failed_end(t)
                if ign is not None:
                    what = f"failed at {X.hm(t['last'])}" if bad else f"new update at {X.hm(t['last'])}"
                    muted.setdefault(ign["topic"], []).append(f"{label} ({what})")
                    continue
                ht, words = headline([x for x in ex if x["last"] >= since] or ex[-1:])
                big = bool(VERDICT.search(words or "")) or len((words or "").strip()) >= 180
                summary = X.clean_summary(words, RESULT_SUMMARY_CHARS if big else 400) if words else ""
                trunc = f" (truncated: call read_session {self.orch.handle(cli, sid)} turns=1 before summarizing)" if summary.endswith("…") else ""
                said = f": «{summary}»{trunc}" if summary else ""
                if bad:
                    cats["failed"].append(f"- {label} at {X.hm(t['last'])}: {bad}{said}")
                elif big:                   # (a verdict, a review, a reply: what the caller waits on, first)
                    cats["done"].insert(0, f"- {label} finished at {X.hm(t['last'])} WITH A RESULT{said}")
                else:
                    cats["done"].append(f"- {label} finished at {X.hm(t['last'])}{said}")
        self.news_stalls = shown_stalls
        out = [f"## New since the last call you heard ({X.hm(since)}, {X.age(now - since)} ago)",
               "Told first, in this order; stopped-unfinished work is news even when nothing runs."]
        if self.outside is not None:        # (reply files and outside runs: the head's first news)
            ign_fn = getattr(self.orch, "ignored_directive_for", None)
            out_lines = self.outside.news(since, now)
            if ign_fn is not None:
                kept_out = []
                for ln in out_lines:
                    if ln.startswith("- "):
                        m_ign = ign_fn(ln)
                        if m_ign is not None:
                            short = X.clip(ln[2:].split(":", 1)[0], 80)
                            muted.setdefault(m_ign["topic"], []).append(short)
                            continue
                    kept_out.append(ln)
                # Drop orphan watched-folder heading if every file bullet under it was muted
                if len(kept_out) == 1 and kept_out[0].startswith("Replies and reports written"):
                    kept_out = []
                out += kept_out
            else:
                out += out_lines
        empty = []
        for k, title in (("wait", "Waiting on you"), ("failed", "Failed"), ("stalled", "Stopped unfinished"),
                         ("done", "Finished since then"),
                         ("run", "Running now")):
            if not cats[k]:
                empty.append(title.lower())
                continue
            out.append(f"{title}:")
            out += cats[k][:8]
            if len(cats[k]) > 8:
                out.append(f"- … {len(cats[k]) - 8} more (list_sessions)")
        if empty:
            out.append("None: " + ", ".join(empty) + ".")
        if muted:
            out.append(
                "Ignored/muted topics with new activity (caller previously asked to ignore these — DO NOT give a full "
                "update; briefly mention there is an update and ask whether they want to get back on it or keep ignoring it):"
            )
            for topic, items_m in muted.items():
                shown = "; ".join(items_m[:4])
                more = f" (+{len(items_m) - 4} more)" if len(items_m) > 4 else ""
                out.append(f"- «{topic}»: {shown}{more}")
        return out

    def driven_tools(self):
        """The new tool calls of the terminal sessions the talker drives on this call (it sent to them), read now from
        their transcripts, as (name, input) for the call page; what is read also waits for watch()."""
        tools, _urgent = self.poll_driven()
        return [(name, inp) for name, inp, _key in tools]

    def poll_driven(self):
        """Poll driven terminal sessions once: -> ([(name, input, (cli, sid))], has_urgent_update).
        Urgent updates are replies (`said`), background completions (`bg`), tool errors, or turn ends (`end`),
        so Warm can deliver them right away instead of waiting up to `watch_s`."""
        with self.orch.mu:
            keys = [k for k in self.orch.driven if k not in self.orch.runs]   # (its own runs report their tools)
        out, urgent = [], False
        with self.mu:
            for key in keys:
                f = self.followers.get(key)
                if f is None:
                    continue
                try:
                    new = f.poll()
                except OSError:
                    continue
                if new:
                    self.unseen.setdefault(key, []).extend(new)
                    if any(e["k"] in ("said", "bg", "end") or (e["k"] == "result" and e.get("error")) for e in new):
                        urgent = True
                out += [(*page_input(e), key) for e in new if e["k"] == "tool"]
        return out, urgent

    def start_call(self, writers=None):
        """A call starts: what is queued for watch() is in the seed already."""
        with self.mu:
            self.unseen.clear()
        ks = self.keys()
        if writers is None and hasattr(self.orch, "waits_of"):
            clis = {k[0] for k in ks}
            writers = (self.orch._writers_all(clis) if hasattr(self.orch, "_writers_all")
                       else {c: self.orch._writers(c) for c in clis})
        self.told = set()
        if hasattr(self.orch, "waits_of"):
            for k in ks:
                wmap = (writers or {}).get(k[0])
                ws = (self.orch.waits_of(*k, evs=self.events(k), writer=wmap.get(k[1]))
                      if wmap is not None else self.orch.waits_of(*k, evs=self.events(k)))
                for w in ws:
                    self.told.add((k, w.tool_id or w.what))
        now = self.orch.clock()
        self.last_watch_at = now
        self.stalls_told = {(k, _stall_tag(u)) for k in ks for u in unfinished_for(self.orch, k, self.events(k), now)}

    # ------------------------------------------------------------------------------------------- during a call
    def watch(self, refresh=True):
        """-> update lines for what the sessions (not those the line runs: their runs report) did since the last look."""
        if refresh:
            self.refresh()
            self.last_watch_at = self.orch.clock()
        with self.mu:
            unseen, self.unseen = self.unseen, {}
        with self.orch.mu:
            mine = set(self.orch.runs)
            driven = set(getattr(self.orch, "driven", ()))
        out = []
        for key, evs in unseen.items():
            if key in mine:
                continue
            if self._ignored_for_session(key) is not None:
                continue
            h = self.orch.handle(*key)
            known = {e["id"]: e for e in self.events(key) if e["k"] == "tool"}
            ends = [e for e in evs if e["k"] == "end"]
            said = [e for e in evs if e["k"] == "said"]
            result_words = (said[-1]["text"] if said else "") if ends else ""
            has_result = bool(result_words and (VERDICT.search(result_words) or len(result_words.strip()) >= 180))
            # Suppress routine mid-turn `wrote «...»` progress chatter (w == 1) from undriven background sessions
            # while they are still running so they don't trigger standalone 20 s `[silent]` LLM update turns.
            # Turn ends, results, failures, commits/PRs/deploys, background completions, subagents, waits, stalls,
            # and voice-driven sessions still pass immediately.
            min_w = 1 if (ends or key in driven) else 2
            final_said_id = id(said[-1]) if (has_result and said) else None
            ev_for_items = [e for e in evs if id(e) != final_said_id] if final_said_id is not None else evs
            lines = [text for _at, w, text in items(ev_for_items, known) if w >= min_w]
            for text in lines:
                out.append(f"{h}: {text}")
            if said and getattr(self.orch, "flagged", None) is not None:
                from . import freshness as F
                line = F.note(self.orch, self, key, " ".join(e["text"] for e in said[-3:]), said[-1]["at"],
                              self.orch.flagged)
                if line:
                    out.append(line)
            if ends:
                if has_result:
                    summary = X.clean_summary(result_words, RESULT_SUMMARY_CHARS)
                    trunc = f" (truncated: call read_session {h} turns=1 before summarizing)" if summary.endswith("…") else ""
                    out.append(f"{h} finished its turn WITH A RESULT: «{summary}»{trunc} (tell the caller now, first)")
                else:
                    out.append(f"{h}: its turn ended.")
        out += self.waits_news()
        out += self.stalls_news(mine)
        return out

    def stalls_news(self, mine=()):
        """Sessions (not my runs) that stopped unfinished since the call began, once each per call."""
        now = self.orch.clock()
        out = []
        for key in self.keys():
            if key in mine:
                continue
            if self._ignored_for_session(key) is not None:
                continue
            evs = self.events(key)
            if X.running(evs, now):
                continue
            for u in unfinished_for(self.orch, key, evs, now):
                tag = (key, _stall_tag(u))
                if tag in self.stalls_told:
                    continue
                self.stalls_told.add(tag)
                out.append(f"{self.orch.handle(*key)} stopped unfinished: {u}. (tell the caller)")
        return out

    def waits_news(self, writers=None):
        """Sessions (not my runs: they report their own) newly waiting on the caller, once per prompt per call."""
        if not hasattr(self.orch, "waits_of"):
            return []
        now = self.orch.clock()
        with self.orch.mu:
            mine = set(self.orch.runs)
        ks = [k for k in self.keys() if k not in mine and k[0] != "opencode"]
        if writers is None:
            clis = {k[0] for k in ks}
            writers = (self.orch._writers_all(clis) if hasattr(self.orch, "_writers_all")
                       else {c: self.orch._writers(c) for c in clis})
        out = []
        for key in ks:
            wmap = (writers or {}).get(key[0])
            ws = (self.orch.waits_of(*key, evs=self.events(key), writer=wmap.get(key[1]))
                  if wmap is not None else self.orch.waits_of(*key, evs=self.events(key)))
            for w in ws:
                tag = (key, w.tool_id or w.what)
                if tag in self.told:
                    continue
                self.told.add(tag)
                ign = self._ignored_for_session(key)
                if ign is not None:
                    out.append(f"{self.orch.handle(*key)} is {w.line(now)}. "
                               f"(ignored topic «{ign['topic']}» — mention only briefly if blocking, or stay [silent])")
                else:
                    out.append(f"{self.orch.handle(*key)} is {w.line(now)}. (answer_prompt on the caller's word)")
        return out


def page_input(e):
    """A transcript tool event -> (name, input) as the call page's tool lines read a tool call (page_state.tool_line)."""
    if e["cmd"]:
        return "Bash", {"command": e["cmd"]}
    if e["kind"] == "edit":
        return "Edit", {"file_path": e["path"]}
    return e["name"], {"file_path": e["what"], "path": e["what"], "pattern": e["what"], "url": e["what"],
                       "description": e["what"], "prompt": e["what"]}


# --------------------------------------------------------------------------------------------------- read_session
READ_WINDOWS = (2 * 86400, 14 * 86400)      # a read by turns looks back this far, then this far for too few


def session_events(orch, cli, sid, since, meta=None):
    if cli == "opencode":
        exp = orch.stores["opencode"].export(sid)
        return [e for e in X.opencode_events(exp) if e["at"] >= since] if isinstance(exp, dict) else None
    s = meta if meta is not None else orch.stores[cli].find(sid)
    if s is None or not s.path:
        return None
    return X.events(cli, s.path, since)


def read(orch, cli, sid, turns=6, since=None, before=None, full=False, at=None, meta=None, max_chars=None):
    max_chars = READ_MAX_CHARS if max_chars is None else max_chars
    now = orch.clock()
    start = X.since_arg(since, now) if since else None
    end = X.since_arg(before, now) if before else None
    one = X.since_arg(at, now) if at else None
    for name, val, raw in (("since", start, since), ("before", end, before), ("at", one, at)):
        if raw and val is None:
            raise LookupError(f"{name} must be like 3h, 40m, 1d or an ISO time, not «{raw}»")
    if meta is None and cli != "opencode":
        meta = orch.stores[cli].find(sid)
    windows = [start] if start is not None else [one - 60] if one is not None else [now - w for w in READ_WINDOWS]
    for w in windows:
        evs = session_events(orch, cli, sid, w, meta=meta)
        if evs is None:
            raise LookupError(f"{cli}:{sid} has no transcript in {orch.adapters[cli].label}'s store")
        ex = [t for t in X.turns(evs) if X.is_exchange(t) and (end is None or t["at"] < end)]
        if start is not None or one is not None or len(ex) >= turns:
            break
    all_turns = X.turns(evs)
    out = []
    run = X.running(evs, now)
    out.append(run or "its last turn has ended")
    if one is not None:
        hit = next((t for t in all_turns if abs(t["at"] - one) < 1.0), None) or \
            next((t for t in all_turns if t["at"] >= one), None)
        if hit is None:
            return out + [f"no turn at {X.iso(one)}"]
        return out + _turn(hit, full=True, cut=UNLIMITED if max_chars >= UNLIMITED else TURN_CUT)
    ex = [t for t in all_turns if X.is_exchange(t) and (end is None or t["at"] < end)]
    total = len(ex)
    page = ex if start is not None and end is None and len(ex) <= turns * 4 else ex[-turns:]
    blocks, used = [], 0
    whole = max_chars >= UNLIMITED          # (chars=0: nothing in the page is cut)
    for t in reversed(page):
        block = _turn(t, full=full, cut=UNLIMITED if whole else RESULT_CUT)
        bchars = sum(len(ln) + 1 for ln in block)
        if blocks and max_chars and used + bchars > max_chars:
            break
        blocks.append((t, block))
        used += bchars
    blocks.reverse()
    shown_turns = [t for t, _b in blocks]
    quiet = sum(1 for t in all_turns if not X.is_exchange(t) and (not shown_turns or t["at"] >= shown_turns[0]["at"]))
    clipped = len(shown_turns) < len(page)
    out.append(f"{len(shown_turns)} of {total} exchanges in this window"
               + (f"; {quiet} turns of notices only, not shown" if quiet else "")
               + ("; trimmed to size budget" if clipped else ""))
    for _t, block in blocks:
        out += block
    if shown_turns and (total > len(shown_turns) or start is None):
        out.append(f"earlier: read_session before={X.iso(shown_turns[0]['at'])}; one turn whole: at=<its time>; "
                   "tool calls and results: full=true")
    return out


def _turn(t, full, cut):
    whole = cut >= UNLIMITED
    out = [f"[{X.iso(t['at'])}] " + (f"user: {t['user'] if whole else X.clip(t['user'], 600 if cut <= RESULT_CUT else 4000)}" if t["user"]
                                      else "(it went on by itself)")]
    for e in t["bg"]:
        out.append(f"  background {e['status']}: {X.clip(e['summary'], 200)}" + (f" — {X.clip(e['result'], cut)}"
                                                                                 if e["result"] else ""))
    if full:
        for e in t["tools"]:
            r = t["results"].get(e["id"])
            what = e['cmd'] or e['path'] or e['what']
            out.append(f"  → {e['name']}: {what if whole else X.clip(what, 300)}")
            if r is not None:
                text = " ".join((r["text"] or "").split())
                more = f" (+{len(text) - cut} chars: at={X.iso(t['at'])})" if len(text) > cut else ""
                out.append(f"    ← {'FAILED ' if r['error'] else ''}{text[:cut]}{more}")
    elif t["tools"]:
        c, said = counts([*t["tools"], *t["results"].values()], [])
        out.append(f"  [{len(t['tools'])} tool calls: {said.split(', ', 1)[1] if ', ' in said else 'reads and lookups'}]")
    if t["said"]:
        said = "\n".join(t["said"])
        out.append(f"  it: {said if whole else X.clip(said, 600) if cut <= RESULT_CUT else said[:8000]}")
    if not t["ended"]:
        out.append("  (turn not ended)")
    return out


class Warm:
    """Keeps the digester warm in the background, and during a call gives the talker what changed (watch)."""

    def __init__(self, digester, on_update, in_call, every_s=30.0, watch_s=20.0, on_tool=None, tools_s=2.0):
        self.d, self.on_update, self.in_call = digester, on_update, in_call
        self.every_s, self.watch_s, self.on_tool, self.tools_s = every_s, watch_s, on_tool, tools_s
        self._stop = threading.Event()

    def start(self):
        def loop():
            last = tools = outside = 0.0
            while not self._stop.wait(0.5):
                now = time.monotonic()
                try:
                    if self.in_call() and now - tools >= self.tools_s:
                        tools = now
                        tool_rows, urgent = self.d.poll_driven()
                        if self.on_tool is not None:
                            for name, inp, key in tool_rows:
                                if hasattr(self.d.orch, "_emit_tool") and self.on_tool is getattr(self.d.orch, "on_tool", None):
                                    self.d.orch._emit_tool(name, inp, cli=key[0], sid=key[1])
                                else:
                                    meta = self.d.orch.session_meta(*key) if hasattr(self.d.orch, "session_meta") else None
                                    if meta is not None:
                                        import inspect
                                        try:
                                            params = list(inspect.signature(self.on_tool).parameters.values())
                                            pos = [p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
                                            has_var = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
                                            if has_var or len(pos) >= 3:
                                                self.on_tool(name, inp, meta)
                                                continue
                                        except (TypeError, ValueError):
                                            pass
                                    self.on_tool(name, inp)
                        if urgent:
                            for line in self.d.watch(refresh=False):
                                self.on_update(line)
                    if self.d.outside is not None and now - outside >= OUTSIDE_S:
                        outside = now
                        news = self.d.outside.poll()        # (between calls too: the pick-up reads files by time)
                        if self.in_call():
                            ign_fn = getattr(self.d.orch, "ignored_directive_for", None)
                            for line in news:
                                if ign_fn is not None and ign_fn(line) is not None:
                                    continue
                                self.on_update(line)
                    if self.in_call():
                        if now - last >= self.watch_s:
                            last = now
                            for line in self.d.watch():
                                self.on_update(line)
                    elif now - last >= self.every_s:
                        last = now
                        self.d.refresh()
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=loop, daemon=True).start()
        return self

    def close(self):
        self._stop.set()
