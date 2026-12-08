"""OpenCode's own local server: the live way into a session an OpenCode TUI already runs (docs/orchestrator.md, "Passing
the caller's words into a session the caller already runs"). The TUI is a client of an OpenCode server (its own, on a port of its choosing,
or a shared one); a prompt posted to that server for the session runs a turn there and the TUI shows it as it happens.

    find(pid, sid)           -> a Server that holds session `sid`, looked for among the local listening ports of process
                                `pid` (the TUI) and its children, then of every other opencode process; or None
    Server.prompt(sid, text) POST /session/<id>/prompt_async   (204: taken; the turn runs on the server)
    Server.abort(sid)        POST /session/<id>/abort
    Server.command(sid, name, args)   POST /session/<id>/command {command, arguments}: one of its server-side commands

Read only until a prompt is posted: the port is found through the platform layer (system.py: /proc on Linux, lsof on
macOS, Get-NetTCPConnection on Windows; nothing where it cannot be told, and then this way is not used), and confirmed
by GET /session/<id> on loopback. A server that asks for a password answers 401: then this way is
not used (the line never reads another process's environment or secrets)."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from .. import system

TIMEOUT_S = 3.0


def _plat():
    return system.HERE


def ports(pid, include_children=True):
    """The loopback ports process `pid` (and its children) listen on, through the platform layer (system.py)."""
    plat = _plat()
    pids = [pid]
    if include_children:
        pids += [c for c, parent in plat.parents().items() if parent == pid]
    out = set()
    for p in pids:
        try:
            out.update(plat.listening_ports(p))
        except Exception:  # noqa: BLE001
            continue
    return sorted(out)


def _opencode_pids():
    try:
        return [pid for pid, cmd in _plat().processes() if "opencode" in cmd]
    except Exception:  # noqa: BLE001
        return []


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

    def command(self, sid, name, args=""):
        status, _ = self._call("POST", f"/session/{sid}/command", {"command": name, "arguments": args or ""})
        if status in (200, 202, 204):
            return True, ""
        return False, f"the OpenCode server answered {status or 'nothing'}"

    def abort(self, sid):
        status, _ = self._call("POST", f"/session/{sid}/abort")
        return (True, "") if status in (200, 204) else (False, f"the OpenCode server answered {status or 'nothing'}")


def find(pid, sid):
    """-> Server | None: the server among the TUI's own ports, then every opencode process's, that holds `sid`."""
    seen = set()

    def scan(port_list):
        for port in port_list:
            if port in seen:
                continue
            seen.add(port)
            s = Server(port)
            if s.holds(sid):
                return s
        return None

    if pid:
        hit = scan(ports(pid))
        if hit is not None:
            return hit
    return scan([p for op in _opencode_pids() if op != pid for p in ports(op, include_children=False)])
