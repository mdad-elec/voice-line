"""Approvals answered on a call (voice_line/approvals.py, wired in line.py): the caller says yes to something waiting on them on
their platform. Each test breaks when its rule is removed:

- the read-back the caller hears is the platform's own text, spoken by the line verbatim, never the talker's words;
- nothing is sent before the read-back played to its end, and only the caller's next words whose voice began after it count;
- typed words, a reading the ears disagreed on, a "yes but", and words begun during the read-back send nothing;
- the answer is the one route's body (word yes, the version read, the call, the thread, the read-back, the words as heard);
- whatever the platform answers reaches the talker as a call note, with the caller's words;
- the caller's bearer goes only into the Authorization header: never into a log, the call record or the talker.
Run: python3 -m unittest tests.test_approvals"""
import io
import json
import pathlib
import sys
import tempfile
import unittest
import urllib.error

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line import approvals as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import line as L  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.orchestra import talker as TK  # noqa: E402
from voice_line.providers import claude as PC  # noqa: E402

BEARER = "tsa_the_callers_own_bearer_never_logged_0123456789"
DECISION = "0193b2c4-1111-7222-8333-944445555666"
READ_BACK = 'Approve create_invoice: amount = 1200; customer = "Acme"'
THREAD = "0193b2c4-aaaa-7bbb-8ccc-9ddddeeeefff"
CALL = "0193b2c4-cccc-7ccc-8ccc-9cccccccccc1"


class FakePlatform:
    """The platform's routes as the line uses them, recording every request."""

    def __init__(self, answer=(200, {"status": "approved", "count": "2 of 2"})):
        self.asked, self.answers, self.version, self.answer_with = [], [], 7, answer
        self.status = "awaiting_approval"

    def waiting(self):
        self.asked.append("waiting")
        return [{"decision": DECISION, "kind": "configured", "summary": "Create the March invoice"}]

    def decision(self, decision):
        self.asked.append(("decision", decision))
        return {"decision_id": decision, "status": self.status, "version": self.version, "read_back": READ_BACK}

    def start_call(self, thread):
        self.asked.append(("start_call", thread))
        return CALL

    def close_call(self, call):
        self.asked.append(("close_call", call))

    def answer(self, decision, version, call, thread, read_back, words):
        self.answers.append({"decision": decision, "version": version, "call": call, "thread": thread, "read_back": read_back,
                             "words": words})
        return self.answer_with


class StubFork:
    queues_mid_turn = True

    def __init__(self, on_sentence, on_end, on_tag):
        self.on_sentence, self.on_end, self.on_tag = on_sentence, on_end, on_tag
        self.alive = self.in_turn = False
        self.sent = []

    def start(self):
        self.alive = True

    def stop(self):
        self.alive = self.in_turn = False

    def send(self, text):
        self.sent.append(text)
        self.in_turn = True

    def interrupt(self):
        pass

    def finish(self, *sentences, tags=()):
        for s in sentences:
            self.on_sentence(s)
        for t in tags:
            self.on_tag(t)
        self.in_turn = False
        self.on_end("success")


class Mouth:
    """Plays every sentence whole at once, except a read-back when told to hold it (never reported played)."""

    def __init__(self, line):
        self.line, self.said, self.hold_read_back, self.held = line, [], False, []

    def say(self, e):
        self.said.append(e.text)
        if self.hold_read_back and e.text.startswith("So: "):
            self.held.append(e.pid)
            return
        self.line.feed(C.PiecePlaying(e.pid))
        self.line.feed(C.PiecePlayed(e.pid))

    def close(self, turn): pass
    def cut(self): pass
    def pause(self): pass
    def resume(self): pass
    def duck(self, on): pass


