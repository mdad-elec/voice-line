"""The platform layer (voice_line/system.py): each system's reading of a process start, in the form Claude Code writes it
into its registry; the door's presence tests rerun under Linux's and macOS's semantics on whatever machine runs them (a
folder stands in for /proc, a function for sysctl); the process, lock, signal and command-line differences of each system,
with stand-ins. The Windows parts run here with stand-ins only: nothing in this file proves the line on real Windows. The
live checks at the end compare with the machine's own `ps` and run only on their system."""
import os
import pathlib
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from voice_line import door as D  # noqa: E402
from voice_line import system as P  # noqa: E402
import test_door as T  # noqa: E402   (its presence tests are rerun below, unchanged)

NOV29 = 1795986068          # a real registry file on macOS (2026-11-30): a pid started at this second wrote "Sun Nov 29 21:01:08 2026"
NOV1 = 1793491200           # 2026-11-01 00:00:00 UTC: a one-digit day


def stat_line(pid, name, start):
    """A /proc/<pid>/stat line: field 22 is the start; the name may hold spaces and parentheses."""
    return f"{pid} ({name}) S " + " ".join(["1"] * 18 + [str(start)] + ["0"] * 30) + "\n"


def fake_proc(entries):
    """{pid: (name, start, cmdline, {fd: target}, cwd)} -> a folder shaped like /proc."""
    proc = pathlib.Path(tempfile.mkdtemp(prefix="lproc"))
    for pid, (name, start, *rest) in entries.items():
        d = proc / str(pid)
        d.mkdir()
        (d / "stat").write_text(stat_line(pid, name, start))
        cmd, fds, cwd = (rest + [None, None, None])[:3]
        if cmd is not None:
            (d / "cmdline").write_bytes(cmd.replace(" ", "\0").encode() + (b"\0" if cmd else b""))
        if fds:
            (d / "fd").mkdir()
            for fd, target in fds.items():
                os.symlink(target, d / "fd" / str(fd))
        if cwd:
            os.symlink(cwd, d / "cwd")
    return proc


def kinfo(pid, seconds, usec=0):
    """A kinfo_proc as sysctl(KERN_PROC_PID) returns it: p_starttime at offset 0, p_pid at offset 40, 648 bytes."""
    raw = bytearray(P._KINFO_PROC)
    struct.pack_into("=qi", raw, 0, seconds, usec)
    struct.pack_into("=i", raw, P._P_PID, pid)
    return bytes(raw)


class Linux_reads_proc(unittest.TestCase):
    def test_the_start_is_field_22_even_when_the_name_has_spaces_and_parentheses(self):
        linux = P.Linux(fake_proc({4321: ("tmux: server) (x", 98765)}))
        self.assertEqual(linux.process_start(4321), "98765")

    def test_no_such_process_is_none(self):
        self.assertIsNone(P.Linux(fake_proc({})).process_start(4321))

    def test_the_registry_key_the_child_setup_and_unchanged_choices(self):
        linux = P.Linux()
        self.assertEqual(linux.start_field, "procStart")
        self.assertIs(linux.parent_death(), P._die_with_parent)       # (PR_SET_PDEATHSIG; not called here: it needs glibc)
        self.assertEqual(linux.child_options(), {"start_new_session": True})
        self.assertIsNone(linux.onnx_providers)                       # (onnx-asr's own choice, as before)
        self.assertFalse(linux.codex_prompt_on_stdin)
        self.assertEqual(linux.which("codex"), "codex")              # (exec finds it on PATH, as before)
        self.assertEqual(linux.codex_home(), pathlib.Path.home() / ".codex")
        self.assertEqual(linux.service.kind, "systemd")

    def test_processes_open_files_and_folder(self):
        tmp = tempfile.mkdtemp(prefix="ltarget")
        proc = fake_proc({11: ("codex", 1, "codex exec resume abc", {3: f"{tmp}/rollout.jsonl"}, tmp), 12: ("sh", 2, "")})
        linux = P.Linux(proc)
        self.assertEqual(sorted(linux.processes()), [(11, "codex exec resume abc "), (12, "")])
        self.assertEqual(linux.open_files(11), [f"{tmp}/rollout.jsonl"])
        self.assertEqual(linux.cwd(11), tmp)
        self.assertEqual((linux.open_files(12), linux.cwd(12), linux.open_files(99)), ([], None, []))


