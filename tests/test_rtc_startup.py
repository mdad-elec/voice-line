"""Hermetic RTC call startup regressions: no relay, live line or real key."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_line import rtc


class FakeLine:
    def __init__(self, delay, state):
        self.delay, self.state = delay, state
        self.sent = []
        self.closed = asyncio.Event()
        self.awaited = False

    async def send(self, value):
        self.sent.append(json.loads(value))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.awaited:
            self.awaited = True
            await asyncio.sleep(self.delay)
            return json.dumps({"type": "call", "state": self.state, "call": "synthetic-call", "generation": 1})
        await self.closed.wait()
        raise StopAsyncIteration

    async def close(self):
        self.closed.set()


class StartupTest(unittest.IsolatedAsyncioTestCase):
    async def test_slow_audio_startup_exceeding_old_five_second_budget_is_accepted(self):
        # The recorded failure was ~5.94 seconds of VAD model initialization.
        # This synthetic line takes five seconds plus a margin under the new
        # bounded window; the old implementation would have returned 504.
        line = FakeLine(5.1, "on")
        leg = rtc.Leg(lambda: True, Path("unused"), 18798)
        with patch.object(rtc, "read_token", return_value="synthetic"), \
             patch.object(rtc.websockets, "connect", new=AsyncMock(return_value=line)):
            try:
                await leg.open_line()
                self.assertEqual(leg.call_identity, {"call": "synthetic-call", "generation": 1})
                self.assertFalse(leg.ended)
                self.assertEqual(line.sent[0]["type"], "call_start")
            finally:
                await leg.close()
        self.assertTrue(line.closed.is_set())
        self.assertTrue(all(task.done() for task in leg.tasks))

    async def test_timeout_returns_explicit_504_and_leg_cleanup(self):
        line = FakeLine(1, "on")
        leg = rtc.Leg(lambda: True, Path("unused"), 18798)
        with patch.object(rtc, "read_token", return_value="synthetic"), \
             patch.object(rtc.websockets, "connect", new=AsyncMock(return_value=line)), \
             patch.object(rtc, "LINE_START_TIMEOUT_S", 0.01):
            try:
                with self.assertRaises(web.HTTPGatewayTimeout) as caught:
                    await leg.open_line()
                self.assertIn("confirm call startup in time", caught.exception.text)
                self.assertIsNone(leg.call_identity)
            finally:
                await leg.close()
        self.assertTrue(leg.ended)
        self.assertTrue(line.closed.is_set())
        self.assertTrue(all(task.done() for task in leg.tasks))
        self.assertEqual(sum(event["type"] == "call_end" for event in line.sent), 1)

    async def test_offer_keeps_startup_error_even_if_cleanup_fails(self):
        # Exercise the handler's failure path with a synthetic peer; no ICE
        # or real socket starts. A cleanup failure must not leak a live leg.
        class FakePeer:
            def on(self, _event):
                return lambda handler: handler

        request = SimpleNamespace(
            json=AsyncMock(return_value={"type": "offer", "sdp": "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 96\r\n"
                "a=candidate:1 1 UDP 1 127.0.0.1 5000 typ host\r\n"}),
            app={rtc.STAGED: (lambda: True, Path("unused"), 18798, 18790)},
        )
        leg = SimpleNamespace(open_line=AsyncMock(side_effect=web.HTTPGatewayTimeout(text="synthetic startup timeout")),
                              close=AsyncMock(side_effect=RuntimeError("synthetic cleanup failure")))
        with patch.object(rtc, "LIVE", False), patch.object(rtc, "RTCPeerConnection", return_value=FakePeer()), \
             patch.object(rtc, "Leg", return_value=leg), patch.dict(rtc.LEGS, {}, clear=True):
            with self.assertRaises(web.HTTPGatewayTimeout) as caught:
                await rtc.offer(request)
            self.assertEqual(caught.exception.text, "synthetic startup timeout")
            self.assertEqual(rtc.LEGS, {})
            leg.close.assert_awaited_once()

    async def test_live_offer_without_candidates_is_refused_at_once(self):
        # 2026-12-10: a phone page open ~7 h offered no ICE candidates; the leg started the line and waited 20 s for a
        # path that could never form. Now it refuses at once with a reason the page shows, and starts nothing.
        request = SimpleNamespace(
            json=AsyncMock(return_value={"type": "offer", "sdp": "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 96\r\n"
                                                                   "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"}),
            app={rtc.STAGED: (lambda: True, Path("unused"), 18798, 18790)}, headers={}, query={},
        )
        peer, leg = Mock(), Mock()
        with patch.object(rtc, "LIVE", True), patch.object(rtc, "RTCPeerConnection", peer), \
             patch.object(rtc, "Leg", leg), patch.dict(rtc.LEGS, {}, clear=True):
            res = await rtc.offer(request)
            self.assertEqual(res.status, 422)
            self.assertEqual(json.loads(res.text)["error"], "no-candidates")
            self.assertEqual(rtc.LEGS, {})
        peer.assert_not_called()
        leg.assert_not_called()
        self.assertEqual(rtc.offer_candidates("a=candidate:1 1 UDP 1 192.0.2.1 5000 typ host\r\na=candidate:2 1 UDP 1 "
                                              "192.0.2.2 5001 typ host\r\n"), 2)

    async def test_ice_restart_without_candidates_is_refused(self):
        # 2026-12-10 14:11: a reconnect (ICE restart) offered no candidates; it could never be answered usefully.
        pc = Mock()
        pc.setRemoteDescription = AsyncMock()
        request = SimpleNamespace(
            json=AsyncMock(return_value={"type": "offer", "sdp": "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 96\r\n"}),
            app={rtc.STAGED: (lambda: True, Path("unused"), 18798, 18790)}, headers={}, query={"leg": "L1"},
        )
        with patch.dict(rtc.LEGS, {"L1": SimpleNamespace(ended=False, pc=pc)}, clear=True):
            res = await rtc.offer(request)
        self.assertEqual(res.status, 422)
        pc.setRemoteDescription.assert_not_called()

    async def test_explicit_refusal_does_not_wait_for_deadline(self):
        line = FakeLine(0, "refused")
        leg = rtc.Leg(lambda: True, Path("unused"), 18798)
        with patch.object(rtc, "read_token", return_value="synthetic"), \
             patch.object(rtc.websockets, "connect", new=AsyncMock(return_value=line)):
            try:
                with self.assertRaises(web.HTTPServiceUnavailable):
                    await leg.open_line()
                self.assertIsNone(leg.call_identity)
            finally:
                await leg.close()
