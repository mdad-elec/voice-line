"""The WebRTC leg. A call that can survive switching apps on an iPhone (Safari keeps a WebRTC audio track running in the
background; the page's WebSocket and AudioWorklet path does not).

A leg is a page (a client of the line's page socket): this process is a WebRTC peer for the phone (aiortc, on this machine) AND
a websocket client of the line, speaking the line's page protocol. The line's ears, voice, record and talker are unchanged;
nothing of the caller's audio leaves the machines you run (the media goes phone <-> this machine directly, or through your own relay
when the network needs one).

  phone (Safari)  --HTTPS: /rtc page, POST /rtc/offer-->  this leg  --ws://127.0.0.1:<line port>/ws-->  the line
                  <======= WebRTC audio (Opus, SRTP) ======>          mic frames 16 kHz in, voice chunks out, the acks

Its settings are the [rtc] section of the configuration, with line.port and line.key_file. Two modes (rtc.mode):
- loopback (default): HTTP listener, line WebSocket and ICE candidates use IPv4 loopback only (tests).
- live: any ICE candidate, your own TURN relay with short-lived credentials (rtc.turn_urls, the secret read once into memory
  from rtc.turn_secret_command or rtc.turn_secret_file, never logged)."""
import asyncio
import collections
import fractions
import json
import os
import random
import pathlib
import re
import stat
import struct
import time
from urllib.parse import urlencode

import numpy as np
import aioice.ice
from aiohttp import web
from aiortc import MediaStreamTrack, RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.sdp import SessionDescription
from av import AudioFrame, AudioResampler
import websockets

from . import config
from .cue import RTC_CUE_FRAME, RTC_CUE_OUT, RTC_CUE_PID, RTC_CUE_RATE
from . import key
from . import system
from . import telemetry
from . import working_sound

CFG = config.settings()

HERE = pathlib.Path(__file__).resolve().parent
OUT_RATE = RTC_CUE_RATE
FRAME_16K = 640                     # 40 ms at 16 kHz, as the page sends
CHUNK_MAGIC, BC_PID = 0xFFFFFFFE, 0xFFFFFFF0
# Per-call audio setup can include cold VAD initialization even on a warm
# line. Give it a bounded startup window distinct from ICE negotiation.
LINE_START_TIMEOUT_S = CFG.rtc.line_start_s
CONNECT_S = CFG.rtc.connect_s            # a peer that has not connected this long after the answer never will: the leg ends, and the line's call
READING_EVERY = 5           # frames (of 20 ms) between the reading messages of a sentence that is going out
NET_S = 2.0                 # the call leg's network reading goes to the line this often (the call's numbers; RTCP only)


LIVE = CFG.rtc.mode == "live"
TEST_JITTER_MS = CFG.test.rtc_jitter_ms     # (tests only: degraded delivery)
TEST_DROP = CFG.test.rtc_drop
TURN_URLS = [u for u in CFG.rtc.turn_urls if u.strip()] if LIVE else []
TURN_TTL_S = CFG.rtc.turn_ttl_s
_SECRET = {"v": None}


def _turn_secret():
    """The relay's shared secret, fetched once by rtc.turn_secret_command or from rtc.turn_secret_file (kept in memory,
    never logged). Live only."""
    if LIVE and _SECRET["v"] is None and (CFG.rtc.turn_secret_command or CFG.rtc.turn_secret_file):
        _SECRET["v"] = config.secret(CFG.rtc.turn_secret_file, CFG.rtc.turn_secret_command) or None
    return _SECRET["v"]


def ice_servers():
    """ICE servers for both ends: with our own TURN relay (coturn, use-auth-secret), short-lived credentials by the TURN
    REST scheme, made fresh for every call; nothing stored. The isolated lab has none: loopback host candidates only."""
    if not LIVE:
        return []
    out = [dict(x) for x in CFG.rtc.ice_servers]
    secret = _turn_secret() if TURN_URLS else None
    if TURN_URLS and secret:
        import base64
        import hashlib
        import hmac
        user = f"{int(time.time()) + TURN_TTL_S}:lab-{os.urandom(3).hex()}"     # (unique per mint: coturn user-quota counts per username, and the page and the leg minted the same one within a second)
        cred = base64.b64encode(hmac.new(secret.encode(), user.encode(), hashlib.sha1).digest()).decode()
        out.append({"urls": TURN_URLS, "username": user, "credential": cred})
    return out


def live_configuration():
    """The live leg's stage: always attached (the line it calls decides about the session), the page key, the ports: the
    line's (line.port, on this machine) and the leg's own (rtc.port)."""
    token = pathlib.Path(CFG.line.key_file)
    the_key(token)
    return (lambda: True), token, CFG.line.port, CFG.rtc.port


def configuration():
    """The loopback-only leg (tests): the same key file and ports as live, peers on 127.0.0.1 only."""
    return live_configuration()


def read_token(path):
    fd = system.HERE.open_regular(path)       # (O_NOFOLLOW on Linux and macOS; checked before and after on Windows)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("invalid RTC token file")
        data = stream.read(513)
    if len(data) > 512 or not data.strip():
        raise ValueError("invalid RTC token size")
    return data.decode().strip()


