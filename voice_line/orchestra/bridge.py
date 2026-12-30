"""The bridge between the talker's tools and the orchestrator: a unix socket in the line's state folder (mode 0600 in a
0700 folder), one JSON line per request and per answer.

    request  {"tool": name, "args": {...}}
    answer   {"text": "..."}             always words for the talker (a tool that fails says why)
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import socketserver
import threading

MAX_LINE = 1 << 20


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            raw = self.rfile.readline(MAX_LINE)
        except OSError:
            return
        if not raw:
            return
        try:
            req = json.loads(raw)
            text = self.server.orch.call(str(req.get("tool")), req.get("args") or {})
        except (ValueError, AttributeError) as x:
            text = f"bad request: {type(x).__name__}"
        try:
            self.wfile.write((json.dumps({"text": text}, ensure_ascii=False) + "\n").encode())
        except OSError:
            pass


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class Bridge:
    def __init__(self, orch, path):
        self.orch, self.path = orch, pathlib.Path(path)
        self.server = None

    def start(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        old = os.umask(0o177)
        try:
            self.server = _Server(str(self.path), _Handler)
        finally:
            os.umask(old)
        self.server.orch = self.orch
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass


def ask(path, tool, args, timeout=120.0):
    """One tool call over the socket -> the answer's text (or why it could not be asked)."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(path))
        s.sendall((json.dumps({"tool": tool, "args": args}, ensure_ascii=False) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf)["text"]
    except (OSError, ValueError, KeyError) as x:
        return f"the sessions cannot be reached from the call: {type(x).__name__}"
    finally:
        s.close()
