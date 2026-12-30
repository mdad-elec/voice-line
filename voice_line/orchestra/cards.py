"""Live state cards (docs/orchestrator.md, «State cards»): one short card per session followed by the digester, rebuilt
from its own transcript every few seconds, every line stamped with its time. The talker reads a card (read_cards) to know
where a piece of work stands now, instead of retelling what it remembers; the seed can carry the cards in place of the
longer digests (orchestra.seed = "cards").

    Cards(digester, orch, folder)   .card(key) -> text | None    .all(since) -> [text]    .write() -> files on disk
                                    .start(every_s)              (a background writer; also the /calls page reads them)

A card says, each with when:
    what the session is and where it runs; its goal (its first prompt) and the last thing it was asked
    what it is doing now, or since when it has been idle
    its last result (a verdict, a review, a reply), and whether later turns may have superseded it
    what waits on the caller, what stopped unfinished
    the last message it sent to the caller (Telegram, `openclaw message send`) and its last write (edit, commit, push)
    its newest consequential steps (ITEMS of them)
Deterministic: no model, no tokens."""
from __future__ import annotations

import os
import pathlib
import re
import threading
import time

from . import digest as DG
from . import transcript as X
from . import waiting as W

ITEMS = 6                   # a card's newest consequential steps (limits.card_items)
# a message the session sent the caller: OpenClaw's own send, or the Telegram Bot API (a command that only mentions
# Telegram is not one: 2026-12-12 an `rm` of helper files showed as "the last message it sent you")
# Only where a command starts (the line's start, or after ; && || | $( or a newline): text that merely quotes such a
# command (a commit message, a heredoc) is not a send.
_CMD = r"(?:^|[;&|\n]|\$\()\s*(?:\w+=\S*\s+)*"
SENT = re.compile(_CMD + r"(?:\S*/)?openclaw\s+message\s+send\b|" + _CMD + r"curl\b[^\n;&|]*api\.telegram\.org/bot\S*/send",
                  re.I)
WRITES = ("edit", "commit", "push", "merge", "deploy", "pr")


def _at(t, now=None):
    """[hh:mm] for today (UTC, as X.hm), [MM-DD hh:mm] for another day: yesterday's 13:09 never reads as today's."""
    if now is not None and time.strftime("%Y-%m-%d", time.gmtime(t)) != time.strftime("%Y-%m-%d", time.gmtime(now)):
        return f"[{time.strftime('%m-%d', time.gmtime(t))} {X.hm(t)}]"
    return f"[{X.hm(t)}]"


def _sent(e):
    """A tool event that sent the caller a message -> its text (cut), else None."""
    if e["k"] != "tool":
        return None
    what = e.get("cmd") or e.get("what") or ""
    low = what.lower()
    if "openclaw" not in low and "api.telegram.org" not in low:
        return None
    if not SENT.search(what) or re.search(r"openclaw\s+message\s+send\s+(?:-h|--help)\b", what):
        return None
    m = re.search(r"--(?:message|text)\s+(?:\"([^\"]*)\"|'([^']*)'|(\S+))", what)
    return X.clip(next((g for g in (m.groups() if m else ()) if g), what), 200)