_KEY = {}
PREFIXES = tuple(dict.fromkeys(("", CFG.rtc.path.rstrip("/"))))   # (served at the root and under rtc.path)


def the_key(token):
    """The page key: the output of line.key_command (run once), else the key file, read on every request."""
    if CFG.line.key_command:
        if "v" not in _KEY:
            _KEY["v"] = config.secret("", CFG.line.key_command)
        return _KEY["v"]
    return read_token(token)


def log(*a):
    print(time.strftime("%H:%M:%S"), "[rtc-leg]", *a, flush=True)


# ---------------------------------------------------------------------------------------------------------- the voice, out to the phone
class Voice(MediaStreamTrack):
    """The line's voice as a WebRTC audio track: 20 ms frames at 48 kHz from the chunks the line sends; silence when there are none.
    It sends the line the same acks the page does (sched, playing, played, cut_at), on this track's own clock."""
    kind = "audio"

    def __init__(self, leg, authorized=None):
        super().__init__()
        self.leg = leg
        self.authorized = authorized
        self.buf = collections.deque()  # [(pid, last, int16 array at 48 kHz, seq)]
        self.pos = 0
        self.queued_samples = 0
        self.t = 0
        self.t0 = None
        self.clock_started = asyncio.Event()
        self.started = set()
        self.failed = set()
        self.gain = 1.0
        self.paused = False
        self.cue = None
        self.cue_pos = 0
        self.working = working_sound.OneShot(OUT_RATE)  # the working sounds: play / stop from the line, only in frames with no voice
        # the reading highlight: how much of each sentence has really gone out on this track, sent to the page (data channel)
        self.played, self.lasts, self.frames = {}, set(), 0

    def push(self, pid, seq, last, rate, pcm):
        if pid in self.failed:
            return
        if pid == RTC_CUE_PID:
            if rate == OUT_RATE and 0 < len(pcm) <= OUT_RATE * 6 and len(pcm) % 6 == 0 and not self.buf:
                self.stop_cue()
                self.cue = (seq, np.frombuffer(pcm, "<i2"))
            return
        a = np.frombuffer(pcm, "<i2").astype(np.int16)
        if rate != OUT_RATE and len(a):
            a = np.interp(np.arange(0, len(a), rate / OUT_RATE), np.arange(len(a)), a).astype(np.int16)
        self.stop_cue()
        self.working.hush()
        if last:
            self.lasts.add(pid)
        queued = self.queued_samples - self.pos
        at_ms = max(self.clock_ms(), self.t * 1000 / OUT_RATE) + max(0, queued) / OUT_RATE * 1000
        self.buf.append((pid, last, a, seq))
        self.queued_samples += len(a)
        if not self.paused:
            self.leg.send({"type": "sched", "pid": pid, "seq": seq, "at": round(at_ms, 2)})

    def pause(self):
        """Round 8: hold the voice where it is: silence from now, the buffer kept; the line's reference after now cleared."""
        if not self.paused:
            self.paused = True
            self.leg.send({"type": "cut_at", "at": self.t / 48})

    def resume(self):
        """Continue from the same sample; the remaining chunks are scheduled again at their new times."""
        if not self.paused:
            return
        self.paused = False
        at = self.t - self.pos                  # (the chunk in play starts pos samples before now)
        for pid, _last, a, seq in self.buf:
            self.leg.send({"type": "sched", "pid": pid, "seq": seq, "at": round(at / 48, 2)})
            at += len(a)

    def stop_cue(self):
        self.cue, self.cue_pos = None, 0

    def cut(self):
        self.cue, self.cue_pos = None, 0
        self.working.hush()
        self.buf, self.pos = collections.deque(), 0
        self.queued_samples = 0
        self.played.clear()
        self.lasts.clear()
        self.started.clear()
        self.paused = False
        self.leg.send({"type": "cut_at", "at": self.t / 48})

    def fail(self, pid):
        """A failed synthesis is never a completed playback, even if some chunks reached the leg."""
        self.failed.add(pid)
        if self.buf and self.buf[0][0] == pid:
            self.pos = 0
        self.buf = collections.deque(chunk for chunk in self.buf if chunk[0] != pid)
        self.queued_samples = sum(len(x[2]) for x in self.buf)
        self.started.discard(pid)

    def duck(self, gain):
        self.gain = max(0.0, min(1.0, float(gain)))
        self.leg.send({"type": "duck_at", "at": self.t / 48, "gain": self.gain})

    def reading(self, pid):
        """To the page: seconds of this sentence that have gone out, seconds of it made so far, and whether that is all of it.
        The page sweeps its reading highlight by these (the voice gives no word timing)."""
        played = self.played.get(pid, 0)
        queued = sum(len(x[2]) for x in self.buf if x[0] == pid) - (self.pos if self.buf and self.buf[0][0] == pid else 0)
        last = pid in self.lasts
        if last and queued <= 0:
            self.played.pop(pid, None)
            self.lasts.discard(pid)
        to_page = getattr(self.leg, "to_page", None)
        if to_page is not None:
            to_page(json.dumps({"type": "reading", "pid": pid, "played_s": round(played / OUT_RATE, 3),
                                "known_s": round((played + max(0, queued)) / OUT_RATE, 3), "last": last}))

    def clock_ms(self):
        return (time.monotonic() - self.t0) * 1000 if self.t0 else 0.0

    async def recv(self):
        if self.t0 is None:
            self.t0 = time.monotonic()
            self.clock_started.set()
        n = RTC_CUE_FRAME
        now = time.monotonic()
        due = self.t0 + self.t / OUT_RATE
        if now - due > 0.15:
            # Re-anchor after a scheduler stall to avoid a burst flood into the peer jitter buffer
            self.t0 = now - self.t / OUT_RATE
            due = now
        await asyncio.sleep(max(0.0, due - now))
        if self.authorized is not None and not self.authorized():
            self.stop_cue()
            self.buf, self.pos, self.queued_samples = collections.deque(), 0, 0
        out = np.zeros(n, np.int16)
        k = 0
        touched, done = [], []
        while k < n and self.buf and not self.paused:
            pid, last, a, _seq = self.buf[0]
            take = min(n - k, len(a) - self.pos)
            if take > 0 and pid not in self.started and pid != BC_PID:
                self.started.add(pid)
                self.leg.send({"type": "playing", "pid": pid})
            seg = a[self.pos:self.pos + take]
            out[k:k + take] = seg if self.gain == 1.0 else (seg * self.gain).astype(np.int16)
            k += take
            self.pos += take
            if take > 0 and pid != BC_PID:
                if pid not in self.played:
                    self.played[pid] = 0
                    done.append(pid)        # (its first frame: told at once)
                self.played[pid] += take
                if pid not in touched:
                    touched.append(pid)
            if self.pos >= len(a):
                self.buf.popleft()
                self.queued_samples = max(0, self.queued_samples - len(a))
                self.pos = 0
                if last and pid in self.started and not any(x[0] == pid for x in self.buf):
                    self.leg.send({"type": "played", "pid": pid})
                    self.started.discard(pid)
                    done.append(pid)
        self.frames += 1
        for pid in touched:
            if pid in done or self.frames % READING_EVERY == 0:
                self.reading(pid)
        if k == 0 and self.cue is not None and not self.paused:
            seq, samples = self.cue
            take = min(n, len(samples) - self.cue_pos)
            out[:take] = samples[self.cue_pos:self.cue_pos + take]
            self.leg.send({"type": "cue_frame", "seq": seq, "at_sample": self.t,
                           "offset": self.cue_pos, "samples": take})
            self.cue_pos += take
            if self.cue_pos == len(samples):
                self.cue, self.cue_pos = None, 0
        if k == 0 and self.cue is None and not self.paused and not self.buf:
            w = self.working.take(n)
            if w is not None:
                out[:] = w
        f = AudioFrame.from_ndarray(out.reshape(1, -1), format="s16", layout="mono")
        f.sample_rate, f.pts, f.time_base = OUT_RATE, self.t, fractions.Fraction(1, OUT_RATE)
        self.t += n
        return f