class MacOS_reads_the_start_as_ps_prints_it(unittest.TestCase):
    def test_a_start_reads_as_the_registry_wrote_it(self):
        mac = P.MacOS(kinfo=lambda pid: kinfo(pid, NOV29, 998324))
        self.assertEqual(mac.process_start(15745), "Sun Nov 29 21:01:08 2026")      # whole seconds, as ps

    def test_a_one_digit_day_is_space_padded(self):
        self.assertEqual(P.lstart(NOV1), "Sun Nov  1 00:00:00 2026")

    @unittest.skipUnless(hasattr(time, "tzset"), "time.tzset is POSIX only")
    def test_the_machines_time_zone_does_not_move_it(self):
        old = os.environ.get("TZ")
        try:
            for tz in ("Asia/Tokyo", "America/Los_Angeles", "UTC"):
                os.environ["TZ"] = tz
                time.tzset()
                self.assertEqual(P.lstart(NOV29), "Sun Nov 29 21:01:08 2026", tz)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()

    def test_no_such_process_or_another_process_is_none(self):
        self.assertIsNone(P.MacOS(kinfo=lambda pid: b"").process_start(4321))
        self.assertIsNone(P.MacOS(kinfo=lambda pid: kinfo(pid + 1, NOV29)).process_start(4321))
        self.assertIsNone(P.MacOS(kinfo=lambda pid: kinfo(pid, NOV29)[:20]).process_start(4321))

    def test_a_pid_that_cannot_be_a_process_is_not_asked(self):
        asked = []
        mac = P.MacOS(kinfo=lambda pid: asked.append(pid) or kinfo(pid, NOV29))
        for pid in (0, -1, 2 ** 31, "15745", None, 1.0):
            self.assertIsNone(mac.process_start(pid), pid)
        self.assertEqual(asked, [])

    def test_the_registry_key_no_parent_death_signal_and_the_cpu_provider(self):
        mac = P.MacOS()
        self.assertEqual(mac.start_field, "procStart")
        self.assertIsNone(mac.parent_death())
        self.assertEqual(mac.onnx_providers, ["CPUExecutionProvider"])
        self.assertEqual(mac.service.kind, "launchd")

    def test_processes_open_files_and_folder_from_ps_and_lsof(self):
        said = {"ps": "  101 /usr/local/bin/codex exec resume abc\n  102 opencode\nnot a row\n",
                "lsof": "p101\nfcwd\nn/work/app\nf3\nn/home/x/.codex/sessions/r.jsonl\n"}
        asked = []

        def run(argv, timeout=10):
            asked.append(argv)
            return said[argv[0]]
        mac = P.MacOS(run=run)
        self.assertEqual(mac.processes(), [(101, "/usr/local/bin/codex exec resume abc"), (102, "opencode")])
        self.assertEqual(mac.open_files(101), ["/work/app", "/home/x/.codex/sessions/r.jsonl"])
        self.assertEqual(mac.cwd(101), "/work/app")
        self.assertIn("cwd", asked[-1])
        self.assertIsNone(P.MacOS(run=lambda argv, timeout=10: "").cwd(101))


