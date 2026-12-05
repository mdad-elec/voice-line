"""The page takes the microphone again whenever its audio context runs again after being down (an iPhone interruption) or
the page is shown again, whatever the old track's state says: a "live" track that gives silence is never kept. The caller's Mute
stays as the caller set it. Log lines only (through life()), nothing drawn or said. The page's functions run in node with fakes."""
import json
import pathlib
import re
import shutil
import subprocess
import unittest

PAGE = pathlib.Path(__file__).resolve().parent.parent / "voice_line" / "web" / "page.html"

HARNESS = r"""
const lines = [], got = [], stopped = [];
let nextId = 0;
function fakeStream() { const id = ++nextId; const t = { id, kind: 'audio', readyState: 'live', muted: false, enabled: true,
  stop() { stopped.push(id); this.readyState = 'ended'; } }; return { getAudioTracks: () => [t], getTracks: () => [t] }; }
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: { getUserMedia: async (c) => { got.push(c); return fakeStream(); } } } });
global.life = (t) => lines.push(t);
global.send = () => {};
global.Q = { get: () => null };
global.ws = null;
class LabECapture { constructor(o) { this.stream = o.stream; this.frames = 0; this.started = false; } async start() { this.started = true; } stop() { this.stopped = true; } }
global.LabECapture = LabECapture;
const old = fakeStream();
const oldCap = new LabECapture({ stream: old });
global.call = { on: true, rtc: false, stream: old, cap: oldCap, ctx: { state: 'running', resume: async () => {} }, muted: MUTED, paused: false, frames: 7 };
CODE
(async () => {
  await micAgain('a test');
  const t = call.stream.getAudioTracks()[0];
  console.log(JSON.stringify({ asked: got.length, newTrack: t.id, oldStopped: stopped.includes(old.getAudioTracks()[0].id),
    capOnNew: call.cap.stream === call.stream && call.cap.started, oldCapStopped: !!oldCap.stopped, enabled: t.enabled, lines }));
})();
"""


def run(muted):
    html = PAGE.read_text()
    m = re.search(r"function makeCapture\(.*?(?=\nfunction teardown\()", html, re.S)
    assert m, "the page has no microphone-again functions"
    js = HARNESS.replace("CODE", m.group(0)).replace("MUTED", "true" if muted else "false")
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


@unittest.skipIf(shutil.which("node") is None, "node")
class Mic_again(unittest.TestCase):
    def test_a_live_track_is_still_replaced_and_put_on_the_capture(self):
        r = run(muted=False)
        self.assertEqual(r["asked"], 1)
        self.assertNotEqual(r["newTrack"], 1)
        self.assertTrue(r["oldStopped"] and r["capOnNew"] and r["oldCapStopped"], r)
        self.assertTrue(r["enabled"])

    def test_callers_mute_stays_as_caller_set_it(self):
        self.assertFalse(run(muted=True)["enabled"])

    def test_the_track_state_is_logged_before_and_after(self):
        lines = run(muted=False)["lines"]
        self.assertTrue(lines[0].startswith("taking the microphone again (a test): track live, muted false, enabled true, capture frames 0"), lines)
        self.assertTrue(lines[-1].startswith("microphone taken again: track live"), lines)

    def test_the_context_running_again_and_the_page_shown_again_both_take_it_again(self):
        html = PAGE.read_text()
        self.assertRegex(html, r"if \(call\.ctxWasDown\) \{[^\n]*micAgain\(")
        shown = html[html.index("async function pageShown"):]
        shown = shown[:shown.index("\n}\n")]
        self.assertEqual(shown.count("await micAgain('the page was shown again')"), 2)   # (the WebRTC path and the page path)


if __name__ == "__main__":
    unittest.main()