# ---------------------------------------------------------------------------------------------------------- one call
class Leg:
    def __init__(self, authorized, token, line_port):
        self.ws = None
        self.authorized, self.token, self.line_port = authorized, token, line_port
        self.voice = Voice(self, authorized)
        self.pc = None
        self.seq = 0
        self.before = 0
        self.ended = False
        self.got_frames = 0
        self.events = collections.deque(maxlen=64)
        self.said_events = collections.deque(maxlen=20)
        self.muted = False
        self.paused = False
        self.dc = None
        self.tasks = []
        self._send_q = None
        self._on_close = None
        self.line_ready = asyncio.get_running_loop().create_future()
        self.call_identity = None
        self.ua = "webrtc-leg"
        self.talker = None
        self.worker = None
        self.connected_once = False

    def to_page(self, text):
        """The line's own messages (rows, work, stage, the call's state) go on to the page over the call's data channel."""
        dc = self.dc
        if dc is not None and dc.readyState == "open":
            try:
                dc.send(text)
            except Exception:  # noqa: BLE001
                pass

    def send(self, obj):
        if self.ws is not None and not self.ended and self.authorized():
            data = json.dumps(obj)
            if self._send_q is not None:
                try:
                    self._send_q.put_nowait(data)
                    return
                except asyncio.QueueFull:
                    return
            asyncio.ensure_future(self._send(data))

    async def _send_raw(self, data):
        if self._send_q is not None and not self.ended:
            await self._send_q.put(data)
            return
        await self.ws.send(data)

    async def _ws_pump(self):
        while not self.ended:
            data = await self._send_q.get()
            if data is None or self.ws is None:
                return
            try:
                await self.ws.send(data)
            except Exception:  # noqa: BLE001
                return

    async def _send(self, data):
        try:
            await self.ws.send(data)
        except Exception:  # noqa: BLE001
            pass

    async def open_line(self):
        if not self.authorized():
            raise RuntimeError("RTC attachment changed")
        key_val = the_key(self.token)
        self.ws = await websockets.connect(f"ws://127.0.0.1:{self.line_port}/ws?{urlencode({'k': key_val})}",
                                           max_size=512 * 1024, proxy=None)
        if not self.authorized():
            raise RuntimeError("RTC attachment changed")
        self._send_q = asyncio.Queue(maxsize=2048)
        # (media pending: the line makes no record and no copy for this call until its sound connects)
        start_msg = {"type": "call_start", "ua": f"webrtc-leg ({self.ua[:160]})", "ctx_rate": OUT_RATE, "capture": "worklet", "mode": "default",
                     "out": RTC_CUE_OUT, "track": {"label": "webrtc leg (aiortc)", "sampleRate": 16000},
                     "media": "pending"}
        if self.talker:
            start_msg["talker"] = self.talker
        if self.worker:
            start_msg["worker"] = self.worker
        await self.ws.send(json.dumps(start_msg))
        self.tasks.extend([asyncio.create_task(self._ws_pump()), asyncio.create_task(self._from_line()),
                           asyncio.create_task(self._keep_mic()), asyncio.create_task(self._net())])
        started = time.monotonic()
        try:
            ready = await asyncio.wait_for(self.line_ready, timeout=LINE_START_TIMEOUT_S)
        except TimeoutError:
            log(f"line startup timed out after {LINE_START_TIMEOUT_S}s; closing unaccepted call")
            raise web.HTTPGatewayTimeout(text="The voice line did not confirm call startup in time. Press Call to try again.") from None
        if not ready:
            raise web.HTTPServiceUnavailable(text="the isolated line refused the call")
        log(f"line confirmed call startup in {time.monotonic() - started:.2f}s")

    async def _from_line(self):
        try:
            async for m in self.ws:
                if not self.authorized():
                    break
                if isinstance(m, (bytes, bytearray)):
                    if len(m) >= 16:
                        magic, pid, seq, rate = struct.unpack("<IIII", m[:16])
                        if magic == CHUNK_MAGIC and (pid != RTC_CUE_PID or not self.paused):
                            self.voice.push(pid, seq & 0x7FFFFFFF, bool(seq & 0x80000000), rate, m[16:])
                    continue
                j = json.loads(m)
                if j.get("type") == "working_sound":
                    if j.get("do") == "play" and not self.paused:
                        self.voice.working.play(j.get("slot"))
                    elif j.get("do") == "stop":
                        self.voice.working.stop()
                    continue
                if j.get("type") in {"cue_stop", "say"}:
                    self.voice.stop_cue()
                    if j["type"] == "say":
                        self.voice.working.hush()   # (a sentence of mine is on its way)
                    if j["type"] == "cue_stop":
                        continue
                self.events.append(j.get("type"))
                if j.get("type") == "say" and j.get("text"):
                    self.said_events.append(j.get("text"))
                if j.get("type") != "hello":
                    self.to_page(m)
                if j.get("type") == "cut":
                    self.voice.cut()
                elif j.get("type") == "piece_failed":
                    self.voice.fail(j["pid"])
                elif j.get("type") == "pause_voice":
                    self.voice.pause()
                elif j.get("type") == "resume_voice":
                    self.voice.resume()
                elif j.get("type") in ("duck", "unduck"):
                    self.voice.duck(j.get("gain", 0.18) if j["type"] == "duck" else 1.0)
                elif j.get("type") == "call":
                    state = j.get("state")
                    if state == "on":
                        self.call_identity = {"call": j.get("call"), "generation": j.get("generation")}
                    if state in {"on", "off", "refused", "gone"} and not self.line_ready.done():
                        self.line_ready.set_result(state == "on")
                    if state in {"off", "refused", "gone"}:
                        break
        except Exception as e:  # noqa: BLE001
            log("line socket ended:", type(e).__name__)
        finally:
            if not self.line_ready.done():
                self.line_ready.set_result(False)
            self.voice.cut()
            if not self.ended:
                asyncio.ensure_future(self.close())

    def mic_frame(self, pcm16k, at_ms=None):
        """`at_ms`: where these samples sit on the voice track's clock. Phone frames carry their MEDIA time (their RTP timestamps,
        anchored once to the track clock), so network jitter and a busy PC no longer read as audio lost inside the page; only a real
        gap in the phone's timestamps does. Silence the leg makes itself is stamped by the track clock."""
        at = self.voice.clock_ms() if at_ms is None else at_ms
        at = max(at, getattr(self, "last_at", 0.0))
        self.last_at = at
        hdr = struct.pack("<HBBIIII", 0xE1A5, 1, 0, self.seq, OUT_RATE, self.before & 0xFFFFFFFF,
                          int(at) & 0xFFFFFFFF)
        self.seq += 1
        self.before += FRAME_16K * 3
        return hdr + pcm16k

    async def on_connection_state(self, state):
        """The peer's state: connected -> the line hears that the call's sound is up (once); failed or closed -> the leg ends."""
        if state == "connected" and not self.connected_once:
            self.connected_once = True
            self.send({"type": "media", "state": "connected"})
        elif state in ("failed", "closed"):
            await self.close()

    async def connect_deadline(self):
        """A call whose sound never connects must not hold the line: with no connection CONNECT_S after the answer, the leg
        ends (which ends the line's call). The page's own hang-up cannot reach the leg over a data channel that never opened."""
        await asyncio.sleep(CONNECT_S)
        if not self.ended and not self.connected_once:
            pc = self.pc
            log(f"no connection {CONNECT_S:.0f} s after the answer (state {getattr(pc, 'connectionState', None)}; "
                f"{ice_summary(pc)}): ending the call")
            await self.close()

    async def _net(self):
        """The call's numbers: round trip, loss and jitter of this call leg, from aiortc's own RTCP statistics (what the phone
        reports of my voice; what the line measures of the caller's microphone), to the line every NET_S. Nothing on the audio path."""
        keep = None
        while not self.ended:
            await asyncio.sleep(NET_S)
            pc = self.pc
            if pc is None or pc.connectionState != "connected" or not self.authorized():
                continue
            try:
                reading, keep = telemetry.net_reading(list((await pc.getStats()).values()), keep)
            except Exception as e:  # noqa: BLE001
                log("net reading:", type(e).__name__)
                continue
            pair = selected_pair(pc)
            if " <-> " in pair:
                reading["path"] = "relay" if "relay/" in pair else "direct"
            self.send({"type": "net", **reading})

    async def _keep_mic(self):
        """Frames keep flowing every 40 ms even when the phone sends none for a moment (the line takes a silent microphone as gone)."""
        await self.voice.clock_started.wait()
        while not self.ended:
            await asyncio.sleep(FRAME_16K / 16000)
            if not self.authorized():
                return
            if time.monotonic() - getattr(self, "last_frame", 0) > 1.0 and self.ws is not None:
                self.media_anchor = None        # (the phone went quiet: its next frame is anchored afresh to the track clock)
                self.kept_quiet = True          # (and the stretch this silence covered is not filled again from its timestamps)
                try:
                    await self._send_raw(self.mic_frame(bytes(FRAME_16K * 2)))
                except (websockets.ConnectionClosed, OSError):
                    return

    async def from_phone(self, track):
        """The phone's microphone track -> 16 kHz int16 frames of 640 samples -> the line."""
        rs = AudioResampler(format="s16", layout="mono", rate=16000)
        pend = np.zeros(0, np.int16)
        pend_at = None                       # media time (16 kHz samples) of pend[0]
        self.media_anchor = None             # (track clock ms, media sample) of the first block after a start or a quiet spell
        while not self.ended:
            try:
                frame = await track.recv()
            except Exception:  # noqa: BLE001
                break
            if TEST_DROP and random.random() < TEST_DROP:
                continue                     # (tests only: a lost packet)
            if TEST_JITTER_MS and random.random() < 0.05:
                await asyncio.sleep(random.random() * TEST_JITTER_MS / 1000)     # (tests only: a late, bursty delivery)
            start = None
            if frame.pts is not None and frame.time_base is not None:
                start = int(round(float(frame.pts * frame.time_base) * 16000))
            expect = None if pend_at is None else pend_at + len(pend)
            gap = None if start is None or expect is None else start - expect
            if getattr(self, "kept_quiet", False):
                self.kept_quiet = False
                pend, pend_at = np.zeros(0, np.int16), start if start is not None else (expect or 0)
            elif gap is not None and 320 < gap <= 32000:
                # (the phone sent nothing for that stretch: Safari's DTX in quiet moments, or a lost packet. Filled with near-silent
                # noise, never exact zeros, so the line sees continuous audio on the phone's own timeline and no false holes)
                pend = np.concatenate([pend, np.random.randint(-4, 5, gap, dtype=np.int16)])
                self.gap_filled_ms = getattr(self, "gap_filled_ms", 0) + gap / 16
            elif gap is not None and (gap > 32000 or gap < -320):
                pend, pend_at = np.zeros(0, np.int16), start      # (a timestamp jump: the partial block is dropped, re-anchored)
            elif pend_at is None or not len(pend):
                pend_at = start if start is not None else (expect or 0)
            for f in rs.resample(frame):
                a = f.to_ndarray().reshape(-1).astype(np.int16)
                pend = np.concatenate([pend, a])
            while len(pend) >= FRAME_16K:
                await self.voice.clock_started.wait()
                if not self.authorized():
                    return
                blk, pend = pend[:FRAME_16K], pend[FRAME_16K:]
                blk_at, pend_at = pend_at, pend_at + FRAME_16K
                now = self.voice.clock_ms()
                if self.media_anchor is None or abs(self.media_anchor[0] + (blk_at - self.media_anchor[1]) / 16 - now) > 1000:
                    self.media_anchor = (now, blk_at)        # (first block, after quiet, or drifted a second off the track clock)
                at_ms = self.media_anchor[0] + (blk_at - self.media_anchor[1]) / 16
                if self.muted:
                    blk = np.zeros(FRAME_16K, np.int16)
                self.got_frames += 1
                self.last_frame = time.monotonic()
                try:
                    await self._send_raw(self.mic_frame(blk.tobytes(), at_ms))
                except Exception:  # noqa: BLE001
                    return

    async def close(self):
        if self.ended:
            return
        self.ended = True
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:  # noqa: BLE001
                pass
        self.voice.stop()
        try:
            if self.ws is not None:
                try:
                    async with asyncio.timeout(1):
                        if self.authorized():
                            await self._send(json.dumps({"type": "call_end"}))
                        await self.ws.close()
                except Exception:  # noqa: BLE001
                    pass
        finally:
            me = asyncio.current_task()
            others = [t for t in self.tasks if t is not me]      # (close() may run inside one of its own tasks: never await itself)
            for task in others:
                task.cancel()
            await asyncio.gather(*others, return_exceptions=True)
            if self.pc is not None:
                try:
                    async with asyncio.timeout(3):
                        await self.pc.close()
                except Exception:  # noqa: BLE001
                    pass


