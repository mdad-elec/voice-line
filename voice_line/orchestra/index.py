"""The index of sessions the talker is seeded with: compact, newest first, within a token budget (docs/orchestrator.md §5).

    c3 claude 12m running-terminal ~/work/app "Fix the login redirect" opus
"""
from __future__ import annotations

import concurrent.futures
import pathlib

NAME_CUT = 60
CHARS_PER_TOKEN = 4         # the budget's count: characters / 4 (a plain, model-free estimate)
READ_LIMIT = 400            # per CLI, the newest sessions whose files are read for the index


def age(seconds):
    s = max(0, int(seconds))
    if s < 3600:
        return f"{max(1, s // 60)}m"
    if s < 86400:
        return f"{s // 3600}h"
    if s < 86400 * 60:
        return f"{s // 86400}d"
    return f"{s // (86400 * 30)}mo"


def _short(path):
    home = str(pathlib.Path.home())
    p = str(path or "")
    if p == home or p.startswith(home + "/"):
        return "~" + p[len(home):]
    return p or "?"


def _model(m):
    m = (m or "").split("/")[-1]
    return m.replace("claude-", "")


def rows(orch, limit_read=READ_LIMIT):
    """Every session of every CLI as a row (cli, id, name, folder, last, state, model, effort), newest first. Sessions with
    neither a title nor a first prompt (empty) are left out."""
    clis = [c for c in orch.clis if c in orch.stores]

    def _one(cli):
        store = orch.stores[cli]
        try:
            if not store.available():
                return cli, [], {}
            listed = store.list(limit_read)
        except Exception:  # noqa: BLE001
            return cli, [], {}
        return cli, listed, orch._writers(cli)

    if len(clis) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(clis))) as ex:
            fetched = list(ex.map(_one, clis))
    else:
        fetched = [_one(c) for c in clis]
    out = []
    for cli, listed, writers in fetched:
        for s in listed:
            if not (s.title or s.first) and (cli, s.id) not in orch.keys:
                continue
            state, w = orch.state_of(cli, s.id, writers, meta=s)
            out.append({"cli": cli, "id": s.id, "name": " ".join(s.name().split()),
                        "first": " ".join((s.first or "").split()), "folder": s.folder, "last": s.last,
                        "state": state, "model": _model(s.model), "effort": s.effort, "_writer": w})
    return sorted(out, key=lambda r: (r["state"] == "idle", -r["last"]))


def line(orch, r):
    h = orch.handle(r["cli"], r["id"])
    name = r["name"] if len(r["name"]) <= NAME_CUT else r["name"][:NAME_CUT - 1] + "…"
    extra = " ".join(x for x in (r["model"], r["effort"]) if x)
    if r["state"] != "idle" and hasattr(orch, "waits_of"):
        waits = (orch.waits_of(r["cli"], r["id"], writer=r["_writer"])
                 if "_writer" in r else orch.waits_of(r["cli"], r["id"]))
    else:
        waits = []
    flag = f" WAITING ON YOU: {waits[0].kind}" + (f" +{len(waits) - 1}" if len(waits) > 1 else "") if waits else ""
    return f'{h} {r["cli"]} {age(orch.clock() - r["last"])} {r["state"]}{flag} {_short(r["folder"])} "{name}"' + \
        (f" {extra}" if extra else "")


RECENT_SHARE = 0.7          # of the budget, at most this much for the recent days; the rest for older sessions


def _collapse(rows):
    """Sessions of one CLI with the same name (a repeated throwaway or scripted prompt): the newest stands for all, with
    how many more there are."""
    seen, out = {}, []
    for r in rows:
        key = (r["cli"], r["name"])
        if key in seen and r["state"] == "idle":
            seen[key]["alike"] += 1
            continue
        r = dict(r, alike=0)
        seen.setdefault(key, r)
        out.append(r)
    return out


def build(orch, budget_tokens=None):
    """The index text: running sessions first, then the last `recent_days` days (up to RECENT_SHARE of the budget), then
    older ones, newest first, while the budget lasts."""
    budget = (budget_tokens or orch.index_tokens) * CHARS_PER_TOKEN
    all_rows = _collapse(rows(orch))
    horizon = orch.clock() - orch.recent_days * 86400
    recent = [r for r in all_rows if r["last"] >= horizon or r["state"] != "idle"]
    older = [r for r in all_rows if not (r["last"] >= horizon or r["state"] != "idle")]
    head = (f"Sessions on this machine ({', '.join(orch.adapters[c].label for c in orch.clis)}), running first, then newest "
            "first. Columns: handle, CLI, last activity, state, folder, title or first prompt, model and effort when "
            "known; \"+N alike\": N more of that CLI with the same name.")
    missing = [orch.adapters[c].label for c in orch.clis if c in orch.stores and not orch.stores[c].available()]
    lines = [head] + ([f"Not installed here: {', '.join(missing)}."] if missing else [])
    used = sum(len(x) + 1 for x in lines)
    shown = 0

    def take(group, limit):
        nonlocal used, shown
        for r in group:
            ln = line(orch, r) + (f" +{r['alike']} alike" if r["alike"] else "")
            if used + len(ln) + 1 > limit:
                return
            lines.append(ln)
            used += len(ln) + 1
            shown += 1 + r["alike"]
    take(recent, max(used, int(budget * RECENT_SHARE)))
    if older:
        lines.append(f"Older than {orch.recent_days:g} days:")
        used += len(lines[-1]) + 1
        take(older, budget - 80)
    rest = sum(1 + r["alike"] for r in all_rows) - shown
    if rest > 0:
        lines.append(f"{rest} more not shown (list_sessions with a query, or older=true).")
    return "\n".join(lines)


def tokens(text):
    return len(text) // CHARS_PER_TOKEN
