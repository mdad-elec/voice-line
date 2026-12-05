"""A stand-in for an OpenCode TUI's local server in tests: `fake_ocserver.py <log> <session id> [locked] opencode -s <session id>`.
Its command line names opencode and the session (as a TUI started with -s does). GET /session/<id> answers the session;
POST /session/<id>/prompt_async and /abort are logged to <log> (one JSON line each). "locked": it answers 401 (a server with a password)."""
import http.server
import json
import sys

LOG, SID = sys.argv[1], sys.argv[2]
LOCKED = "locked" in sys.argv[3:]


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=None):
        raw = b"" if body is None else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if LOCKED:
            return self._send(401)
        if self.path == f"/session/{SID}":
            return self._send(200, {"id": SID, "title": "t"})
        self._send(404)

    def do_POST(self):
        if LOCKED:
            return self._send(401)
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"null")
        with open(LOG, "a") as f:
            f.write(json.dumps({"path": self.path, "body": body}) + "\n")
        self._send(204 if self.path.endswith("prompt_async") else 200)


srv = http.server.HTTPServer(("127.0.0.1", 0), H)
print(srv.server_address[1], flush=True)
srv.serve_forever()
