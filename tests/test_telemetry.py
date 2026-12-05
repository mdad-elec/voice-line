"""The call's numbers (design rule: latency, usage and response time are shown on the screen): every number is a
measurement taken on the line, at the point named, never estimated in the page.
  A one turn's parts: the caller's speech end -> the caller's words final (heard) -> sent to the talker (waited) -> its first sentence (thinking)
    -> the first sound out (speaking); total = speech end -> first sound
  B usage per turn and per call (input / cached / output as the fork reports it) and the count of updates sent to the talker
  C pick-up: call start -> the talker ready, -> its first sound
  D the call leg's network (round trip, loss, jitter) from the WebRTC leg's own RTCP statistics
  E the line: the same points measured through line.Line with the stand-in fork, the timing line in the call transcript
Run: python3 -m unittest discover -s tests -p 'test_telemetry.py'"""
import json
import pathlib
import sys
import tempfile
import time
import types
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from voice_line import telemetry as T  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402

CLAUDE_USAGE = {"input_tokens": 12, "cache_creation_input_tokens": 300, "cache_read_input_tokens": 48100, "output_tokens": 85}


def one_turn(tm, t0=100.0, ago=0.4, wait_s=0.0, first_text=4.6, sentence=5.1, sound=5.7, turn=3, pid=7, usage=CLAUDE_USAGE):
    tm.heard(t0, ago)
    tm.words_in(t0)
    tm.sent(turn, "caller", t0 + wait_s)
    tm.first_text(turn, t0 + wait_s + first_text)
    tm.sentence(turn, t0 + wait_s + sentence)
    tm.say(pid, turn)
    tm.playing(pid, t0 + wait_s + sound)
    tm.usage(turn, usage)
    tm.turn_end(turn, "success", t0 + wait_s + sound + 1.0)


class A_turn_parts(unittest.TestCase):
    def setUp(self):
        self.all = []
        self.tm = T.Telemetry(on_line=self.all.append)
        self.tm.call_start(90.0)

    @property
    def lines(self):
        return [x for x in self.all if not x.startswith("pick-up")]      # (the call's first sound also writes the pick-up line)

    def test_heard_thinking_speaking_total(self):
        one_turn(self.tm)
        last = self.tm.snapshot()["turn"]
        self.assertEqual((last["heard_s"], last["waited_s"], last["thinking_s"], last["first_token_s"], last["speaking_s"], last["total_s"]),
                         (0.4, 0.0, 5.1, 4.6, 0.6, 6.1))
        self.assertEqual(len(self.lines), 1)
        self.assertTrue(self.lines[0].startswith("heard 0.4 s · thinking 5.1 s (first token 4.6 s) · speaking 0.6 s · total 6.1 s"),
                        self.lines[0])

    def test_waiting_behind_an_update_turn_is_its_own_part(self):
        one_turn(self.tm, wait_s=2.5)
        last = self.tm.snapshot()["turn"]
        self.assertEqual((last["waited_s"], last["thinking_s"], last["total_s"]), (2.5, 5.1, 8.6))
        self.assertIn("waited 2.5 s", self.lines[0])

    def test_the_line_is_written_once_the_first_sound_is_out_even_when_the_turn_ended_before(self):
        tm = self.tm
        tm.heard(100.0, 0.5)
        tm.words_in(100.0)
        tm.sent(4, "caller", 100.0)
        tm.sentence(4, 103.0)
        tm.say(9, 4)
        tm.turn_end(4, "success", 103.1)            # (short reply: the result comes before the voice sounds)
        self.assertEqual(self.lines, [])
        tm.playing(9, 103.6)
        self.assertEqual(len(self.lines), 1)
        self.assertIn("total 4.1 s", self.lines[0])

    def test_a_silent_reply_is_written_as_such(self):
        tm = self.tm
        tm.heard(100.0, 0.5)
        tm.words_in(100.0)
        tm.sent(4, "caller", 100.0)
        tm.turn_end(4, "success", 104.0)
        self.assertEqual(len(self.lines), 1)
        self.assertIn("no reply sounded (I said nothing; turn ended after 4.0 s)", self.lines[0])

    def test_callers_next_words_before_any_sound_close_the_earlier_turn(self):
        tm = self.tm
        tm.heard(100.0, 0.5)
        tm.words_in(100.0)
        tm.sent(4, "caller", 100.0)
        tm.heard(106.0, 0.5)
        tm.words_in(106.0)
        self.assertEqual(len(self.lines), 1)
        self.assertIn("no reply sounded (the caller's next words came first)", self.lines[0])

    def test_typed_words_have_no_hearing_part(self):
        tm = self.tm
        tm.heard(100.0, 0.0, typed=True)
        tm.words_in(100.0)
        tm.sent(4, "caller", 100.0)
        tm.sentence(4, 101.0)
        tm.say(1, 4)
        tm.playing(1, 101.5)
        tm.turn_end(4, "success", 102)
        self.assertTrue(self.lines[0].startswith("typed · thinking 1.0 s"), self.lines[0])
        self.assertIsNone(tm.snapshot()["turn"]["heard_s"])

    def test_call_end_closes_what_is_open(self):
        tm = self.tm
        tm.heard(100.0, 0.5)
        tm.words_in(100.0)
        tm.sent(4, "caller", 100.0)
        tm.call_end(101.0)
        self.assertIn("no reply sounded (the call ended)", self.lines[-1])


