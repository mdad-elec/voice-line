"""voice-line doctor: what is wrong with this line, one line per check, and what to do about it.

    voice-line [--config PATH] doctor [--fix]

Checks: the configuration file (unknown settings; settings that decide how the line works but are not in the file, such as
orchestra.on), orchestra mode, the working / hand-off session (session.id or session.pick: found, its record there, a
fixed id gone stale), messages a Claude Code session is holding for approval, the CLIs, the talker, the services and the
page, the speech models, the page key. --fix adds the missing settings with their defaults, after a backup of the file.
Read only otherwise. Exit status 1 when a check failed, else 0. Secrets are never printed."""
from __future__ import annotations

import calendar
import dataclasses as dc
import json
import os
import pathlib
import time
import tomllib
from urllib.parse import quote

from . import config
from . import door as doors
from . import pick
from . import settings_file as F
from .machine import LABELS, Machine

HELD_HOURS = 24.0           # held notices this recent in the session's record are told
STALE_S = 86400.0           # a fixed session.id whose record is this much older than a newer one in its folder is stale
MEANING = {("orchestra", "on"): "orchestra mode is off (the default): calls talk to one session",
           ("line", "caller_name"): "the talker says \"the caller\" and uses no name",
           ("handoff", "attest"): "the line attests its permission mode to Claude Code sessions (the default)",
           ("session", "provider"): "the line has no talker and will not start",
           ("copy", "model"): "the line has no talker model and will not start"}


@dc.dataclass
class Check:
    status: str             # ok | warn | fail
    text: str


