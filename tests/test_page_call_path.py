"""One link for the call, and the call over WebRTC from it. iOS keeps a WebRTC call's microphone and voice going with the
page behind another app, and suspends a socket call's audio context there (the voice stops, the microphone gives no frames
until the page is shown again). So: a page request under line.path is redirected to the leg's page under rtc.path (with
its query); the line's API and socket stay under line.path (the page under rtc.path talks to the line there); and the page
on either public route calls over WebRTC whatever the query says. Only the line's own port (under /: local runs and tests)
calls on the socket, and there ?rtc=1 or ?rtc=0 decides."""
import json
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAGE = (ROOT / "voice_line" / "web" / "page.html").read_text()


def leg_for(pathname, search=""):
    """The page's leg base for a page opened at pathname?search (None: the socket), from the page's first script."""
    head = PAGE.split("<script>/* line.path", 1)[1].split("</script>", 1)[0]
    code = head.split("*/", 1)[1].replace("__LINE_PATH__", "/some/line/").replace("__RTC_PATH__", "/call/")
    body = PAGE.split("var RTC_LEG = ", 1)[1].split(";", 1)[0]              # (the main script's own choice, as written)
    src = ("var base={href:'/'};var document={querySelector:function(){return base}};"
           f"var location={{pathname:{json.dumps(pathname)},search:{json.dumps(search)}}};" + code +
           ";var RTC_LEG=" + body + ";console.log(JSON.stringify(RTC_LEG))")
    try:
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        raise unittest.SkipTest("node")
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout.strip())


class CallPath(unittest.TestCase):
    def test_the_line_route_calls_over_webrtc_to_the_leg(self):
        """The regression: a call from the page opened under line.path went on the socket and stopped behind another app."""
        self.assertEqual(leg_for("/some/line/"), "/call")
        self.assertEqual(leg_for("/some/line"), "/call")

    def test_the_rtc_route_calls_over_webrtc(self):
        self.assertEqual(leg_for("/call/"), "/call")

    def test_the_lines_own_port_calls_on_the_socket(self):
        self.assertIsNone(leg_for("/"))
        self.assertIsNone(leg_for("/elsewhere/"))

    def test_the_public_routes_never_call_on_the_socket(self):
        for path in ("/call/", "/some/line/"):
            for q in ("?rtc=0", "?rtc=1", "?rtc=x"):
                self.assertEqual(leg_for(path, q), "/call", (path, q))

    def test_the_query_decides_on_the_lines_own_port(self):
        self.assertIsNone(leg_for("/", "?rtc=0"))
        self.assertEqual(leg_for("/", "?rtc=1"), "")

    def test_every_leg_request_goes_to_the_leg(self):
        for what in ("/ice'", "/offer'", "/hangup?"):
            self.assertIn("fetch(RTC_LEG + '" + what, PAGE)

    def test_a_socket_call_still_stops_on_hide_and_a_webrtc_call_does_not(self):
        hidden = PAGE.split("function pageHidden()", 1)[1].split("}", 1)[0]
        self.assertIn("if (!call.on || call.rtc) return;", hidden)


class OneLink(unittest.TestCase):
    """The line's own routes, in process (a stand-in for the line's state: no call machinery runs)."""

    def setUp(self):
        try:
            from starlette.testclient import TestClient
        except ImportError:
            self.skipTest("starlette")
        from voice_line import server
        self.server = server
        patches = [mock.patch.object(server, "page_key", lambda: "tok"), mock.patch.object(server, "Server", lambda: object())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.line = server.CFG.line.path.rstrip("/")
        self.rtc = server.CFG.rtc.path.rstrip("/")
        self.assertTrue(self.line and self.rtc and self.line != self.rtc)
        self.app = server.make_app()
        self.c = TestClient(self.app)

    def test_a_page_request_under_line_path_goes_to_the_rtc_page_with_its_query(self):
        for path in (self.line + "/", self.line):
            r = self.c.get(path + "?k=tok&mode=x", follow_redirects=False)
            self.assertEqual(r.status_code, 307, path)
            self.assertEqual(r.headers["location"], self.rtc + "/?k=tok&mode=x")
        self.assertEqual(self.c.get(self.line + "/?k=wrong", follow_redirects=False).status_code, 403)

    def test_the_lines_api_and_socket_stay_under_line_path(self):
        routes = {getattr(r, "path", None): getattr(r, "endpoint", None) for r in self.app.routes}
        for tail in ("/api/state", "/ws", "/capture.js"):
            self.assertIn(self.line + tail, routes)
            self.assertIs(routes[self.line + tail], routes[tail], tail)       # (the same handler as on the line's port)
        self.assertEqual(self.c.get(self.line + "/capture.js").status_code, 200)
        self.assertEqual(self.c.get(self.line + "/api/state?k=wrong").status_code, 403)    # (the API, not a redirect)

    def test_the_lines_own_port_still_serves_the_page(self):
        r = self.c.get("/?k=tok", follow_redirects=False)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.text, self.server.page_html())


class TheRtcPageIsUnchanged(unittest.IsolatedAsyncioTestCase):
    async def test_the_leg_serves_the_page_under_rtc_path(self):
        from aiohttp.test_utils import TestClient, TestServer
        from voice_line import rtc, server
        app = rtc.make_app((lambda: True, pathlib.Path("unused"), 18798, 18790))
        with mock.patch.object(rtc, "read_token", return_value="tok"):
            async with TestClient(TestServer(app)) as c:
                r = await c.get(server.CFG.rtc.path + "?k=tok", allow_redirects=False)
                self.assertEqual(r.status, 200)
                self.assertEqual(await r.text(), server.page_html())


if __name__ == "__main__":
    unittest.main()