class B_usage(unittest.TestCase):
    def test_claude_usage_input_is_all_prompt_tokens_and_cached_is_the_cache_read(self):
        self.assertEqual(T.norm_usage(CLAUDE_USAGE), {"input": 48412, "cached": 48100, "output": 85})

    def test_codex_usage(self):
        self.assertEqual(T.norm_usage({"input_tokens": 9000, "cached_input_tokens": 8000, "output_tokens": 40}),
                         {"input": 9000, "cached": 8000, "output": 40})

    def test_turn_and_call_totals_and_updates_counted(self):
        tm = T.Telemetry()
        tm.call_start(0.0)
        tm.sent(1, "pickup", 0.1)
        tm.usage(1, {"input_tokens": 1000, "output_tokens": 10})
        tm.turn_end(1, "success", 3.0)
        tm.sent(2, "update", 4.0)
        tm.update_entries(3)
        tm.usage(2, {"input_tokens": 2000, "output_tokens": 2})
        tm.turn_end(2, "success", 5.0)
        one_turn(tm, t0=10.0, turn=3)
        s = tm.snapshot()
        self.assertEqual(s["usage"]["turn"], {"input": 48412, "cached": 48100, "output": 85})
        self.assertEqual(s["usage"]["call"], {"input": 51412, "cached": 48100, "output": 97})
        self.assertEqual((s["updates"], s["update_entries"]), (1, 3))


class C_pickup(unittest.TestCase):
    def test_ready_and_first_sound_from_call_start(self):
        lines = []
        tm = T.Telemetry(on_line=lines.append)
        tm.call_start(50.0)
        tm.ready(52.3)
        tm.ready(53.0)                              # (first only)
        tm.sent(1, "pickup", 50.0)
        tm.sentence(1, 55.5)
        tm.say(1, 1)
        tm.playing(1, 56.8)
        p = tm.snapshot()["pickup"]
        self.assertEqual((p["ready_s"], p["first_sound_s"]), (2.3, 6.8))
        self.assertIn("pick-up · talker ready 2.3 s · first sound 6.8 s", lines)


class FakeStat(types.SimpleNamespace):
    pass


