"""The door (presence, post) and the session record's facts, against a fake registry, a real local socket and synthetic session-record rows
(tests/fixtures: small synthetic session records in Claude Code's row format). Run: python3 -m unittest discover -s tests -p test_door.py"""
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import door as D  # noqa: E402
from voice_line import record as R  # noqa: E402

SID = "00000000-0000-4000-8000-000000000001"


def rows(name):
    return [json.loads(x) for x in (HERE / "fixtures" / name).read_text().splitlines() if x.strip()]


class Inbox:
    """A listening Unix socket that keeps every line it is sent."""

    def __init__(self, path):
        self.path, self.lines = path, []
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.bind(path)
        self.s.listen(8)
        self.s.settimeout(0.02)
        self.stopped, self.got = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stopped.is_set():
            try:
                c, _ = self.s.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            c.settimeout(None)
            data = b""
            while True:
                b = c.recv(65536)
                if not b:
                    break
                data += b
            c.close()
            self.lines += [x for x in data.decode().splitlines() if x]
            if self.lines:
                self.got.set()

    def close(self):
        """Stop listening for good before returning: the accepting thread is joined, so a later connect is refused (closing the
        socket while another thread sits in accept() leaves it listening until that call returns: a race, not a clock)."""
        self.stopped.set()
        self.thread.join()
        self.s.close()


class Presence_from_the_door(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="ldoor"))
        self.sessions = self.tmp / "sessions"
        self.sessions.mkdir()
        self.me, self.start = os.getpid(), D._proc_start(os.getpid())

    def reg(self, name, pid, start, sock, sid=SID, started=1):
        (self.sessions / name).write_text(json.dumps({"pid": pid, "sessionId": sid, "procStart": start, "startedAt": started,
                                                      "messagingSocketPath": str(sock), "status": "busy"}))

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_only_a_live_process_with_its_own_start_and_a_listening_socket_is_there(self):
        live = Inbox(str(self.tmp / "live.sock"))
        stale = self.tmp / "stale.sock"
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(stale))
        s.close()                                                  # a socket file nobody listens on (a crash)
        self.reg("999999.json", 999999, "1", live.path, started=9)            # dead pid
        self.reg("1.json", self.me, "12345", live.path, started=8)            # a reused pid: wrong start time
        self.reg("2.json", self.me, self.start, stale, started=7)             # right process, dead socket
        self.reg("3.json", self.me, self.start, live.path, sid="other")       # another session
        door = D.ClaudeCodeDoor(SID, sessions=self.sessions, projects=self.tmp)
        self.assertFalse(door.present().there)
        self.reg("4.json", self.me, self.start, live.path, started=1)
        p = door.present()
        self.assertTrue(p.there)
        self.assertEqual(p.pid, self.me)
        live.close()
        self.assertFalse(door.present().there)                     # level: asked again, the session is gone

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_key_files_are_never_read(self):
        live = Inbox(str(self.tmp / "live.sock"))
        key = self.sessions / f"{self.me}.abc.key"
        key.write_text(json.dumps({"pid": self.me, "sessionId": SID, "procStart": self.start, "messagingSocketPath": live.path}))
        key.chmod(0)
        door = D.ClaudeCodeDoor(SID, sessions=self.sessions, projects=self.tmp)
        self.assertFalse(door.present().there)
        live.close()

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_post_sends_exactly_the_text_as_one_user_line(self):
        live = Inbox(str(self.tmp / "live.sock"))
        self.reg("4.json", self.me, self.start, live.path)
        text = "[my phone call c1 · started · record calls/call-1.txt · from line 1]\nthe bakery, \"just\" past the bridge"
        ok, why = D.ClaudeCodeDoor(SID, sessions=self.sessions, projects=self.tmp).post(text)
        self.assertTrue(ok, why)
        self.assertTrue(live.got.wait(10))
        self.assertEqual([json.loads(x) for x in live.lines], [{"type": "user", "message": {"role": "user", "content": text}}])
        live.close()

    def test_post_to_an_absent_session_is_refused_not_sent(self):
        ok, why = D.ClaudeCodeDoor(SID, sessions=self.sessions, projects=self.tmp).post("x")
        self.assertFalse(ok)
        self.assertTrue(why)


class Record_facts(unittest.TestCase):
    def test_accepted_messages_idle_and_mid_turn(self):
        fs = [f for r in rows("door_accept.jsonl") for f in R.facts(r)]
        kinds = [f[0] for f in fs]
        read = [f[1] for f in fs if f[0] == "read"]
        self.assertIn("mid-turn check C: what is five plus five, answer as digits", read)       # queued_command, between steps
        self.assertTrue(any(x.startswith("Another Claude session sent a message:\nskip the docs") for x in read))   # idle: a new turn
        self.assertIn("turn_end", kinds)
        self.assertIn("step", kinds)

    def test_follower_reads_only_new_complete_lines(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="lrec")) / "s.jsonl"
        data = rows("door_accept.jsonl")
        tmp.write_text("".join(json.dumps(r) + "\n" for r in data[:5]))
        f = R.Follower(lambda: tmp)
        self.assertEqual(f.poll(), [])                             # the first look starts at the end
        with tmp.open("a") as w:
            w.write(json.dumps({"type": "system", "subtype": "turn_duration", "timestamp": "t"}) + "\n")
            w.write('{"type": "syst')                              # a line still being written
        self.assertEqual(f.poll(), [("turn_end", "t")])

    def test_a_record_that_appears_later_is_read_from_its_first_line(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="lrec")) / "s.jsonl"
        f = R.Follower(lambda: tmp if tmp.exists() else None)
        self.assertEqual(f.poll(), [])                             # a new session: no record yet
        tmp.write_text(json.dumps({"type": "system", "subtype": "turn_duration", "timestamp": "t"}) + "\n")
        self.assertEqual(f.poll(), [("turn_end", "t")])  # (seen 2026-11-27: the first post was missed)


if __name__ == "__main__":
    unittest.main()