def ice_summary(pc):
    """What ICE had to work with, for the log: the kinds of the remote (phone's) and local candidates, and the check states."""
    try:
        for t in pc.getTransceivers():
            conn = t.sender.transport.transport._connection
            kind = lambda cs: ",".join(sorted({f"{c.type}/{c.transport}" for c in cs})) or "none"  # noqa: E731
            checks = ",".join(sorted({str(getattr(c, "state", "?")).split(".")[-1] for c in getattr(conn, "_check_list", [])})) or "none"
            return f"remote {kind(conn.remote_candidates)}; local {kind(conn.local_candidates)}; checks {checks}"
    except Exception as e:  # noqa: BLE001
        return f"candidates unknown ({type(e).__name__})"
    return "no transport"


def selected_pair(pc):
    """The nominated ICE pair of a connected call, e.g. "local relay/udp 203.0.113.7 <-> remote srflx/udp 1.2.3.4" (relay or direct)."""
    try:
        for t in pc.getTransceivers():
            conn = t.sender.transport.transport._connection
            for pair in (conn._nominated or {}).values():
                lc, rc = pair.local_candidate, pair.remote_candidate
                return f"local {lc.type}/{lc.transport} {lc.host} <-> remote {rc.type}/{rc.transport} {rc.host}"
    except Exception as e:  # noqa: BLE001
        return f"unknown ({type(e).__name__})"
    return "none nominated"


