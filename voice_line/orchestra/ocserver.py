"""OpenCode's own local server: the live way into a session an OpenCode TUI already runs (docs/orchestrator.md, "Passing
the caller's words into a session the caller already runs"). The TUI is a client of an OpenCode server (its own, on a port of its choosing,
or a shared one); a prompt posted to that server for the session runs a turn there and the TUI shows it as it happens.

    find(pid, sid)           -> a Server that holds session `sid`, looked for among the local listening ports of process
                                `pid` (the TUI) and its children, then of every other opencode process; or None
    Server.prompt(sid, text) POST /session/<id>/prompt_async   (204: taken; the turn runs on the server)
    Server.abort(sid)        POST /session/<id>/abort

Read only until a prompt is posted: the port is found from /proc (the process's sockets and the kernel's listening
table), and confirmed by GET /session/<id> on loopback. A server that asks for a password answers 401: then this way is
not used (the line never reads another process's environment or secrets)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

TIMEOUT_S = 3.0
LOOPBACK = {"0100007F", "00000000", "00000000000000000000000001000000", "00000000000000000000000000000000"}


def _children(pid):
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            raw = open(f"/proc/{d}/stat").read()
            if int(raw[raw.rfind(")") + 2:].split()[1]) == pid:
                out.append(int(d))
        except (OSError, ValueError, IndexError):
            continue
    return out


def _socket_inodes(pid):
    out = set()
    try:
        fds = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return out
    for fd in fds:
        try:
            target = os.readlink(f"/proc/{pid}/fd/{fd}")
        except OSError:
            continue
        if target.startswith("socket:["):
            out.add(target[8:-1])
    return out


def _listening(table="/proc/net/tcp", table6="/proc/net/tcp6"):
    """inode -> port of every listening TCP socket on loopback or all addresses."""
    out = {}
    for path in (table, table6):
        try:
            rows = open(path).read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            f = row.split()
            if len(f) < 10 or f[3] != "0A":             # (0A: LISTEN)
                continue
            addr, _, port = f[1].partition(":")
            if addr in LOOPBACK:
                out[f[9]] = int(port, 16)
    return out


def ports(pid, include_children=True):
    pids = [pid] + (_children(pid) if include_children else [])
    inodes = set().union(*(_socket_inodes(p) for p in pids))
    table = _listening()
    return sorted({table[i] for i in inodes if i in table})


def _opencode_pids():
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if b"opencode" in open(f"/proc/{d}/cmdline", "rb").read():
                    out.append(int(d))
            except OSError:
                continue
    return out


class Server:
    how = "opencode server"

    def __init__(self, port, host="127.0.0.1"):
        self.base = f"http://{host}:{port}"

    def _call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw.strip() else None)
        except urllib.error.HTTPError as x:
            return x.code, None
        except (OSError, ValueError):
            return None, None

    def holds(self, sid):
        status, body = self._call("GET", f"/session/{sid}")
        return status == 200 and isinstance(body, dict) and body.get("id") == sid

    def prompt(self, sid, text):
        status, _ = self._call("POST", f"/session/{sid}/prompt_async", {"parts": [{"type": "text", "text": text}]})
        if status in (200, 202, 204):
            return True, ""
        return False, f"the OpenCode server answered {status or 'nothing'}"

    def abort(self, sid):
        status, _ = self._call("POST", f"/session/{sid}/abort")
        return (True, "") if status in (200, 204) else (False, f"the OpenCode server answered {status or 'nothing'}")


def find(pid, sid):
    """-> Server | None: the server among the TUI's own ports, then every opencode process's, that holds `sid`."""
    seen = set()
    groups = [ports(pid)] if pid else []
    groups.append([p for op in _opencode_pids() if op != pid for p in ports(op, include_children=False)])
    for group in groups:
        for port in group:
            if port in seen:
                continue
            seen.add(port)
            s = Server(port)
            if s.holds(sid):
                return s
    return None
