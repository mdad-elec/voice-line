"""One call through the line's own WebRTC leg from this machine: a spoken WAV as the microphone, the line's voice recorded.

    python tools/rtc_call.py --leg http://127.0.0.1:8821 --key-file <key file> --wav a.wav [--wav b.wav] --out <dir>
           [--lead 8] [--gap 20] [--tail 25]

A real aiortc peer offers to the leg as the phone's page does (POST <leg>/offer, Opus both ways, the "control" data channel),
plays `--lead` seconds of silence, then each WAV (any rate, mono or stereo) with `--gap` seconds of silence after each, then
`--tail` seconds, and hangs up. It records what the line sends: its voice (out/voice.wav, 48 kHz mono) and every message on the
data channel with its time (out/events.jsonl). It prints JSON: per utterance, when the caller's speech ended, the line's first `say`
after it and its text, the first sound of the voice after it, and every `say` until the next utterance with the time it came
and the time its sound began (all in seconds from the end of the caller's speech). The key is read from the
file and never printed or written. Works against a live leg (rtc.mode = "live": any host candidate) or a loopback leg (--loopback).
Whatever the WAVs say reaches the working session behind the line: point the line at a throwaway session."""
from __future__ import annotations

import argparse
import asyncio
import fractions
import json
import pathlib
import time
import wave

import numpy as np
from aiohttp import ClientSession
from aiortc import MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame, AudioResampler

RATE = 48000
FRAME = 960                      # 20 ms at 48 kHz, as a phone sends
SOUND_DB = -45.0                 # a voice frame louder than this is sound (the line's silence is digital zero)


def load_wav(path):
    """-> float32 mono at 48 kHz."""
    with wave.open(str(path), "rb") as w:
        rate, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if width != 2:
        raise SystemExit(f"{path}: 16-bit PCM WAV needed")
    x = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if rate != RATE:
        t = np.arange(int(len(x) * RATE / rate)) * (rate / RATE)
        x = np.interp(t, np.arange(len(x)), x).astype(np.float32)
    return x


class Mic(MediaStreamTrack):
    """The caller's microphone: the script's samples in real time, 20 ms frames; the time each utterance ends is noted."""
    kind = "audio"

    def __init__(self, parts, t0):
        super().__init__()
        self.pcm = np.concatenate([p for p, _ in parts]).astype(np.float32)
        self.marks, at = [], 0
        for p, name in parts:
            at += len(p)
            if name:
                self.marks.append((name, at))           # sample index where this utterance ends
        self.pos, self.t0, self.started = 0, t0, None
        self.ended_at = {}                              # name -> clock seconds (from the call's start) its last sample was sent

    async def recv(self):
        if self.started is None:
            self.started = time.monotonic()
        due = self.started + self.pos / RATE
        delay = due - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        chunk = self.pcm[self.pos:self.pos + FRAME]
        if len(chunk) < FRAME:
            chunk = np.concatenate([chunk, np.zeros(FRAME - len(chunk), np.float32)])
        f = AudioFrame.from_ndarray((np.clip(chunk, -1, 1) * 32767).astype(np.int16).reshape(1, -1), format="s16", layout="mono")
        f.sample_rate, f.pts, f.time_base = RATE, self.pos, fractions.Fraction(1, RATE)
        self.pos += FRAME
        for name, end in self.marks:
            if name not in self.ended_at and self.pos >= end:
                self.ended_at[name] = time.monotonic() - self.t0
        return f


async def record(track, t0, out, onsets):
    """The line's voice: written to `out`, and the clock time of every 20 ms frame louder than SOUND_DB."""
    rs = AudioResampler(format="s16", layout="mono", rate=RATE)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        try:
            while True:
                frame = await track.recv()
                for f in rs.resample(frame):
                    x = f.to_ndarray().reshape(-1)
                    w.writeframes(x.astype(np.int16).tobytes())
                    rms = float(np.sqrt(np.mean((x.astype(np.float32) / 32768.0) ** 2))) if len(x) else 0.0
                    if rms > 0 and 20 * np.log10(rms) > SOUND_DB:
                        onsets.append(time.monotonic() - t0)
        except Exception:  # noqa: BLE001   (the track ends with the call)
            return