def _family(addr):
    """An address's family for the log, never the address: v4, v6, mdns, name or none."""
    a = str(addr or "").strip().strip("[]")
    if not a:
        return "none"
    if a.lower().endswith(".local"):
        return "mdns"
    if ":" in a:
        return "v6"
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", a):
        return "v4"
    return "name"


def offer_diag(sdp):
    """What a phone's offer carried, for the log (11-29: five offers with no candidates at all): the candidates by
    type/protocol/family, the m-lines, end-of-candidates marks. No address is logged."""
    counts, mlines, eoc = {}, 0, 0
    for line in str(sdp or "").splitlines():
        if line.startswith("m="):
            mlines += 1
        elif line.startswith("a=end-of-candidates"):
            eoc += 1
        elif line.startswith("a=candidate:"):
            m = re.match(r"a=candidate:\S+ \d+ (\S+) \d+ (\S+) \d+ typ (\S+)", line)
            k = f"{m.group(3).lower()}/{m.group(1).lower()}/{_family(m.group(2))}" if m else "unparsed"
            counts[k] = counts.get(k, 0) + 1
    cands = ",".join(f"{k}x{v}" for k, v in sorted(counts.items())) or "none"
    return f"candidates {sum(counts.values())} [{cands}] m-lines {mlines} end-of-candidates {eoc}"


