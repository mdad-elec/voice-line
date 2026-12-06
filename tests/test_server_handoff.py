"""The line's server builds its hand-off from the [handoff] settings (server.Server.make_handoff + handoff.build): the inbox
and no watch by default, as before; a bad setting stops the start with one message; the test door keeps the door itself; in
orchestra mode the hand-off carries only the talker's messages to session.id, never the line's own markers.
Run: python3 -m unittest tests.test_server_handoff"""
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import config  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import handoff as H  # noqa: E402
from voice_line import server  # noqa: E402

SID = "00000000-0000-4000-8000-000000000001"


class Server_handoff(unittest.TestCase):
    def server(self, orchestra=False, **sections):
        values = {"session": {"provider": "claude", "id": SID}, "copy": {"model": "a-model"}, "line": {"no_audio": True}}
        for k, v in sections.items():
            values.setdefault(k, {}).update(v)
        cfg = config.build(values, env={})
        d = tempfile.mkdtemp(prefix="lsrv")
        with mock.patch.object(server, "CFG", cfg), mock.patch.object(server, "STATE", pathlib.Path(d) / "state"), \
                mock.patch.object(server, "SESSION", SID), mock.patch.object(server, "NO_AUDIO", True), \
                mock.patch.object(server, "ORCHESTRA", orchestra), mock.patch.object(server, "log", lambda *a: None):
            if orchestra:           # (the hand-off alone: setting up the orchestrator starts its bridge and index threads)
                srv = types.SimpleNamespace(door=None)
                return srv, server.Server.make_handoff(srv, "", "claude")
            if values.get("test", {}).get("door_dir") == "x":
                values["test"]["door_dir"] = str(pathlib.Path(d) / "door")
                return self.server_with(values, d)
            srv = server.Server()
            return srv, (srv.handoff_session, srv.line.handoff)

    def server_with(self, values, d):
        cfg = config.build(values, env={})
        with mock.patch.object(server, "CFG", cfg), mock.patch.object(server, "STATE", pathlib.Path(d) / "state"), \
                mock.patch.object(server, "NO_AUDIO", True), mock.patch.object(server, "log", lambda *a: None):
            srv = server.Server()
            return srv, (srv.handoff_session, srv.line.handoff)

    def test_the_inbox_and_no_watch_by_default(self):
        srv, (sid, h) = self.server()
        self.assertIsInstance(h, H.Handoffs)
        self.assertEqual((h.mode, h.watch_s, sid), ("inbox", 0.0, SID))
        self.assertEqual(h.drivers["headless"].session, SID)
        self.assertTrue(srv.line.handoff_markers)

    def test_the_command_driver_with_its_watch(self):
        _, (_, h) = self.server(handoff={"driver": "command", "command": "wake-my-gateway --session main", "watch_s": 30.0})
        self.assertEqual((h.chosen(), h.watch_s), ("command", 30.0))

    def test_a_bad_setting_stops_the_start_with_one_message(self):
        with self.assertRaises(SystemExit) as e:
            self.server(handoff={"driver": "command"})
        self.assertIn("handoff.command", str(e.exception.code))

    def test_the_test_door_keeps_the_door_itself(self):
        _, (_, h) = self.server(test={"door_dir": "x", "talker_command": "true"})
        self.assertIsInstance(h, H.Direct)

    def test_orchestra_mode_hands_off_only_to_session_id(self):
        _, (sid, h) = self.server(orchestra=True, handoff={"driver": "command", "command": "send-it"})
        self.assertEqual((sid, h.chosen()), (SID, "command"))
        self.assertFalse(h.has_record())                            # (no record followed there: a command's exit 0 confirms)
        _, (sid, h) = self.server(orchestra=True, session={"id": ""})
        self.assertEqual((sid, h), (None, None))

    def test_orchestra_posts_to_other_sessions_go_to_their_inbox(self):
        sent = []
        srv = types.SimpleNamespace(handoff_session=SID, line=types.SimpleNamespace(
            send_to_session=lambda t, priority=None: sent.append((t, priority)) or (True, "")))
        self.assertEqual(server.Server.orchestra_post(srv, SID, "stop"), (True, ""))
        self.assertEqual(server.Server.orchestra_post(srv, SID, "no, not that", "now"), (True, ""))
        self.assertEqual(sent, [("stop", None), ("no, not that", "now")])     # (steer: Claude Code's own priority now)
        with mock.patch.object(doors.ClaudeCodeDoor, "post",
                               lambda self, text, priority=None: (False, f"inbox of {self.session_id} {priority}")):
            self.assertEqual(server.Server.orchestra_post(srv, "other", "hi"), (False, "inbox of other None"))
            self.assertEqual(server.Server.orchestra_post(srv, "other", "hi", "now"), (False, "inbox of other now"))


class Orchestra_on_windows(unittest.TestCase):
    def test_it_is_refused_with_one_message(self):
        """(the bridge is a Unix socket: system.has_unix_sockets; a stand-in Windows, untested on real Windows)"""
        cfg = config.build({"session": {"provider": "claude"}, "copy": {"model": "m"}, "orchestra": {"on": True},
                            "line": {"no_audio": True}}, env={})
        d = tempfile.mkdtemp(prefix="lsrv")
        from voice_line import system
        with mock.patch.object(server, "CFG", cfg), mock.patch.object(server, "STATE", pathlib.Path(d) / "state"), \
                mock.patch.object(server, "ORCHESTRA", True), mock.patch.object(server, "NO_AUDIO", True), \
                mock.patch.object(system, "HERE", system.Windows(env={})):
            with self.assertRaises(SystemExit) as e:
                server.Server()
        self.assertIn("orchestra mode is not built for windows", str(e.exception.code))


if __name__ == "__main__":
    unittest.main()