class D_network(unittest.TestCase):
    @staticmethod
    def stats(self=None, rtt=0.084, lost_in=0, recv_in=500, jit_in=144, frac_out=0, lost_out=0, jit_out=240):
        return [FakeStat(type="inbound-rtp", kind="audio", packetsLost=lost_in, packetsReceived=recv_in, jitter=jit_in),
                FakeStat(type="remote-inbound-rtp", kind="audio", roundTripTime=rtt, fractionLost=frac_out, packetsLost=lost_out,
                         jitter=jit_out),
                FakeStat(type="transport", kind=None)]

    def test_round_trip_loss_and_jitter_from_the_legs_rtcp(self):
        r, keep = T.net_reading(self.stats(), None)
        self.assertEqual(r["rtt_ms"], 84)
        self.assertEqual(r["jitter_in_ms"], 3.0)       # 144 RTP units at 48 kHz
        self.assertEqual(r["jitter_out_ms"], 5.0)
        self.assertEqual(r["loss_in_pct"], 0.0)
        self.assertEqual(r["loss_out_pct"], 0.0)

    def test_loss_is_over_the_last_interval(self):
        _, keep = T.net_reading(self.stats(lost_in=0, recv_in=500), None)
        r, _ = T.net_reading(self.stats(lost_in=5, recv_in=595, frac_out=64), keep)
        self.assertEqual(r["loss_in_pct"], 5.0)           # 5 lost of 100 sent in the interval
        self.assertEqual(r["loss_out_pct"], 25.0)         # RTCP fraction 64/256

    def test_no_report_yet_gives_none_not_zero(self):
        r, _ = T.net_reading([FakeStat(type="inbound-rtp", kind="audio", packetsLost=0, packetsReceived=0, jitter=0)], None)
        self.assertIsNone(r["rtt_ms"])
        self.assertIsNone(r["loss_out_pct"])

    def test_the_line_keeps_only_numbers_it_knows(self):
        tm = T.Telemetry()
        tm.call_start(0.0)
        tm.net({"type": "net", "rtt_ms": 84, "loss_in_pct": 0.5, "path": "relay", "evil": "<b>", "jitter_in_ms": "x"})
        self.assertEqual(tm.snapshot()["net"], {"rtt_ms": 84, "loss_in_pct": 0.5, "path": "relay", "jitter_in_ms": None})


class E_line(unittest.TestCase):
    def test_the_line_measures_a_turn_with_the_stand_in_fork_and_writes_the_timing_line(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            door = doors.FileDoor(d / "door")
            line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), door, records.Follower(door.record),
                               talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=d / "calls"))
            mouth = Mouth()
            mouth.line, line.mouth = line, mouth
            line.boot()
            line.feed(C.CallStart("c1"))
            self.assertTrue(wait(lambda: (line.pump(), line.poll(), line.telemetry.snapshot()["pickup"]["first_sound_s"])[2] is not None))
            line.feed(C.CallerTurnEnd("hello, what is going on", evidence={"lexical_uncertain": False, "voice_ended_ago": 0.7}))
            self.assertTrue(wait(lambda: (line.pump(), mouth.said[-2:])[1] == ["I heard you.", "Here is my answer."]), mouth.said)
            self.assertTrue(wait(lambda: (line.pump(), "timing: heard" in next(d.glob("calls/*.txt")).read_text())[1]))
            s = line.telemetry.snapshot()
            self.assertEqual(s["turn"]["heard_s"], 0.7)
            for k in ("thinking_s", "first_token_s", "speaking_s", "total_s"):
                self.assertIsNotNone(s["turn"][k], k)
            self.assertGreaterEqual(s["turn"]["total_s"], 0.7)
            self.assertIsNotNone(s["pickup"]["ready_s"])
            self.assertGreater(s["usage"]["turn"]["input"], 0)          # (the stand-in reports usage from the text it got)
            self.assertGreater(s["usage"]["call"]["input"], s["usage"]["turn"]["input"])
            line.feed(C.CallEnd("the caller hung up"))
            text = next(d.glob("calls/*.txt")).read_text()
            timing = [ln for ln in text.splitlines() if "  timing: heard" in ln]
            self.assertEqual(len(timing), 1, text)
            self.assertRegex(timing[0], r"timing: heard 0\.7 s · (waited \d+\.\d s · )?thinking \d+\.\d s( \(first token \d+\.\d s\))? · speaking \d+\.\d s · "
                                        r"total \d+\.\d s · first tool before first word: no · tokens \d+ in, \d+ cached, \d+ out")
            self.assertIn("timing: pick-up · talker ready", text)

    def test_updates_sent_to_the_talker_are_counted(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            door = doors.FileDoor(d / "door")
            line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), door, records.Follower(door.record),
                               talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=d / "calls"))
            mouth = Mouth()
            mouth.line, line.mouth = line, mouth
            line.boot()
            line.feed(C.CallStart("c1"))
            settled = lambda: (line.pump(), line.poll(), not line.fork.in_turn and line.from_fork.empty() and not line.updates)[2]  # noqa: E731
            time.sleep(1.2)                         # (the start marker's answer arrives as an update first)
            self.assertTrue(wait(settled))
            s0 = line.telemetry.snapshot()
            with open(door.record(), "a") as f:
                f.write(json.dumps({"type": "assistant", "timestamp": "2026-11-29T07:00:00.000Z",
                                    "message": {"content": [{"type": "text", "text": "the tests passed"}]}}) + "\n")
            self.assertTrue(wait(lambda: (line.pump(), line.poll(), line.telemetry.snapshot()["updates"])[2] == s0["updates"] + 1))
            self.assertEqual(line.telemetry.snapshot()["update_entries"], s0["update_entries"] + 1)
            line.feed(C.CallEnd("the caller hung up"))