async def main(a):
    key = pathlib.Path(a.key_file).read_text().strip()
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    if a.loopback:
        import aioice.ice
        aioice.ice.get_host_addresses = lambda use_ipv4, use_ipv6: ["127.0.0.1"] if use_ipv4 else []
    parts = [(np.zeros(int(a.lead * RATE), np.float32), None)]
    for path in a.wav:
        parts.append((load_wav(path), pathlib.Path(path).name))
        parts.append((np.zeros(int(a.gap * RATE), np.float32), None))
    parts.append((np.zeros(int(a.tail * RATE), np.float32), None))
    t0 = time.monotonic()
    mic = Mic(parts, t0)
    # (loopback: no ICE server. aiortc's default is a public STUN server, which a 127.0.0.1-only offer cannot reach: its
    # gathering waits about 5 s for it and that wait was counted in answer_s)
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[])) if a.loopback else RTCPeerConnection()
    pc.addTrack(mic)
    dc = pc.createDataChannel("control")
    events, onsets, tasks, connected = [], [], [], asyncio.Event()
    ev_file = (out / "events.jsonl").open("w")

    @dc.on("message")
    def on_msg(m):
        if isinstance(m, str):
            try:
                j = json.loads(m)
            except ValueError:
                return
            row = {"t": round(time.monotonic() - t0, 3), **j}
            events.append(row)
            ev_file.write(json.dumps(row) + "\n"); ev_file.flush()

    @pc.on("track")
    def on_track(track):
        if track.kind == "audio":
            tasks.append(asyncio.create_task(record(track, t0, out / "voice.wav", onsets)))

    @pc.on("connectionstatechange")
    def on_state():
        if pc.connectionState == "connected":
            connected.set()

    await pc.setLocalDescription(await pc.createOffer())
    async with ClientSession() as http:
        r = await http.post(f"{a.leg}/offer", params={"k": key},
                            json={"sdp": pc.localDescription.sdp, "type": "offer", "ua": "tools/rtc_call.py"})
        if r.status != 200:
            raise SystemExit(f"offer refused: HTTP {r.status}: {(await r.text())[:200]}")
        ans = await r.json()
        t_answer = time.monotonic() - t0
        await pc.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type=ans["type"]))
        await asyncio.wait_for(connected.wait(), 20)
        t_connected = time.monotonic() - t0
        total = sum(len(p) for p, _ in parts) / RATE
        await asyncio.sleep(total + 1.0)
        if dc.readyState == "open":
            dc.send(json.dumps({"type": "call_end"}))
            await asyncio.sleep(1.0)
        await http.post(f"{a.leg}/hangup", params={"k": key, "leg": ans.get("leg", "")})
    await pc.close()
    for t in tasks:
        t.cancel()
    ev_file.close()

    says = [e for e in events if e.get("type") == "say"]

    def sound_after(t, end):
        """Seconds from the end of the caller's speech to the first sound of the voice at or after a `say` at clock time t."""
        x = next((o for o in onsets if o >= t - 0.05), None)
        return round(x - end, 3) if x is not None else None
    turns = []
    names = [pathlib.Path(p).name for p in a.wav]
    for i, name in enumerate(names):
        end = mic.ended_at.get(name)
        nxt = mic.ended_at.get(names[i + 1]) if i + 1 < len(names) else None
        if end is None:
            continue
        say = next((s for s in says if s["t"] > end and (nxt is None or s["t"] < nxt)), None)
        sound = next((t for t in onsets if t > end and (nxt is None or t < nxt)), None)
        turns.append({"utterance": name, "caller_speech_ended_s": round(end, 3),
                      "first_say_after_s": round(say["t"] - end, 3) if say else None,
                      "first_say_text": say.get("text") if say else None,
                      "first_voice_sound_after_s": round(sound - end, 3) if sound is not None else None,
                      "says": [{"after_s": round(s["t"] - end, 3), "sound_after_s": sound_after(s["t"], end),
                                "text": s.get("text")} for s in says if s["t"] > end and (nxt is None or s["t"] < nxt)]})
    print(json.dumps({"answer_s": round(t_answer, 3), "connected_s": round(t_connected, 3),
                      "voice_seconds": round(len(onsets) * FRAME / RATE, 2), "events": len(events),
                      "event_types": sorted({e.get("type") for e in events}), "turns": turns}, indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--leg", default="http://127.0.0.1:8821")
    p.add_argument("--key-file", required=True)
    p.add_argument("--wav", action="append", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--lead", type=float, default=8.0)
    p.add_argument("--gap", type=float, default=20.0)
    p.add_argument("--tail", type=float, default=25.0)
    p.add_argument("--loopback", action="store_true", help="offer loopback host candidates only (rtc.mode = loopback)")
    asyncio.run(main(p.parse_args()))