class Windows_with_stand_ins(unittest.TestCase):
    """The Windows implementation, run here with stand-ins (untested on real Windows)."""

    def test_the_start_is_the_creation_filetime_under_its_own_key(self):
        win = P.Windows(creation_time=lambda pid: 134087000000000000 if pid == 7 else None)
        self.assertEqual(win.start_field, "procStartFt")
        self.assertEqual(win.process_start(7), "134087000000000000")
        self.assertIsNone(win.process_start(8))
        self.assertIsNone(win.process_start("7"))

    def test_no_inbox_transport_no_parent_death_and_a_new_process_group(self):
        win = P.Windows()
        self.assertIsNone(win.inbox_socket())
        self.assertIsNone(win.parent_death())
        self.assertEqual(win.child_options(), {"creationflags": P.CREATE_NEW_PROCESS_GROUP})
        self.assertTrue(win.codex_prompt_on_stdin)
        self.assertEqual(win.onnx_providers, ["CPUExecutionProvider"])
        self.assertEqual(win.service.kind, "task-scheduler")

    def test_a_command_splits_as_cmd_reads_it(self):
        win = P.Windows()
        self.assertEqual(win.split_command(r'"C:\Program Files\node\node.exe" C:\oc\openclaw.mjs agent --message-file -'),
                         [r"C:\Program Files\node\node.exe", r"C:\oc\openclaw.mjs", "agent", "--message-file", "-"])

    def test_codex_home_follows_codex_home_and_cli_names_get_their_suffix(self):
        self.assertEqual(P.Windows(env={"CODEX_HOME": "D:/codex"}).codex_home(), pathlib.Path("D:/codex"))
        self.assertEqual(P.Windows(env={}).codex_home(), pathlib.Path.home() / ".codex")
        with mock.patch.object(P.shutil, "which", return_value=r"C:\npm\codex.cmd"):
            self.assertEqual(P.Windows().which("codex"), r"C:\npm\codex.cmd")
        with mock.patch.object(P.shutil, "which", return_value=None):
            self.assertEqual(P.Windows().which("codex"), "codex")

    def test_interrupt_is_ctrl_break_and_a_kill_is_taskkill_of_the_tree(self):
        p = mock.Mock(pid=55)
        p.poll.return_value = None
        with mock.patch.object(P.signal, "CTRL_BREAK_EVENT", 1, create=True):
            P.Windows().signal_group(p)
        p.send_signal.assert_called_once_with(1)
        with mock.patch.object(P.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            P.Windows().signal_group(p, force=True)
        self.assertEqual(run.call_args[0][0], ["taskkill.exe", "/pid", "55", "/t", "/f"])
        p.kill.assert_not_called()
        with mock.patch.object(P.subprocess, "run", side_effect=OSError):
            P.Windows().signal_group(p, force=True)
        p.kill.assert_called_once()

    def test_processes_come_from_cim(self):
        win = P.Windows(run=lambda argv, timeout=10: "4\t\n101\tC:\\codex.exe exec resume abc\nrubbish\n")
        self.assertEqual(win.processes(), [(4, ""), (101, "C:\\codex.exe exec resume abc")])
        self.assertEqual((win.open_files(101), win.cwd(101)), ([], None))


class Opening_the_key_file(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="lkey"))
        self.key = self.dir / "key"
        self.key.write_text("k")

    def read(self, platform, path):
        fd = platform.open_regular(str(path))
        try:
            return os.read(fd, 10)
        finally:
            os.close(fd)

    def test_a_regular_file_opens_on_every_system(self):
        self.assertEqual(self.read(P.current(), self.key), b"k")
        self.assertEqual(self.read(P.Windows(env={}), self.key), b"k")      # (the Windows checks, run here)

    @unittest.skipIf(os.name == "nt", "symlinks need a privilege on Windows")
    def test_a_link_is_refused_on_every_system(self):
        link = self.dir / "link"
        os.symlink(self.key, link)
        with self.assertRaises(OSError):
            self.read(P.current(), link)
        with self.assertRaises(ValueError):
            self.read(P.Windows(env={}), link)

    def test_a_folder_is_refused_by_the_windows_check(self):
        with self.assertRaises(ValueError):
            self.read(P.Windows(env={}), self.dir)


