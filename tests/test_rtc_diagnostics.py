"""Call-path diagnostics (11-29: five iPhone offers carried no ICE candidate at all). Log only, never drawn; no address logged whole.
  1 the leg counts an offer's candidates by type/protocol/family and never logs an address
  2 the leg logs the family of the request's address (the funnel's X-Forwarded-For, else the socket's), never the address
  3 the page's diag text from the offer is logged printable and bounded
  4 the page's pure helpers (run in node) classify candidates, SDP and relay URLs without addresses or credentials
  5 the page draws nothing for them: every rtcdiag fact goes through life()
Run: python -m unittest discover -s tests -p 'test_rtc_diagnostics.py'"""
import json
import pathlib
import re
import shutil
import subprocess
import sys
import unittest
from types import SimpleNamespace

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
PAGE = HERE.parent / "voice_line" / "web" / "page.html"

try:
    from voice_line import rtc
except ImportError:                                 # (the leg's packages: run with the lab's venv python)
    rtc = None

OFFER = "\r\n".join([
    "v=0", "o=- 1 2 IN IP4 127.0.0.1", "s=-", "t=0 0",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111",
    "a=candidate:1 1 udp 2122260223 192.168.1.44 54321 typ host generation 0",
    "a=candidate:2 1 udp 2122262783 2001:db8::5 54322 typ host generation 0",
    "a=candidate:3 1 udp 2122260223 0a1b2c3d-0000-4000-8000-000000000000.local 54323 typ host",
    "a=candidate:4 1 udp 1686052607 198.51.100.7 61000 typ srflx raddr 0.0.0.0 rport 0",
    "a=candidate:5 1 tcp 41885439 203.0.113.9 50000 typ relay raddr 198.51.100.7 rport 61000 tcptype passive",
    "a=end-of-candidates",
    "m=application 9 UDP/DTLS/SCTP webrtc-datachannel", ""])
ADDRESSES = ["192.168.1.44", "2001:db8::5", "0a1b2c3d", "198.51.100.7", "203.0.113.9"]


@unittest.skipIf(rtc is None, "the leg's packages")
class Leg(unittest.TestCase):
    def test_an_offer_is_counted_by_kind_with_no_address(self):
        d = rtc.offer_diag(OFFER)
        self.assertEqual(d, "candidates 5 [host/udp/mdnsx1,host/udp/v4x1,host/udp/v6x1,relay/tcp/v4x1,srflx/udp/v4x1] "
                            "m-lines 2 end-of-candidates 1")
        for a in ADDRESSES:
            self.assertNotIn(a, d)

    def test_the_failing_offer_says_none(self):
        bare = "\r\n".join(l for l in OFFER.split("\r\n") if not l.startswith("a=candidate") and not l.startswith("a=end"))
        self.assertEqual(rtc.offer_diag(bare), "candidates 0 [none] m-lines 2 end-of-candidates 0")
        self.assertEqual(rtc.offer_diag(None), "candidates 0 [none] m-lines 0 end-of-candidates 0")

    def test_the_request_family_never_logs_the_address(self):
        fam = lambda h, remote=None: rtc.request_family(SimpleNamespace(headers=h, remote=remote))  # noqa: E731
        self.assertEqual(fam({"X-Forwarded-For": "2001:db8::5"}), "forwarded v6")
        self.assertEqual(fam({"X-Forwarded-For": "198.51.100.7, 10.0.0.1"}), "forwarded v4")
        self.assertEqual(fam({}, "127.0.0.1"), "socket v4 (no forwarded header)")
        self.assertEqual(fam({}, None), "socket none (no forwarded header)")

    def test_the_page_diag_is_printable_and_bounded(self):
        self.assertEqual(rtc.page_diag("a\nb\x00c"), "a?b?c")
        self.assertEqual(len(rtc.page_diag("x" * 5000)), 900)
        self.assertEqual(rtc.page_diag(None), "none")


def page_helpers():
    m = re.search(r"/\*rtcdiag:begin\*/(.*?)/\*rtcdiag:end\*/", PAGE.read_text(encoding="utf-8"), re.S)
    return m.group(1)


@unittest.skipIf(shutil.which("node") is None, "node")
class PageHelpers(unittest.TestCase):
    def run_js(self, expr):
        src = page_helpers() + "\nprocess.stdout.write(JSON.stringify(" + expr + "));"
        out = subprocess.run(["node", "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_a_candidate_keeps_type_protocol_family_and_two_octets_at_most(self):
        got = self.run_js("[" + ",".join("rtcDiagCand(%s)" % json.dumps(l[2:]) for l in OFFER.split("\r\n") if l.startswith("a=candidate")) + "]")
        self.assertEqual(got, ["host/udp/v4 192.168.x.x", "host/udp/v6", "host/udp/mdns", "srflx/udp/v4 198.51.x.x", "relay/tcp/v4 203.0.x.x"])

    def test_the_offer_summary_matches_the_legs(self):
        self.assertEqual(self.run_js("rtcDiagOffer(%s)" % json.dumps(OFFER)),
                         "cands host/udp/mdnsx1,host/udp/v4x1,host/udp/v6x1,relay/tcp/v4x1,srflx/udp/v4x1 m-lines 2 end-of-candidates 1")
        self.assertEqual(self.run_js("rtcDiagOffer('v=0\\r\\nm=audio 9 x\\r\\n')"), "cands none m-lines 1 end-of-candidates 0")

    def test_relay_urls_lose_addresses_and_credentials(self):
        ice = [{"urls": ["turn:198.51.100.7:3478?transport=udp", "turn:198.51.100.7:3478?transport=tcp"], "username": "u", "credential": "SECRET"},
               {"urls": "stun:stun.example.org:19302"}, {"urls": "turns:u:p@[2001:db8::1]:443?transport=tcp"}]
        got = self.run_js("rtcDiagUrls(%s)" % json.dumps(ice))
        self.assertEqual(got, "turn:v4-literal:3478/udp+cred,turn:v4-literal:3478/tcp+cred,stun:name:19302/default,turns:v6-literal:443/tcp")
        for secret in ("198.51", "SECRET", "2001", "u:p"):
            self.assertNotIn(secret, got)
        self.assertEqual(self.run_js("rtcDiagUrls(null)"), "none")
        self.assertEqual(self.run_js("[rtcDiagFamily(''), rtcDiagFamily('10.1.2.3'), rtcDiagFamily('fe80::1'), rtcDiagFamily('x.local')]"),
                         ["none", "v4", "v6", "mdns"])


class PageDrawsNothing(unittest.TestCase):
    def test_every_rtcdiag_fact_goes_through_life_only(self):
        text = PAGE.read_text(encoding="utf-8")
        self.assertIn("function dg(k, v) { life('rtcdiag '", text)
        for line in text.splitlines():
            if "dg(" in line or "rtcDiag" in line:
                self.assertNotIn("localNote", line.split("life('no relay list")[0], line)
        self.assertNotIn("localNote", page_helpers())


if __name__ == "__main__":
    unittest.main()