class OnALine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.platform, self.logged, self.forks, self.now = FakePlatform(), [], [], [1000.0]

        def make(call, sentence, end, log, tool, usage, tag):
            f = StubFork(sentence, end, tag)
            self.forks.append(f)
            return f
        door = TK.NoDoor()
        cfg = PC.TalkerConfig(command=None, make=make, calls_dir=d / "calls", turn_rule=TK.TURN_RULE,
                              pickup=lambda call: f"(call note: pickup {call})", update_head=TK.UPDATE_HEAD, update_rule=TK.UPDATE_RULE)
        self.approvals = A.Approvals(self.platform, THREAD, log=self.logged.append, clock=lambda: self.now[0], poll_s=0)
        self.line = L.Line(L.Transcript(d / "thread.jsonl"), door, records.Follower(door.record), clock=lambda: self.now[0],
                           talker=cfg, log=self.logged.append, approvals=self.approvals)
        self.mouth = Mouth(self.line)
        self.line.mouth = self.mouth
        self.line.boot()
        self.line.feed(C.CallStart("c1"))
        self.fork = self.forks[-1]
        self.fork.finish("Hello.")
        self.line.pump()

    def tearDown(self):
        self.tmp.cleanup()

    def later(self, s=3.0):
        self.now[0] += s
        self.line.pump()

    def says(self, words, typed=False, unsure_with=None, voice=True):
        """The caller speaks (their voice starting now, unless `voice` is False: the words began earlier) and is heard."""
        self.later(0.5)
        if typed:
            self.line.feed(C.Typed(words))
        else:
            if voice:
                self.line.feed(C.CallerVoiceOn())
            ev = {"lexical_uncertain": unsure_with is not None}
            self.line.feed(C.CallerTurnEnd(words, other=unsure_with or "", evidence=ev))
        self.later()

    def read_back_asked(self):
        """The caller asks for it; the talker names the item and nothing else."""
        self.says("approve the March invoice")
        self.fork.finish("Let me read that back.", tags=[f"approve: {DECISION}"])
        self.later()

    def test_the_call_is_recorded_as_the_callers_and_the_talker_is_told_what_waits(self):
        self.assertIn(("start_call", THREAD), self.platform.asked, "the call is recorded on the caller's own thread")
        pickup = self.fork.sent[0]
        self.assertIn(f"[waiting {DECISION}] Create the March invoice", pickup)
        self.assertIn("[approve: <id>]", pickup, "the talker is told how to name one")
        self.line.feed(C.CallEnd("hung up"))
        self.assertIn(("close_call", CALL), self.platform.asked, "and closed when the call ends")

    def test_a_plain_yes_after_the_whole_read_back_is_answered_on_the_one_route_with_the_platforms_words(self):
        self.read_back_asked()
        spoken = f"So: {READ_BACK}. Shall I go ahead?"
        self.assertIn(spoken, self.mouth.said, "the line speaks the platform's read-back verbatim")
        self.assertFalse(any("Acme" in t for t in self.fork.sent), "the talker never had the read-back's text to say")
        self.assertEqual(self.platform.answers, [], "nothing is sent before the caller answers")
        self.says("Yes, go ahead.")
        self.assertEqual(self.platform.answers, [{"decision": DECISION, "version": 7, "call": CALL, "thread": THREAD,
                                                  "read_back": spoken, "words": "Yes, go ahead."}])
        turn = self.fork.sent[-1]
        self.assertIn("recorded the caller's spoken yes: approved, 2 of 2", turn, "the outcome reaches the talker")
        self.assertIn("Yes, go ahead.", turn, "with the caller's words")

    def test_nothing_is_sent_before_the_read_back_played_to_its_end(self):
        self.mouth.hold_read_back = True
        self.read_back_asked()
        self.says("yes")
        self.assertEqual(self.platform.answers, [], "a read-back not heard whole is answered by nothing")

    def test_words_begun_during_the_read_back_send_nothing(self):
        self.mouth.hold_read_back = True
        self.read_back_asked()
        self.line.feed(C.CallerVoiceOn())           # (the caller starts while the read-back still plays)
        self.later(0.5)
        pid = self.mouth.held.pop()
        self.line.feed(C.PiecePlayed(pid))          # (it plays to its end over them)
        self.later(0.5)
        self.line.feed(C.CallerTurnEnd("yes", evidence={"lexical_uncertain": False}))
        self.later()
        self.assertEqual(self.platform.answers, [], "words whose voice began before the read-back ended answer nothing")
        self.assertIn("not heard cleanly", self.fork.sent[-1])

    def test_typed_or_unsure_words_send_nothing(self):
        for how in ("typed", "unsure"):
            self.read_back_asked()
            if how == "typed":
                self.says("yes", typed=True)
            else:
                self.says("yes", unsure_with="guess")
            self.assertEqual(self.platform.answers, [], how)
            self.assertIn("not heard cleanly", self.fork.sent[-1], how)
            self.fork.finish("Okay.")
            self.later()

    def test_anything_but_a_plain_yes_sends_nothing_and_still_reaches_the_talker(self):
        self.read_back_asked()
        self.says("yes but change the amount")
        self.assertEqual(self.platform.answers, [])
        self.assertIn("not a plain yes", self.fork.sent[-1])
        self.assertIn("yes but change the amount", self.fork.sent[-1])
        self.fork.finish("Okay.")
        self.later()
        self.says("yes")
        self.assertEqual(self.platform.answers, [], "one read-back, one answer: a later yes needs a new read-back")

    def test_a_read_back_from_a_version_that_moved_on_is_told_as_such(self):
        self.platform.answer_with = (409, {"error": "it changed since you saw it"})
        self.read_back_asked()
        self.says("approve")
        self.assertEqual(len(self.platform.answers), 1)
        self.assertIn("changed since I read it back, so nothing was approved", self.fork.sent[-1])

    def test_an_item_no_longer_waiting_is_not_read_back(self):
        self.platform.status = "approved"
        self.read_back_asked()
        self.assertFalse(any(t.startswith("So: ") for t in self.mouth.said))
        self.says("yes")
        self.assertEqual(self.platform.answers, [])

    def test_the_bearer_never_reaches_the_log_the_record_or_the_talker(self):
        self.read_back_asked()
        self.says("yes")
        self.line.feed(C.CallEnd("hung up"))
        record = "".join(p.read_text() for p in pathlib.Path(self.tmp.name, "calls").glob("*.txt"))
        everything = record + "\n".join(map(str, self.logged)) + "\n".join(self.fork.sent)
        self.assertNotIn(BEARER, everything)