class F_fork_first_text(unittest.TestCase):
    def test_on_text_fires_once_per_turn_at_the_first_text(self):
        firsts, ends = [], []
        t = claude.ForkTalker(FAKE, on_sentence=lambda s: None, on_turn_end=ends.append, on_text=lambda: firsts.append(time.monotonic()))
        t.start()
        try:
            t.send("hello there")
            self.assertTrue(wait(lambda: ends))
            t.send("hello again")
            self.assertTrue(wait(lambda: len(ends) == 2))
            self.assertEqual(len(firsts), 2)
        finally:
            t.stop()


try:
    import fastapi  # noqa: F401
    HAVE_SERVER = True
except ImportError:
    HAVE_SERVER = False


@unittest.skipUnless(HAVE_SERVER, "the server's packages (run with the lab's venv python)")
class G_server(unittest.TestCase):
    def test_the_numbers_go_to_every_page_only_when_changed_and_at_most_once_a_second(self):
        from voice_line import server
        posted = []
        page = types.SimpleNamespace(post=posted.append)
        tm = T.Telemetry()
        srv = types.SimpleNamespace(line=types.SimpleNamespace(telemetry=tm), pages=[page], numbers_sent=0, numbers_at=0.0)
        numbers = lambda now: server.Server.numbers(srv, now)  # noqa: E731
        tm.call_start(0.0)
        self.assertTrue(numbers(10.0))
        self.assertEqual(posted[-1]["type"], "telemetry")
        tm.net({"rtt_ms": 80})
        self.assertFalse(numbers(10.5))             # (changed, but within the second)
        self.assertTrue(numbers(11.0))
        self.assertEqual(posted[-1]["net"]["rtt_ms"], 80)
        self.assertFalse(numbers(15.0))             # (nothing changed)
        self.assertEqual(len(posted), 2)


try:
    import aiortc  # noqa: F401
    HAVE_LEG = True
except ImportError:
    HAVE_LEG = False


@unittest.skipUnless(HAVE_LEG, "the leg's packages (run with the lab's venv python)")
class H_leg(unittest.TestCase):
    def test_the_leg_sends_its_rtcp_reading_to_the_line(self):
        import asyncio
        from voice_line import rtc as LEG
        sent = []

        class PC:
            connectionState = "connected"

            async def getStats(self):
                return {s.type: s for s in D_network.stats(None)}

        async def run():
            leg = LEG.Leg.__new__(LEG.Leg)
            leg.ended, leg.pc, leg.authorized, leg.send = False, PC(), (lambda: True), sent.append
            old, LEG.NET_S = LEG.NET_S, 0.01
            try:
                task = asyncio.ensure_future(leg._net())
                for _ in range(100):
                    await asyncio.sleep(0.01)
                    if len(sent) >= 2:
                        break
                leg.ended = True
                await asyncio.wait_for(task, 1)
            finally:
                LEG.NET_S = old
        asyncio.run(run())
        self.assertGreaterEqual(len(sent), 2)
        self.assertEqual((sent[0]["type"], sent[0]["rtt_ms"], sent[0]["jitter_out_ms"]), ("net", 84, 5.0))


if __name__ == "__main__":
    unittest.main()
