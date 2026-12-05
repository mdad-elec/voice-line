import asyncio
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import aioice.ice
from aiortc import RTCConfiguration, RTCPeerConnection
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


stage = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(stage))

from voice_line import cue
from voice_line import rtc


def soft_tone(secs=2.6, rate=cue.RTC_CUE_RATE):
    """A quiet 220 Hz tone with a raised-cosine envelope, as 16-bit PCM at the channel's rate (a stand-in cue)."""
    t = np.arange(int(secs * rate)) / rate
    env = 0.5 - 0.5 * np.cos(2 * np.pi * t / secs)
    return (np.sin(2 * np.pi * 220 * t) * env * 0.03 * 32767).astype("<i2").tobytes()


class CueTest(unittest.IsolatedAsyncioTestCase):
    async def test_narration_preempts_the_cue_on_the_next_frame(self):
        events = []
        voice = rtc.Voice(SimpleNamespace(send=events.append))
        sample = np.full(48000, 300, dtype="<i2").tobytes()
        narration = np.full(960, 5000, dtype="<i2").tobytes()
        voice.push(cue.RTC_CUE_PID, 100001, True, 48000, sample)
        np.testing.assert_array_equal((await voice.recv()).to_ndarray(), 300)
        voice.push(10, 1, True, 48000, narration)
        np.testing.assert_array_equal((await voice.recv()).to_ndarray(), 5000)
        np.testing.assert_array_equal((await voice.recv()).to_ndarray(), 0)
        self.assertEqual([e["type"] for e in events], ["cue_frame", "sched", "playing", "played"])
        self.assertEqual(events[0], {"type": "cue_frame", "seq": 100001, "at_sample": 0,
                                     "offset": 0, "samples": 960})
        self.assertGreaterEqual(events[1]["at"], 20.0)

    async def test_stop_leaves_silence_and_cue_cannot_jump_queued_narration(self):
        events = []
        voice = rtc.Voice(SimpleNamespace(send=events.append))
        sample = np.full(48000, 300, dtype="<i2").tobytes()
        narration = np.full(960, 5000, dtype="<i2").tobytes()
        voice.push(cue.RTC_CUE_PID, 100001, True, 48000, sample)
        np.testing.assert_array_equal((await voice.recv()).to_ndarray(), 300)
        voice.stop_cue()
        np.testing.assert_array_equal((await voice.recv()).to_ndarray(), 0)
        voice.push(10, 1, True, 48000, narration)
        voice.push(cue.RTC_CUE_PID, 100002, True, 48000, sample)
        np.testing.assert_array_equal((await voice.recv()).to_ndarray(), 5000)
        np.testing.assert_array_equal((await voice.recv()).to_ndarray(), 0)
        self.assertEqual([e["pid"] for e in events if e["type"] == "sched"], [10])
        self.assertEqual(sum(e["type"] == "cue_frame" for e in events), 1)

    async def test_cue_and_narration_cross_one_real_webrtc_track(self):
        config = RTCConfiguration(iceServers=[])
        listener = RTCPeerConnection(config)
        received = []
        listener.on("track", received.append)
        listener.addTransceiver("audio", direction="recvonly")
        events = []
        ready = asyncio.Event()
        line_socket = None

        async def staged_line(request):
            nonlocal line_socket
            self.assertEqual(request.query.get("k"), "isolated-test")
            sock = web.WebSocketResponse()
            await sock.prepare(request)
            line_socket = sock
            start = await sock.receive_json()
            self.assertEqual(start["out"], cue.RTC_CUE_OUT)
            await sock.send_json({"type": "call", "state": "on"})
            await sock.send_bytes(packet(cue.RTC_CUE_PID, soft_tone()))
            async for message in sock:
                if message.type == web.WSMsgType.TEXT:
                    event = json.loads(message.data)
                    events.append(event)
                    if event["type"] == "cue_frame":
                        ready.set()
            return sock

        def packet(pid, pcm):
            return struct.pack("<IIII", rtc.CHUNK_MAGIC, pid, 0x80000001, 48000) + pcm

        async def hear_tone(hz):
            async with asyncio.timeout(5):
                track = received[0]
                while True:
                    frame = await track.recv()
                    pcm = frame.to_ndarray().reshape(-1, 2).mean(axis=1)
                    if np.max(np.abs(pcm)) < 150:
                        continue
                    freq = np.fft.rfftfreq(len(pcm), 1 / 48000)
                    peak_hz = freq[np.argmax(np.abs(np.fft.rfft(pcm)))]
                    if abs(peak_hz - hz) < 70:
                        return

        def tone(hz, frames):
            samples = np.arange(960 * frames)
            return (7000 * np.sin(2 * np.pi * hz * samples / 48000)).astype("<i2").tobytes()

        line_app = web.Application()
        line_app.router.add_get("/ws", staged_line)
        with tempfile.TemporaryDirectory() as temp:
            token = Path(temp) / ".token"
            token.write_text("isolated-test")
            async with TestServer(line_app, host="127.0.0.1") as line:
                stage_config = (lambda: True, token, line.port, 0)
                async with TestClient(TestServer(rtc.make_app(stage_config), host="127.0.0.1")) as client:
                    try:
                        with patch.object(aioice.ice, "get_host_addresses", return_value=["127.0.0.1"]):
                            await listener.setLocalDescription(await listener.createOffer())
                            response = await client.post("/rtc/offer?k=isolated-test", json={
                                "sdp": listener.localDescription.sdp, "type": "offer"})
                            self.assertEqual(response.status, 200, await response.text())
                            answer = await response.json()
                            await listener.setRemoteDescription(rtc.RTCSessionDescription(
                                sdp=answer["sdp"], type=answer["type"]))
                        self.assertEqual(len(received), 1)
                        async with asyncio.timeout(5):
                            for _ in range(45):
                                frame = await received[0].recv()
                                if np.sqrt(np.mean(frame.to_ndarray().astype(float) ** 2)) > 22:
                                    break
                            else:
                                self.fail("the real breath did not survive Opus on the negotiated track")
                            await ready.wait()
                        await line_socket.send_json({"type": "say", "pid": 10, "text": "marker"})
                        await line_socket.send_bytes(packet(10, tone(1200, 15)))
                        await hear_tone(1200)
                        self.assertEqual(len(received), 1)
                        print(json.dumps({"route": "staged HTTP offer and WebSocket bridge", "audio_tracks": len(received),
                                          "decoded": ["breath", "narration_marker"], "line_cue_acks": len([
                                              e for e in events if e["type"] == "cue_frame"])}))
                    finally:
                        await asyncio.gather(listener.close(), *(leg.close() for leg in list(rtc.LEGS.values())))


if __name__ == "__main__":
    unittest.main()