class Pure(unittest.TestCase):
    def test_plain_yes_is_the_platforms_closed_set_and_nothing_else(self):
        for words in ("yes", "Yes, go ahead.", "APPROVE!", "i approve", "do it"):
            self.assertTrue(A.plain_yes(words), words)
        for words in ("no", "yes, no wait", "not yet", "yes but change the amount", "", "yeah", "approve the other one"):
            self.assertFalse(A.plain_yes(words), words)

    def test_the_tag_names_one_item_by_its_id(self):
        self.assertTrue(A.TAG.match(f"approve: {DECISION}"))
        self.assertFalse(A.TAG.match("approve: the invoice"))

    def test_the_bearer_goes_in_the_authorization_header_only_and_no_error_carries_it(self):
        seen = []

        class Answer(io.BytesIO):
            status = 200

            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(req, timeout):
            seen.append(req)
            if req.full_url.endswith("/answer"):
                raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b'{"error": "not a plain yes"}'))
            return Answer(json.dumps({"decisions": [{"decision": DECISION}]}).encode())
        p = A.Platform("https://platform.example/", lambda: BEARER, opener=opener)
        self.assertEqual(p.waiting(), [{"decision": DECISION}])
        status, said = p.answer(DECISION, 3, CALL, THREAD, "So: x. Shall I go ahead?", "yes")
        self.assertEqual((status, said), (400, {"error": "not a plain yes"}))
        for req in seen:
            self.assertTrue(req.full_url.startswith("https://platform.example/api/"))
            self.assertEqual(req.get_header("Authorization"), f"Bearer {BEARER}")
            self.assertNotIn(BEARER, req.full_url + (req.data or b"").decode())
        self.assertEqual(json.loads(seen[-1].data)["asked_via"], {"channel": "voice", "call": CALL, "session_id": THREAD,
                                                                  "read_back": "So: x. Shall I go ahead?", "words": "yes"})
        with self.assertRaises(A.PlatformError) as refused:
            A.Platform("https://platform.example", lambda: "").waiting()
        self.assertNotIn(BEARER, str(refused.exception))

    def test_off_without_a_url_a_thread_or_a_way_to_read_the_bearer(self):
        from types import SimpleNamespace as N
        on = dict(url="https://p.example", token_file="/x", token_command="", thread=THREAD, poll_s=0.0)
        self.assertIsNotNone(A.from_settings(N(**on)))
        for off in ({"url": ""}, {"thread": ""}, {"token_file": ""}):
            self.assertIsNone(A.from_settings(N(**{**on, **off})), off)


if __name__ == "__main__":
    unittest.main()