def offer_candidates(sdp):
    """How many ICE candidates an offer carries. The page sends its whole offer at once (no trickle), so none means no path."""
    return sum(1 for line in str(sdp or "").splitlines() if line.startswith("a=candidate:"))


def request_family(request):
    """The family of the address the request came from, as far as the funnel passes one (X-Forwarded-For), else the socket's."""
    fwd = request.headers.get("X-Forwarded-For", "") if getattr(request, "headers", None) is not None else ""
    if fwd:
        return f"forwarded {_family(fwd.split(',')[0])}"
    return f"socket {_family(getattr(request, 'remote', None))} (no forwarded header)"


def page_diag(text):
    """The page's own diagnostics line from the offer, printable and bounded."""
    return re.sub(r"[^\x20-\x7e]", "?", str(text or ""))[:900] or "none"


LEGS = {}
STAGED = web.AppKey("staged", tuple)


async def offer(request):
    try:
        body = await request.json()
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="JSON offer body required") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="JSON object required")
    # ICE restart renegotiation on an existing live leg (e.g. mobile Wi-Fi <-> 5G switch)
    existing_lid = str((getattr(request, "query", None) or {}).get("leg") or "")
    if existing_lid and existing_lid in LEGS:
        leg = LEGS[existing_lid]
        if leg.ended or leg.pc is None or body.get("type") != "offer" or not isinstance(body.get("sdp"), str):
            raise web.HTTPBadRequest(text="cannot renegotiate ended leg")
        log(f"rtcdiag ice-restart offer for leg {existing_lid}: {offer_diag(body.get('sdp'))}")
        if not offer_candidates(body["sdp"]):
            log("refused an ice-restart: the phone's offer has NO network address (ICE candidates)")
            return web.json_response({"error": "no-candidates"}, status=422)
        await leg.pc.setRemoteDescription(RTCSessionDescription(sdp=body["sdp"], type=body["type"]))
        await leg.pc.setLocalDescription(await leg.pc.createAnswer())
        return web.json_response({"sdp": leg.pc.localDescription.sdp, "type": leg.pc.localDescription.type, "leg": existing_lid})
    log(f"rtcdiag offer: from {request_family(request)}; {offer_diag(body.get('sdp'))}")
    if isinstance(body, dict) and body.get("diag"):
        log(f"rtcdiag page: {page_diag(body.get('diag'))}")
    if LIVE:
        if body.get("type") != "offer" or not isinstance(body.get("sdp"), str):
            raise web.HTTPBadRequest(text="an offer is required")
        if not offer_candidates(body["sdp"]):
            # 2026-12-10: three calls in a row offered no candidates (the phone's page had been open ~7 h); each one
            # started the line and then waited 20 s for a path that could never form. Refused at once, said plainly.
            log("refused a call: the phone's offer has NO network address (ICE candidates), so it could never connect;"
                " the page must be reloaded (a page open for hours in a phone browser does this)")
            return web.json_response({"error": "no-candidates", "message": "the phone gave no network address for the "
                                      "call; reload the page and press Call again"}, status=422)
        servers = ice_servers()
    else:
        try:
            sdp = SessionDescription.parse(body["sdp"])
            candidates = [c for m in sdp.media for c in m.ice_candidates]
            if (body["type"] != "offer" or not candidates
                    or any(c.ip != "127.0.0.1" or c.type != "host" for c in candidates)):
                raise ValueError("outside isolated media scope")
        except (ValueError, KeyError, TypeError, AttributeError, AssertionError):
            raise web.HTTPBadRequest(text="RTC requires a loopback-only offer") from None
        servers = []
    bound, token, line_port, _ = request.app[STAGED]
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[RTCIceServer(**x) for x in servers]))
    leg = Leg(bound, token, line_port)
    leg.pc = pc
    lid = f"{int(time.time() * 1000) % 10 ** 9:09d}"
    LEGS[lid] = leg
    leg._on_close = lambda lid_=lid: LEGS.pop(lid_, None)

    @pc.on("track")
    def on_track(track):
        if track.kind == "audio":
            log("phone audio track arrived")
            leg.tasks.append(asyncio.create_task(leg.from_phone(track)))

    @pc.on("connectionstatechange")
    async def on_state():
        log("peer connection", pc.connectionState)
        if pc.connectionState == "connected":
            log("selected pair:", selected_pair(pc))
        try:
            await leg.on_connection_state(pc.connectionState)
        finally:
            if leg.ended:
                LEGS.pop(lid, None)

    leg.ua = str(body.get("ua") or "webrtc-leg")
    if isinstance(body.get("talker"), (str, dict)):
        leg.talker = body.get("talker")
    if isinstance(body.get("worker"), (str, dict)):
        leg.worker = body.get("worker")

    @pc.on("datachannel")
    def on_dc(ch):
        leg.dc = ch
        @ch.on("message")
        def on_msg(msg):
            try:
                j = json.loads(msg)
            except (ValueError, TypeError):
                return
            if not isinstance(j, dict) or leg.ended or not leg.authorized():
                return
            if j.get("type") == "text":
                # The browser's display socket is not the call owner. Only this leg's
                # private data channel can submit text, fenced to its accepted call.
                if not leg.call_identity or any(j.get(k) != v for k, v in leg.call_identity.items()):
                    return
                text = j.get("text")
                if isinstance(text, str) and text.strip():
                    leg.send({"type": "text", "text": text[:8000]})
                return
            if j.get("type") == "mute":
                leg.muted = bool(j.get("on"))
            if j.get("type") == "pause":
                leg.paused = bool(j.get("on"))
                if leg.paused:
                    leg.voice.stop_cue()
                    leg.voice.working.stop()
            if j.get("type") == "set_talker":
                prov = j.get("provider")
                mdl = j.get("model")
                if isinstance(prov, str) and prov.strip():
                    leg.send({"type": "set_talker", "provider": prov.strip()[:40],
                              "model": mdl.strip()[:120] if isinstance(mdl, str) else ""})
                return
            if j.get("type") == "set_worker":
                cli = j.get("cli")
                mdl = j.get("model")
                eff = j.get("effort")
                if isinstance(cli, str) and cli.strip():
                    leg.send({
                        "type": "set_worker",
                        "cli": cli.strip()[:40],
                        "model": mdl.strip()[:120] if isinstance(mdl, str) else "",
                        "effort": eff.strip()[:40] if isinstance(eff, str) else "",
                    })
                return
            if j.get("type") in ("mute", "pause", "call_end", "stage_close"):
                leg.send(j)
            if j.get("type") == "call_end":
                asyncio.ensure_future(leg.close())

    try:
        await leg.open_line()
        pc.addTrack(leg.voice)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=body["sdp"], type=body["type"]))
        await pc.setLocalDescription(await pc.createAnswer())
    except BaseException:
        # Preserve the actual startup failure (including cancellation), even
        # if cleanup of a partially opened socket/peer also fails.
        try:
            await leg.close()
        except Exception as e:  # noqa: BLE001
            log("call startup cleanup:", type(e).__name__)
        finally:
            LEGS.pop(lid, None)
        raise
    log(f"answer sent; {ice_summary(pc)}")

    async def deadline():
        try:
            await leg.connect_deadline()
        finally:
            if leg.ended:
                LEGS.pop(lid, None)
    leg.tasks.append(asyncio.create_task(deadline()))
    return web.json_response({"sdp": pc.localDescription.sdp, "type": pc.localDescription.type, "leg": lid, "ice": servers,
                              **(leg.call_identity or {})})


