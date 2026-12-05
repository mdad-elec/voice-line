"""One consented echo recording (design rule: one take of the caller's phone in a loud room, kept on this machine only,
for echo tuning; nothing wider). A separate tool: the units do not start it.

A page the caller opens on the caller's phone plays a fixed script in the line's own voice at call loudness and records the caller's microphone with
the same browser constraints as the call page, for SCRIPT_SECS. It saves, on this machine only, in capture.dir:
  take.wav   the caller's mic as the browser delivered it (16 kHz mono int16), time-aligned to the script by the page's own clock
  take.json  the browser's applied audio constraints, the page's play/record start times, the cue times the caller was shown
The reference is script.wav itself (rendered once by `render`); the signal after the canceller is computed offline from
take.wav + script.wav by the line's own canceller (echo.py), never on the phone. No recognition, nothing posted to any
session, no talker, no outside service. ONE take: after one saved take every upload is refused (the `taken` mark), and
nothing on the page can make a second.

  voice-line capture render           # the script in the line's voice -> <capture.dir>/script.wav (once)
  voice-line capture serve            # 127.0.0.1:<capture.port> (8830); the page key is the line's (line.key_file)
  rm -f <capture.dir>/take.wav <capture.dir>/take.json     # deletes the recording (the one command)
"""
from __future__ import annotations

import json
import os
import pathlib
import time
import wave

from . import config, key

HERE = pathlib.Path(__file__).resolve().parent
DIR = pathlib.Path(config.settings().capture.dir)
TOKEN = pathlib.Path(config.settings().line.key_file)
PORT = config.settings().capture.port
RATE = 16000
SCRIPT_SECS = 75
MAX_BYTES = RATE * 2 * (SCRIPT_SECS + 15)          # 16 kHz mono int16, at most 90 s: about 2.9 MB

# What the line says (neutral sentences of the kind it speaks, as in the echo bench), and when the caller is asked to speak over it.
SCRIPT = [
    "I'm on it. I'll tell you when it's in.",
    "I'm reading the voice line's settings now.",
    "The canceller takes the played voice as its reference, and the gate judges every window of sound against what it "
    "measured of that voice in this call.",
    "I'm still running the tests, two minutes in.",
    "That's done. Three tests failed in the hearing module, and the rest passed.",
    "The failures are in the overlap rule, where two readings of one sound disagree while the line is speaking.",
    "There is more to it, if you want it.",
    "I'm editing the sound gate now. The change keeps the reference and the microphone on one clock.",
    "I haven't got that yet. I'll tell you when I do.",
]
# (seconds into the take, what the caller says): two stop words and one barge-in over the line's voice; the rest is echo alone
CUES = [(20.0, "Stop."), (38.0, "Wait, check the backups first."), (55.0, "Stop.")]


def key_ok(k):
    try:
        token = TOKEN.read_text().strip()
    except OSError:
        return False
    return key.matches(k or "", token)


def taken():
    return (DIR / "taken").exists()


def save_take(pcm: bytes, meta: dict):
    """-> (status, message). One take only; 0600; nothing else written."""
    if taken():
        return 409, "one take was already saved; the page cannot make another"
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_BYTES:
        return 400, "not a take"
    DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(DIR, 0o700)
    old = os.umask(0o077)
    try:
        mark = DIR / "taken"
        fd = os.open(mark, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)      # (atomic: a second upload cannot race in)
        os.close(fd)
        with wave.open(str(DIR / "take.wav"), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
            w.writeframes(pcm)
        clean = {k: meta.get(k) for k in ("constraints", "settings", "ctx_rate", "play_start", "rec_start", "cues", "ua")}
        clean.update({"saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "seconds": round(len(pcm) / 2 / RATE, 2),
                      "script": SCRIPT})
        (DIR / "take.json").write_text(json.dumps(clean, indent=1))
    finally:
        os.umask(old)
    for f in ("take.wav", "take.json", "taken"):
        os.chmod(DIR / f, 0o600)
    return 200, "saved"


def render():
    """The script in the line's own voice (Pocket TTS, as the line speaks), joined with its own pauses, at 16 kHz."""
    import numpy as np
    import soxr
    from . import audio as audio_shell
    from . import voice as B
    from . import speech as MO
    audio_shell.warm()
    st = MO.Stream(B.MOUTH, audio_shell.VOICE, max_secs=120.0)
    parts = [np.zeros(int(1.5 * RATE), np.float32)]
    for i, line in enumerate(SCRIPT):
        x = np.concatenate([c for c in st.segment(line, last=i == len(SCRIPT) - 1)])
        parts.append(soxr.resample(x, st.rate, RATE).astype(np.float32))
        parts.append(np.zeros(int(0.6 * RATE), np.float32))
    y = np.concatenate(parts)
    y = np.concatenate([y, np.zeros(max(0, SCRIPT_SECS * RATE - len(y)), np.float32)])[:SCRIPT_SECS * RATE]
    DIR.mkdir(parents=True, exist_ok=True)
    with wave.open(str(DIR / "script.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    print(DIR / "script.wav", round(len(y) / RATE, 1), "s")


def make_app():
    from aiohttp import web

    def need(request):
        if not key_ok(request.query.get("k")):
            raise web.HTTPForbidden(text="missing or wrong key")

    async def page(request):
        need(request)
        html = (HERE / "web" / "capture.html").read_text()
        html = html.replace("__CUES__", json.dumps(CUES)).replace("__SECS__", str(SCRIPT_SECS))
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def script(request):
        need(request)
        return web.FileResponse(DIR / "script.wav", headers={"Cache-Control": "no-store"})

    async def state(request):
        need(request)
        return web.json_response({"taken": taken()})

    async def upload(request):
        need(request)
        if taken():
            return web.json_response({"ok": False, "why": "one take was already saved"}, status=409)
        meta = json.loads(request.headers.get("x-take-meta") or "{}")
        body = await request.read()
        status, why = save_take(body, meta)
        return web.json_response({"ok": status == 200, "why": why}, status=status)

    app = web.Application(client_max_size=MAX_BYTES + 1024)
    for base in ("", "/capture"):
        app.router.add_get(base + "/", page)
        app.router.add_get(base + "/script.wav", script)
        app.router.add_get(base + "/state", state)
        app.router.add_post(base + "/upload", upload)
    return app


def main(what):
    if what == "render":
        render()
    elif what == "serve":
        from aiohttp import web
        web.run_app(make_app(), host="127.0.0.1", port=PORT, print=None, access_log=None)
