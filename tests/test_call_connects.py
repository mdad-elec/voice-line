"""A call whose sound never connects: the line must not keep it, and no copy is made for it.
  1 the leg tells the line its media is pending at call start, and connected when the peer connects
  2 a leg whose peer does not connect within CONNECT_S ends itself, and with it the line's call
  3 the page's hang-up reaches the leg without the data channel (it never opens when the peer never connects)
  4 the line makes no call record, no marker and no copy until the media is connected; a call that ends first leaves none
Run: python -m unittest discover -s tests -p 'test_call_connects.py'"""
import asyncio
import json
import os
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402

try:
    from voice_line import rtc
except ImportError:                                 # (the leg's packages: run with the lab's venv python)
    rtc = None


class FakeLine:
    def __init__(self):
        self.sent, self.closed = [], asyncio.Event()

    async def send(self, value):
        self.sent.append(json.loads(value))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not getattr(self, "_answered", False):
            self._answered = True
            return json.dumps({"type": "call", "state": "on", "call": "c1", "generation": 1})
        await self.closed.wait()
        raise StopAsyncIteration

    async def close(self):
        self.closed.set()


@unittest.skipIf(rtc is None, "the leg's packages")
class Leg(unittest.IsolatedAsyncioTestCase):
    async def open(self):
        line = FakeLine()
        leg = rtc.Leg(lambda: True, pathlib.Path("unused"), 18798)
        leg.pc = SimpleNamespace(connectionState="connecting", close=AsyncMock())
        with patch.object(rtc, "read_token", return_value="synthetic"), \
             patch.object(rtc.websockets, "connect", new=AsyncMock(return_value=line)):
            await leg.open_line()
        return leg, line

    async def test_call_start_says_the_media_is_pending_and_connected_follows(self):
        leg, line = await self.open()
        try:
            self.assertEqual(line.sent[0]["type"], "call_start")
            self.assertEqual(line.sent[0]["media"], "pending")
            leg.pc.connectionState = "connected"
            await leg.on_connection_state("connected")
            await asyncio.sleep(0.05)
            self.assertIn({"type": "media", "state": "connected"}, line.sent)
        finally:
            await leg.close()

    async def test_a_peer_that_never_connects_ends_the_leg_and_the_lines_call(self):
        leg, line = await self.open()
        with patch.object(rtc, "CONNECT_S", 0.05):
            await asyncio.wait_for(leg.connect_deadline(), 2)
        self.assertTrue(leg.ended)
        self.assertEqual(sum(e["type"] == "call_end" for e in line.sent), 1)
        self.assertNotIn({"type": "media", "state": "connected"}, line.sent)

    async def test_the_deadline_as_one_of_the_legs_own_tasks_ends_cleanly(self):
        leg, line = await self.open()
        with patch.object(rtc, "CONNECT_S", 0.05):
            task = asyncio.create_task(leg.connect_deadline())
            leg.tasks.append(task)                  # (as the offer handler runs it: close() must not await its own task)
            await asyncio.wait_for(asyncio.shield(task), 2)
        self.assertTrue(leg.ended)
        self.assertTrue(task.done() and not task.cancelled())

    async def test_a_connected_peer_is_left_alone_by_the_deadline(self):
        leg, line = await self.open()
        try:
            leg.pc.connectionState = "connected"
            await leg.on_connection_state("connected")
            with patch.object(rtc, "CONNECT_S", 0.05):
                await asyncio.wait_for(leg.connect_deadline(), 2)
            self.assertFalse(leg.ended)
        finally:
            await leg.close()

    async def test_the_page_hang_up_reaches_the_leg_without_the_data_channel(self):
        leg, line = await self.open()
        with patch.dict(rtc.LEGS, {"123": leg}, clear=True):
            r = await rtc.hangup(SimpleNamespace(query={"leg": "123"}))
            self.assertEqual(r.status, 200)
            self.assertTrue(leg.ended)
            self.assertEqual(sum(e["type"] == "call_end" for e in line.sent), 1)
            self.assertEqual((await rtc.hangup(SimpleNamespace(query={"leg": "nope"}))).status, 404)

    def test_the_hang_up_route_exists_behind_the_key(self):
        app = rtc.make_app((lambda: True, pathlib.Path("unused"), 18798, 18790))
        paths = {r.resource.canonical for r in app.router.routes()}
        self.assertTrue({"/hangup", "/rtc/hangup"} <= paths, paths)


class LineWaitsForMedia(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.log = self.d / "fork-in.jsonl"
        os.environ["FAKE_FORK_LOG"] = str(self.log)
        self.door = doors.FileDoor(self.d / "door")
        self.line = runtime.Line(runtime.Transcript(self.d / "thread.jsonl"), self.door, records.Follower(self.door.record),
                                talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=self.d / "calls"))
        self.m = Mouth()
        self.m.line, self.line.mouth = self.line, self.m
        self.line.boot()

    def tearDown(self):
        if self.line.core.call:
            self.line.feed(C.CallEnd("test over"))
        os.environ.pop("FAKE_FORK_LOG", None)
        self.tmp.cleanup()

    def test_a_call_whose_media_never_connects_makes_no_copy_no_record_and_no_marker(self):
        self.line.feed(C.CallStart("c1"), media_pending=True)
        self.assertIsNone(self.line.fork)
        self.assertIsNone(self.line.call_rec)
        self.line.feed(C.CallEnd("no path reached the phone"))
        self.assertFalse(self.log.exists(), "no copy was made")
        self.assertEqual(list(self.d.glob("calls/*.txt")), [])
        self.assertEqual([p for p in self.door.posted() if "my phone call" in p], [])
        self.assertIsNone(self.line.core.call, "the line is free for the next call")

    def test_the_copy_starts_when_the_media_connects(self):
        self.line.feed(C.CallStart("c1"), media_pending=True)
        self.line.media_connected()
        self.assertIsNotNone(self.line.fork)
        self.assertTrue(wait(lambda: (self.line.pump(), self.m.said)[1] == ["Hello.", "Here is what is new."]), self.m.said)
        self.assertTrue(self.door.posted()[0].startswith("[my phone call c1 · started ·"))

    def test_a_page_call_without_a_leg_starts_at_once_as_before(self):
        self.line.feed(C.CallStart("c1"))
        self.assertIsNotNone(self.line.fork)


if __name__ == "__main__":
    unittest.main()