async def stats(request):
    return web.json_response({lid: {"frames_to_line": leg.got_frames, "gap_filled_ms": round(getattr(leg, "gap_filled_ms", 0)), "ended": leg.ended, "events": list(leg.events)[-30:],
                                    "said": list(leg.said_events)[-10:]} for lid, leg in LEGS.items()})


async def hangup(request):
    """The page hangs up a leg by its id (the data channel never opens when the peer never connects)."""
    leg = LEGS.pop(str(request.query.get("leg") or ""), None)
    if leg is None:
        return web.json_response({"ok": False}, status=404)
    await leg.close()
    return web.json_response({"ok": True})


async def page(request):
    html = ((HERE / "web" / "page.html").read_text(encoding="utf-8")
            .replace("__LINE_PATH__", CFG.line.path).replace("__RTC_PATH__", CFG.rtc.path))
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store, max-age=0"})


async def ice(request):
    servers = ice_servers()
    try:
        n = sum(len(x["urls"]) if isinstance(x.get("urls"), list) else 1 for x in servers)
    except Exception:  # noqa: BLE001
        n = "?"
    log(f"rtcdiag relay-list served: {len(servers)} servers, {n} urls; from {request_family(request)}")
    return web.json_response(servers)


async def capture_script(request):
    return web.FileResponse(HERE / "web" / "capture.js", headers={"Cache-Control": "no-store"})


