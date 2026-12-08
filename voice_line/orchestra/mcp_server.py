"""The talker's tools as an MCP server (stdio, JSON-RPC 2.0, one message per line). Started by the talker's CLI for each
call (Claude Code's --mcp-config, Codex's mcp_servers config); every tool call is forwarded to the orchestrator in the
line's process over the bridge socket (bridge.ask).

    python3 -m voice_line.orchestra.mcp_server --socket <path>

It imports only the tool list (orchestrator.TOOLS) and the bridge client: no store is read here."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import threading

from . import bridge
from .tools_schema import TOOLS

NAME = "sessions"
PROTOCOL = "2025-06-18"


def tool_list():
    out = []
    for name, t in TOOLS.items():
        schema = {"type": "object", "properties": t["properties"]}
        if t.get("required"):
            schema["required"] = t["required"]
        out.append({"name": name, "description": t["description"], "inputSchema": schema})
    return out


def answer(msg, ask):
    """One JSON-RPC message -> its response (None for a notification)."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": NAME, "version": "1"}}
    elif method == "tools/list":
        result = {"tools": tool_list()}
    elif method == "tools/call":
        p = msg.get("params") or {}
        if p.get("name") not in TOOLS:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"no tool {p.get('name')}"}}
        text = ask(p["name"], p.get("arguments") or {})
        result = {"content": [{"type": "text", "text": text}], "isError": False}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(inp, out, ask):
    write_lock = threading.Lock()

    def emit(obj):
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with write_lock:
            out.write(line)
            out.flush()

    def handle_call(msg):
        try:
            resp = answer(msg, ask)
        except Exception as x:  # noqa: BLE001
            resp = {"jsonrpc": "2.0", "id": msg.get("id"),
                    "error": {"code": -32603, "message": f"{type(x).__name__}: {x}"}}
        if resp is not None:
            emit(resp)

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-call") as pool:
        futs = []
        for raw in inp:
            if not raw.strip():
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("method") == "tools/call" and msg.get("id") is not None:
                futs.append(pool.submit(handle_call, msg))
            else:
                resp = answer(msg, ask)
                if resp is not None:
                    emit(resp)
        for fut in futs:
            fut.result()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--socket", required=True)
    a = ap.parse_args(argv)
    serve(sys.stdin, sys.stdout, lambda tool, args: bridge.ask(a.socket, tool, args))


if __name__ == "__main__":
    main()