class Posix_signals_and_locks(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_interrupt_and_kill_reach_the_childs_group(self):
        here = P.current()
        # (the child resets SIGINT: a suite started in the background hands its children SIGINT ignored)
        p = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGINT, signal.SIG_DFL); "
                              "print('ready', flush=True); time.sleep(30)"], stdout=subprocess.PIPE, **here.child_options())
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.assertEqual(p.stdout.readline().strip(), b"ready")
        with mock.patch.object(P.os, "killpg", wraps=os.killpg) as kp:
            here.signal_group(p)
            self.assertEqual(kp.call_args[0], (p.pid, signal.SIGINT))
        self.assertEqual(p.wait(5), -signal.SIGINT)
        here.signal_group(p, force=True)                             # (an ended process: nothing is sent)

    @unittest.skipIf(os.name == "nt", "flock")
    def test_a_second_lock_on_the_same_file_is_refused(self):
        path = pathlib.Path(tempfile.mkdtemp(prefix="llock")) / "a.lock"
        a = os.open(path, os.O_RDWR | os.O_CREAT)
        b = os.open(path, os.O_RDWR)
        self.addCleanup(os.close, a)
        self.addCleanup(os.close, b)
        P.current().lock(a)
        with self.assertRaises(OSError):
            P.current().lock(b)


class Choosing_the_platform(unittest.TestCase):
    def test_each_system_gets_its_own(self):
        self.assertIsInstance(P.current("linux"), P.Linux)
        self.assertIsInstance(P.current("darwin"), P.MacOS)
        self.assertIsInstance(P.current("win32"), P.Windows)

    def test_an_unknown_system_finds_no_process_never_a_false_there(self):
        other = P.current("freebsd14")
        self.assertEqual(other.name, "freebsd14")
        self.assertIsNone(other.process_start(os.getpid()))
        self.assertEqual(other.processes(), [])


class Door_on_Linux_semantics(T.Presence_from_the_door):
    """The door's presence tests, unchanged, with Linux's reading of the start (a folder stands in for /proc; only this process
    is in it, so the dead pid of the tests has no stat file, as on Linux)."""

    def setUp(self):
        proc = fake_proc({os.getpid(): ("python3", 4242)})
        patch = mock.patch.object(P, "HERE", P.Linux(proc))
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.assertEqual(self.start, "4242")


class Door_on_macOS_semantics(T.Presence_from_the_door):
    """The same tests with macOS's reading (a stand-in for sysctl that knows only this process)."""

    def setUp(self):
        me = os.getpid()
        patch = mock.patch.object(P, "HERE", P.MacOS(kinfo=lambda pid: kinfo(pid, NOV29) if pid == me else b""))
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.assertEqual(self.start, "Sun Nov 29 21:01:08 2026")


class Door_reads_the_platforms_own_key(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_a_registry_keyed_as_on_windows_is_read_by_that_key(self):
        """(Claude Code writes procStartFt on Windows; a stand-in platform keeps a Unix socket so this runs anywhere)"""
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="ldoor"))
        (tmp / "sessions").mkdir()
        live = T.Inbox(str(tmp / "live.sock"))
        self.addCleanup(live.close)

        class Keyed(P.Linux):
            start_field = "procStartFt"

            def process_start(self, pid):
                return "134087000000000000"

        (tmp / "sessions" / "7.json").write_text(
            f'{{"pid": 7, "sessionId": "{T.SID}", "procStartFt": "134087000000000000", "messagingSocketPath": "{live.path}"}}')
        door = D.ClaudeCodeDoor(T.SID, sessions=tmp / "sessions", projects=tmp, platform=Keyed())
        self.assertTrue(door.present().there)
        macos = D.ClaudeCodeDoor(T.SID, sessions=tmp / "sessions", projects=tmp, platform=P.MacOS(kinfo=lambda pid: b""))
        self.assertFalse(macos.present().there)                     # (no procStart, and no such process)

    def test_with_no_inbox_transport_the_door_says_so(self):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix="ldoor"))
        (tmp / "sessions").mkdir()
        (tmp / "sessions" / "7.json").write_text(
            f'{{"pid": 7, "sessionId": "{T.SID}", "procStartFt": "1", "messagingSocketPath": "pipe"}}')
        win = P.Windows(creation_time=lambda pid: 1)
        p = D.ClaudeCodeDoor(T.SID, sessions=tmp / "sessions", projects=tmp, platform=win).present()
        self.assertFalse(p.there)
        self.assertIn("cannot reach a Claude Code inbox on windows", p.why)