def _session_record(home, sid):
    hits = sorted((home / ".claude/projects").glob(f"*/{sid}.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return hits[0] if hits else None


def _held(record, now, hours=HELD_HOURS, tail=1 << 20):
    """-> [(when, preview)] of the session's held notices in the last `hours`, from the end of its record."""
    try:
        with record.open("rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - tail))
            lines = f.read().split(b"\n")
    except OSError:
        return []
    out = []
    for raw in lines:
        if doors.HELD_MARK.encode() not in raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        n = doors.held_notice(row)
        if not n:
            continue
        at = row.get("timestamp") or ""
        try:
            t = calendar.timegm(time.strptime(at[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            t = now
        if now - t <= hours * 3600:
            out.append((at[:19], n[0]))
    return out


def checks(path, machine=None, env=None, *, prompt_permissions=False):
    machine = machine or Machine()          # (env None: config reads the process's own, as every command does)
    out = []
    add = lambda status, text: out.append(Check(status, text))      # noqa: E731
    f = config.find(path, env)
    if f is None or not pathlib.Path(f).exists():
        add("fail", "no configuration file: `voice-line setup` writes one (or `voice-line init-config`)")
        return out, None
    try:
        values = tomllib.loads(pathlib.Path(f).read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        add("fail", f"{f}: cannot be read: {e}")
        return out, None
    add("ok", f"configuration file {f}")
    for name in F.unknown(values):
        add("fail", f"{name} is not a setting the line knows: remove it or rename it (voice-line.example.toml lists them)")
    for s, k in F.missing(values):
        add("warn", f"{s}.{k} is not in your file, so {MEANING.get((s, k), 'its default is used')}; "
                    "`voice-line doctor --fix` or `voice-line setup` adds it")
    try:
        cfg = config.build({s: v for s, v in values.items() if s in config.SECTIONS and isinstance(v, dict)
                            and all(k in config.SECTIONS[s] or (s, k) in config.ALIASES for k in v)},
                           env=env, source=f)
    except config.ConfigError as e:
        add("fail", str(e))
        return out, None
    orch = cfg.orchestra.on
    add("ok", "orchestra mode is on: one voice for all your sessions" if orch else
        "orchestra mode is off: calls talk to one session (orchestra.on = true for all of them)")
    _session(cfg, machine, add, orch)
    _clis(cfg, machine, add, orch)
    _services(cfg, machine, add)
    _models(cfg, add)
    _vocab(cfg, add)
    _permissions(cfg, machine, add, prompt=prompt_permissions)
    return out, cfg


def _session(cfg, machine, add, orch):
    home = machine.home
    sid, why = pick.resolve(cfg.session, projects=home / ".claude/projects")
    if not sid:
        if orch and not cfg.session.pick:
            add("ok", "no hand-off session is named: the talker's messages go to each session the way its CLI takes them")
        else:
            add("fail" if not orch else "warn", f"{why}: set session.id, or session.pick to find it")
        return
    how = "session.id" if cfg.session.id.strip() else "session.pick"
    rec = _session_record(home, sid) if cfg.session.provider == "claude" else None
    if cfg.session.provider == "claude" and rec is None:
        add("warn", f"{how} names {sid}, but no Claude Code record of it is on this machine")
        return
    add("ok", f"{'hand-off' if orch else 'working'} session {sid} ({how})")
    if rec is not None and how == "session.id":
        live = machine.live_sessions()
        others = [p for p in rec.parent.glob("*.jsonl") if p.stem != sid and pick._UUID.match(p.stem)
                  and p.stat().st_mtime > rec.stat().st_mtime]
        newer = [p for p in others if p.stat().st_mtime - rec.stat().st_mtime > STALE_S or
                 (sid not in live and p.stem in live)]
        if newer:
            add("warn", f"session.id may be stale: a newer session ({max(newer, key=lambda p: p.stat().st_mtime).stem}) "
                        "works in the same folder. A program that restarts its session gives it a new id; session.pick "
                        "follows it (docs/handoff.md)")
    if rec is not None:
        held = _held(rec, time.time())
        if held:
            add("warn", f"that session held {len(held)} message{'s' if len(held) != 1 else ''} for approval in its terminal in "
                        f"the last {HELD_HOURS:g} h (latest {held[-1][0]}Z: «{held[-1][1][:60]}»): approve them there, "
                        "or see docs/cli-commands.md (held messages)")


def _clis(cfg, machine, add, orch):
    names = [c for c in cfg.orchestra.clis] if orch else [cfg.session.provider]
    talker = cfg.session.provider
    for cli in dict.fromkeys(names + [talker]):
        if not cli:
            continue
        v = machine.version(cli)
        if v:
            add("ok", f"{LABELS.get(cli, cli)} {v}")
        else:
            add("fail" if cli == talker else "warn",
                f"{cli} is not installed" + (" and the talker runs on it" if cli == talker else "") +
                ": `voice-line setup` shows how to install it")
    if not cfg.copy.model.strip():
        add("fail", "copy.model is empty: the talker has no model")


def _services(cfg, machine, add):
    state = machine.service_state()
    if state is None:
        add("ok", "no service check on this system")
    else:
        for name, up in state.items():
            add("ok" if up else "warn", f"service {name} is " + ("loaded" if up else "not running: `voice-line setup` "
                                                                              "installs and starts it"))
    key = None
    try:
        key = config.secret("", cfg.line.key_command) if cfg.line.key_command else \
            pathlib.Path(cfg.line.key_file).read_text().strip()
    except Exception:  # noqa: BLE001
        key = None
    if cfg.line.key_command:
        add("ok" if key else "fail", "page key from line.key_command" if key else
            "line.key_command printed no key")
    elif key:
        mode = pathlib.Path(cfg.line.key_file).stat().st_mode & 0o077
        add("warn" if mode else "ok", f"page key in {cfg.line.key_file}" +
            (" is readable by others: chmod 600 it" if mode else ""))
    else:
        add("fail", f"no page key in {cfg.line.key_file}: `voice-line make-key`")
    if key and state and any(state.values()):
        url = f"http://127.0.0.1:{cfg.line.port}/api/state?k={quote(key)}"
        up = machine.http_ok(url)
        add("ok" if up else "warn", f"the page answers on port {cfg.line.port}"
            if up else f"the line does not answer on port {cfg.line.port} (starting, or see its log)")


def _models(cfg, add):
    from . import fetch_models as M
    hub = pathlib.Path(cfg.models.hf_home) / "hub"
    need_hf = [M.POCKET] + ([M.MOONSHINE] if cfg.hearing.engine == "moonshine" else [])
    gone = [repo for repo, _, _ in need_hf if not (hub / f"models--{repo.replace('/', '--')}").is_dir()]
    if gone:
        add("fail", f"speech models missing in {hub} ({', '.join(gone)}): `voice-line fetch-models`")
    else:
        add("ok", f"speech models in {hub}")
    if cfg.models.parakeet_dir:
        p = pathlib.Path(cfg.models.parakeet_dir)
        if not all((p / n).exists() for n in M.PARAKEET[2]):
            status = "fail" if cfg.hearing.engine == "parakeet" else "warn"
            add(status, f"Parakeet recogniser is not in {p}: `voice-line fetch-models` fetches it")


def _vocab(cfg, add):
    from . import vocab as V
    p = V.default_path(cfg)
    v = V.load(p)
    if p.exists():
        add("ok", f"vocabulary hints in {p} ({len(v.terms)} term{'s' if len(v.terms) != 1 else ''})")
    else:
        add("ok", f"vocabulary hints: {p} (not created yet; `voice-line vocab add \"Term\"` creates it)")


def _permissions(cfg, machine, add, *, prompt=False):
    from . import permissions as P
    for chk in P.check_macos(cfg, machine=machine, prompt=prompt):
        add(chk.status, chk.text)


def run(path=None, machine=None, env=None, fix=False, out=print):
    found, cfg = checks(path, machine, env, prompt_permissions=fix)
    if fix:
        f = config.find(path, env)
        if f is not None and pathlib.Path(f).exists():
            try:
                added = F.add_missing(f)
            except Exception as e:  # noqa: BLE001
                out(f"FAIL --fix could not change {f}: {e}")
                added = []
            if added:
                out(f"added to {f} with their defaults (a backup is beside it): " +
                    ", ".join(f"{s}.{k}" for s, k in added))
                found, cfg = checks(path, machine, env, prompt_permissions=False)
    for c in found:
        out(f"{ {'ok': 'ok  ', 'warn': 'warn', 'fail': 'FAIL'}[c.status]} {c.text}")
    return 1 if any(c.status == "fail" for c in found) else 0