ALLOW_ORIGIN = CFG.test.rtc_allow_origin if LIVE else ""     # (live tests only: a call page served by a test line on another port)


@web.middleware
async def cors(request, handler):
    if request.method == "OPTIONS" and ALLOW_ORIGIN:
        r = web.Response()
    else:
        r = await handler(request)
    if ALLOW_ORIGIN:
        r.headers["Access-Control-Allow-Origin"] = ALLOW_ORIGIN
        r.headers["Access-Control-Allow-Headers"] = "content-type"
    return r


@web.middleware
async def need_key(request, handler):
    """Every call and state route needs the key; the tracked static capture script contains no private data."""
    if request.method in ("GET", "HEAD") and request.path in {base + "/capture.js" for base in PREFIXES}:
        return await handler(request)
    bound, token, _, _ = request.app[STAGED]
    try:
        authorized = bound() and key.matches(request.query.get("k") or "", the_key(token))
    except (OSError, ValueError):
        authorized = False
    if not authorized:
        return web.Response(status=403, text="forbidden")
    return await handler(request)


def make_app(stage):
    app = web.Application(middlewares=[cors, need_key] if ALLOW_ORIGIN else [need_key])
    app[STAGED] = stage
    for base in PREFIXES:
        app.router.add_get(base + "/", page) if base else app.router.add_get("/", page)
        app.router.add_get(base + "/capture.js", capture_script)
        app.router.add_post(base + "/offer", offer)
        app.router.add_get(base + "/stats", stats)
        app.router.add_post(base + "/hangup", hangup)
        app.router.add_get(base + "/ice", ice)
    async def _shutdown(_app):
        legs = list(LEGS.values())
        LEGS.clear()
        await asyncio.gather(*(leg.close() for leg in legs), return_exceptions=True)

    app.on_shutdown.append(_shutdown)
    return app


def main():
    try:
        working_sound.load(check=False)     # (the sounds the leg plays: a bad file stops the start, as for the line)
    except working_sound.SoundError as e:
        print(e, flush=True)
        raise SystemExit(config.EX_CONFIG) from None
    if LIVE:
        stage = live_configuration()
        log(f"Live WebRTC leg on 127.0.0.1:{stage[3]} -> line {stage[2]}; relay URLs: {len(TURN_URLS)} "
            f"(secret {'fetched' if (TURN_URLS and _turn_secret()) else 'none'}); pid {os.getpid()}")
        web.run_app(make_app(stage), host="127.0.0.1", port=stage[3], print=None, access_log=None)
        raise SystemExit(0)
    stage = configuration()
    # This process only accepts offers from a local staged peer.
    aioice.ice.get_host_addresses = lambda use_ipv4, use_ipv6: ["127.0.0.1"] if use_ipv4 else []
    log(f"Isolated WebRTC leg on 127.0.0.1:{stage[3]} -> isolated line {stage[2]}")
    web.run_app(make_app(stage), host="127.0.0.1", port=stage[3], print=None, access_log=None)