class Cards:
    def __init__(self, digester, orch, folder=None):
        self.d, self.orch = digester, orch
        self.folder = pathlib.Path(folder) if folder else None
        self._stop = threading.Event()
        self.written = None                     # when the cards were last written (None: never)

    # ------------------------------------------------------------------------------------------- one card
    def card(self, key, now=None, writers=None, bag=None):
        now = self.orch.clock() if now is None else now
        evs = self.d.events(key)
        s = self.d.meta(key)
        if not evs and s is None:
            return None
        cli, sid = key
        h = self.orch.handle(cli, sid)
        title = s.name() if s else sid
        last = max([e["at"] for e in evs] or [s.last if s else 0])
        if writers is not None:
            wmap = writers.get(cli)
        elif hasattr(self.orch, "_writers"):
            wmap = self.orch._writers(cli)
        else:
            wmap = None
        try:
            state, _w = self.orch.state_of(cli, sid, writers=wmap, meta=s)
        except Exception:  # noqa: BLE001
            state = ""
        where = {"running": "running here (a run of mine)", "running-terminal": "running in a terminal or app",
                 "open-terminal": "open in a terminal or app, idle", "running?": "seems busy"}.get(state, "")
        out = [f'{h} {cli} "{X.clip(title, 80)}" ({DG._short(s.folder) if s and s.folder else "?"}) — card at {X.hm(now)}']
        run = X.running(evs, now)
        if run:
            out.append(f"{_at(last, now)} doing now: {run}" + (f"; {where}" if where else ""))
        else:
            out.append(f"{_at(last, now)} idle since then" + (f"; {where}" if where else ""))
        users = [e for e in evs if e["k"] == "user"]
        if s and s.first:
            out.append(f"{_at(users[0]['at'] if users else (s.last if s else now), now)} goal: «{X.clip(s.first, 160)}»")
        if users:
            out.append(f"{_at(users[-1]['at'], now)} last asked: «{X.clip(users[-1]['text'], 200)}»")
        ex = [t for t in X.turns(evs) if X.is_exchange(t)]
        verdict = None
        for i in range(len(ex) - 1, -1, -1):
            said = ex[i]["said"][-1] if ex[i]["said"] else ""
            if said and DG.VERDICT.search(said) and said.strip() not in DG.QUIET_REPLIES:
                verdict = (i, ex[i], said)
                break
        if verdict:
            i, t, said = verdict
            later = len(ex) - 1 - i
            cleaned = X.clean_summary(said, DG.RESULT_SUMMARY_CHARS)
            trunc = f" (truncated: read_session {h} turns=1 for full report)" if cleaned.endswith("…") else ""
            out.append(f"{_at(t['last'], now)} last result: «{cleaned}»{trunc}"
                       + (f" (SUPERSEDED? {later} later turn{'s' if later > 1 else ''}: read_session before stating it)"
                          if later else ""))
        elif ex and ex[-1]["said"]:
            _t, words = DG.headline(ex)
            if words:
                cleaned = X.clean_summary(words, 600)
                trunc = f" (truncated: read_session {h} turns=1)" if cleaned.endswith("…") else ""
                out.append(f"{_at(ex[-1]['last'], now)} last reply: «{cleaned}»{trunc}")
        try:
            if not hasattr(self.orch, "waits_of"):
                waits = []
            elif wmap is not None:
                waits = self.orch.waits_of(cli, sid, evs=evs, meta=s, writer=wmap.get(sid))
            else:
                waits = self.orch.waits_of(cli, sid, evs=evs, meta=s)
        except Exception:  # noqa: BLE001
            waits = []
        for w in waits:
            out.append(f"{_at(getattr(w, 'at', now) or now, now)} WAITING ON YOU: {w.line(now)}")
        if not waits:
            q = W.asked_you(evs)
            if q:
                out.append(f"{_at(last, now)} its last reply asked you: «{X.clip(q, 200)}»")
        ts_cur = X.turns(evs)
        crashed_cur = bool(ts_cur and W.turn_crashed(ts_cur[-1]) is not None)
        if not run or crashed_cur:
            stalls = DG.unfinished_for(self.orch, key, evs, now)[:2]
            if stalls:
                from . import freshness as F
                sup = F.superseded_stall(self.d, key, evs, meta=s, bag=bag)
                note = (f" (SUPERSEDED by {self.orch.handle(*sup.key)} {_at(sup.at, now)}: {sup.what})"
                        if sup is not None else "")
                for u in stalls:
                    out.append(f"{_at(last, now)} UNFINISHED: {u}{note}")
        sent = [(e["at"], _sent(e)) for e in evs if e["k"] == "tool"]
        sent = [x for x in sent if x[1]]
        if sent:
            out.append(f"{_at(sent[-1][0], now)} last message it sent you: «{sent[-1][1]}»")
        writes = [e for e in evs if e["k"] == "tool" and e.get("kind") in WRITES]
        if writes:
            e = writes[-1]
            out.append(f"{_at(e['at'], now)} last write: {e['kind']} {X.clip(e.get('path') or e.get('cmd') or e.get('what') or '', 140)}")
        known = {e["id"]: e for e in evs if e["k"] == "tool"}
        its = sorted(DG.items(evs, known), key=lambda i: -i[0])[:ITEMS]
        if its:
            out.append("recent:")
            out += [f"  {_at(at, now)} {text}" for at, _w, text in its]
        return "\n".join(out)

    # ------------------------------------------------------------------------------------------- all cards
    def keys(self, since=None, now=None):
        """The followed sessions written to since `since` (default: all followed), newest first."""
        now = self.orch.clock() if now is None else now
        rows = []
        for key in self.d.keys():
            evs = self.d.events(key)
            last = max([e["at"] for e in evs] or [0])
            if since is None or last >= since or X.running(evs, now):
                rows.append((last, key))
        return [k for _l, k in sorted(rows, key=lambda r: -r[0])]

    def all(self, since=None, now=None):
        ks = self.keys(since, now)
        writers = self.orch._writers_all({k[0] for k in ks}) if hasattr(self.orch, "_writers_all") else None
        from . import freshness as F
        bag = F.bag(self.d) if hasattr(self.d, "mu") else None
        out = []
        for key in ks:
            try:
                c = self.card(key, now, writers=writers, bag=bag)
            except Exception:  # noqa: BLE001
                c = None
            if c:
                out.append(c)
        return out

    def write(self, now=None):
        """Every followed session's card to <folder>/<cli>-<id>.md (0600 in a 0700 folder); cards of sessions no longer
        followed are removed. -> how many were written."""
        if self.folder is None:
            return 0
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.folder, 0o700)
        except OSError:
            pass
        ks = self.keys(now=now)
        writers = self.orch._writers_all({k[0] for k in ks}) if hasattr(self.orch, "_writers_all") else None
        from . import freshness as F
        bag = F.bag(self.d) if hasattr(self.d, "mu") else None
        keep, n = set(), 0
        for key in ks:
            try:
                c = self.card(key, now, writers=writers, bag=bag)
            except Exception:  # noqa: BLE001
                c = None
            if not c:
                continue
            name = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{key[0]}-{key[1]}") + ".md"
            keep.add(name)
            p = self.folder / name
            tmp = p.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(c + "\n")
            os.replace(tmp, p)
            n += 1
        for p in self.folder.glob("*.md"):
            if p.name not in keep:
                try:
                    p.unlink()
                except OSError:
                    pass
        self.written = self.orch.clock() if now is None else now
        return n

    def start(self, every_s=10.0):
        def loop():
            while not self._stop.wait(every_s):
                try:
                    self.write()
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=loop, daemon=True).start()
        return self

    def close(self):
        self._stop.set()