@unittest.skipUnless(sys.platform == "darwin", "macOS only: compares with this machine's ps")
class Live_on_macOS(unittest.TestCase):
    def ps(self, pid):
        return subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], env={"LC_ALL": "C", "TZ": "UTC"},
                              capture_output=True, text=True).stdout.strip()

    def test_the_start_equals_what_ps_prints(self):
        child = subprocess.Popen(["/bin/sleep", "5"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        for pid in (os.getpid(), os.getppid(), 1, child.pid):
            self.assertEqual(P.MacOS().process_start(pid), self.ps(pid), pid)

    def test_a_finished_process_has_no_start(self):
        child = subprocess.Popen(["/usr/bin/true"])
        child.wait()
        self.assertIsNone(P.MacOS().process_start(child.pid))

    def test_this_process_is_listed_with_its_folder(self):
        mac = P.MacOS()
        self.assertIn(os.getpid(), dict(mac.processes()))
        self.assertEqual(os.path.realpath(mac.cwd(os.getpid())), os.path.realpath(os.getcwd()))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux only: reads this machine's /proc")
class Live_on_Linux(unittest.TestCase):
    def test_the_start_is_a_number_of_ticks(self):
        self.assertTrue(P.Linux().process_start(os.getpid()).isdigit())


if __name__ == "__main__":
    unittest.main()


class Parents_and_listening_ports(unittest.TestCase):
    """The orchestra's way to an OpenCode TUI's own server (ocserver.py) and to the tmux pane a CLI runs in (keys.py) ask
    the platform for parents and listening ports: never /proc outside Linux."""

    def test_linux_from_a_folder_shaped_like_proc(self):
        proc = fake_proc({4321: ("opencode", 1, "opencode -s ses_a", {3: "socket:[777]", 4: "socket:[778]"}),
                          4400: ("bun", 1, "bun", {})})
        (proc / "4400" / "stat").write_text(stat_line(4400, "bun", 1).replace(" S 1 ", " S 4321 ", 1))
        (proc / "net").mkdir()
        head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        (proc / "net" / "tcp").write_text(head
                                          + "   0: 0100007F:B2B5 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 777\n"
                                          + "   1: 0A000001:0050 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 778\n")
        linux = P.Linux(proc)
        self.assertEqual(linux.listening_ports(4321), [0xB2B5])          # (loopback only: not the 10.0.0.1 one)
        self.assertEqual(linux.parents().get(4400), 4321)
        self.assertEqual(linux.listening_ports(9999), [])

    def test_macos_from_lsof_and_ps(self):
        outs = {"lsof": "p4321\nf12\nn127.0.0.1:45813\nf13\nn*:4096\nf14\nn10.0.0.2:8080\n", "ps": "  4321     1\n  4400  4321\n"}
        mac = P.MacOS(kinfo=lambda pid: b"", run=lambda argv, timeout=10: outs.get(argv[0], ""))
        self.assertEqual(mac.listening_ports(4321), [4096, 45813])
        self.assertEqual(mac.parents(), {4321: 1, 4400: 4321})

    def test_windows_from_get_nettcpconnection(self):
        text = "127.0.0.1\t45813\n10.0.0.2\t8080\n::1\t4096\n"
        win = P.Windows(creation_time=lambda pid: None, run=lambda argv, timeout=10: text, env={})
        self.assertEqual(win.listening_ports(4321), [4096, 45813])
        self.assertEqual(P.Windows(creation_time=lambda pid: None, run=lambda argv, timeout=10: "4400\t4321\n", env={}).parents(),
                         {4400: 4321})

    def test_a_system_that_cannot_tell(self):
        self.assertEqual(P.Unknown("plan9").listening_ports(1), [])
        self.assertEqual(P.Unknown("plan9").parents(), {})
