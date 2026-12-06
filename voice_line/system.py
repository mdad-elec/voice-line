"""The platform. Everything the line asks of the operating system, behind one small interface, so no other module names an
OS. `current()` picks the implementation for this machine (sys.platform); tests build any of them by name.

    start_field                 the registry key holding a Claude Code session's process start ("procStart")
    process_start(pid)          -> that start, in the very text Claude Code writes, or None when there is no such process
    has_inbox, inbox_socket()   whether the line can reach a Claude Code session's inbox here; a new, unconnected stream
                                   socket for it, or None where it cannot (the door then says so)
    parent_death()              -> a preexec function that ends a child when the line dies, or None where there is none
    child_options()             -> Popen options that start a child in its own process group
    signal_group(p, force)      interrupt (force False) or kill (force True) a child started with child_options()
    lock(fd)                    take an exclusive, non-blocking lock on an open file; OSError when another process holds it
    open_regular(path)          -> a read-only fd of a regular file, never through a link (the page key: rtc.read_token)
    has_unix_sockets            orchestra mode's bridge is a Unix socket (not on Windows: the line refuses that mode there)
    split_command(text)         a command line given as one setting, split as that system's shell splits it
    which(name)                 the program to start for a CLI's name
    codex_home()                Codex's home folder (its sessions and session index)
    codex_prompt_on_stdin       a Codex turn's prompt goes on stdin ("-") rather than on the command line
    onnx_providers              the ONNX Runtime providers the second recogniser is given (None: onnx-asr's own choice)
    processes()                 -> [(pid, command line)] of the live processes (the orchestra's writer detection)
    open_files(pid), cwd(pid)   the files a process holds open, and its folder ([] and None where they cannot be read)
    parents()                   -> {pid: parent pid} of the live processes ({} where they cannot be read)
    listening_ports(pid)        -> the TCP ports process pid listens on, on loopback or all addresses ([] where it cannot be
                                   told: then nothing is reached through them)
    service                     how the two processes run as a service: the kind, where its files go, where their logs go
                                   (service.py writes them: voice-line install-service)

Each value matches what the coding CLIs do on that system, because the door compares the registry's value with ours as text:

  Linux    procStart = field 22 of /proc/<pid>/stat (start time in clock ticks since boot). The inbox is a Unix socket. A
           child gets PR_SET_PDEATHSIG = SIGTERM. Processes from /proc. Services: systemd user units. WSL is Linux here.
           Every value here is what the line did before this module existed: Linux behaviour does not change.
  macOS    procStart = `LC_ALL=C TZ=UTC ps -o lstart= -p <pid>`, for example "Sun Nov 29 21:01:08 2026" (seen in Claude Code
           2.1.332). The same kernel value (kinfo_proc.p_starttime) is read through sysctl and formatted the same way, without
           starting ps at every poll. The inbox is a Unix socket. There is no parent-death signal: a child of a line that died
           only sees its stdin close. Processes from ps and lsof. The second recogniser is held to the CPU provider (onnx-asr
           would pick CoreML, slower here). Services: launchd agents.
  Windows  NOT RUN on real Windows by the maintainers: covered by unit tests only. procStartFt (a FILETIME, from
           GetProcessTimes) replaces procStart. CPython has no Unix socket on Windows and the transport Claude Code uses there
           is not known, so the inbox is not reached: the hand-off's headless or command driver carries what the line passes on
           (handoff.py). Children get their own process group (CREATE_NEW_PROCESS_GROUP), are interrupted with CTRL_BREAK and
           killed with taskkill /T. Locks with msvcrt. CLIs are found with their .exe/.cmd suffix. Codex's prompt goes on stdin
           (a command line is limited to 32767 characters) and CODEX_HOME is honoured. Services: Task Scheduler tasks at logon."""
from __future__ import annotations

import dataclasses as dc
import os
import pathlib
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")            # (fixed C-locale names: the machine's locale is not used)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def lstart(seconds):
    """Epoch seconds as `LC_ALL=C TZ=UTC ps -o lstart=` prints them: "Sun Nov  1 00:00:00 2026"."""
    t = time.gmtime(seconds)
    return (f"{_DAYS[t.tm_wday]} {_MONTHS[t.tm_mon - 1]} {t.tm_mday:2d} "
            f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d} {t.tm_year}")


@dc.dataclass(frozen=True)
class Service:
    kind: str                   # systemd | launchd | task-scheduler
    folder: str                 # where its files go ("~" is the home folder)
    logs: str                   # where the two processes' output goes ("" : the service manager keeps it)


class _Posix:
    start_field = "procStart"
    has_inbox = True                # (the line can reach a Claude Code session's inbox here)
    has_unix_sockets = True
    codex_prompt_on_stdin = False
    onnx_providers = None

    def inbox_socket(self):
        return socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

    def child_options(self):
        return {"start_new_session": True}

    def signal_group(self, p, force=False):
        if p.poll() is not None:
            return
        try:
            os.killpg(p.pid, signal.SIGKILL if force else signal.SIGINT)
        except OSError:
            pass

    def lock(self, fd):
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def open_regular(self, path):
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)

    def split_command(self, text):
        return shlex.split(text)

    def which(self, name):
        return name                 # (exec searches PATH itself, as before)

    def codex_home(self):
        return pathlib.Path.home() / ".codex"


class Linux(_Posix):
    name = "linux"
    service = Service("systemd", "~/.config/systemd/user", "")

    def __init__(self, proc="/proc"):
        self.proc = pathlib.Path(proc)              # (tests give a folder that stands in for /proc)

    def process_start(self, pid):
        try:
            raw = (self.proc / str(pid) / "stat").read_text()
        except OSError:
            return None
        return raw[raw.rfind(")") + 2:].split()[19]        # field 22 (after pid and the parenthesised name)

    def parent_death(self):
        return _die_with_parent

    def processes(self):
        out = []
        try:
            names = os.listdir(self.proc)
        except OSError:
            return out
        for d in names:
            if d.isdigit():
                try:
                    cmd = (self.proc / d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
                except OSError:
                    cmd = ""
                out.append((int(d), cmd))
        return out

    def open_files(self, pid):
        out = []
        try:
            fds = os.listdir(self.proc / str(pid) / "fd")
        except OSError:
            return out
        for fd in fds:
            try:
                out.append(os.readlink(self.proc / str(pid) / "fd" / fd))
            except OSError:
                continue
        return out

    def cwd(self, pid):
        try:
            return os.readlink(self.proc / str(pid) / "cwd")
        except OSError:
            return None

    def parents(self):
        out = {}
        try:
            names = os.listdir(self.proc)
        except OSError:
            return out
        for d in names:
            if d.isdigit():
                try:
                    raw = (self.proc / d / "stat").read_text()
                    out[int(d)] = int(raw[raw.rfind(")") + 2:].split()[1])
                except (OSError, ValueError, IndexError):
                    continue
        return out

    def listening_ports(self, pid):
        inodes = {t[8:-1] for t in self.open_files(pid) if t.startswith("socket:[")}
        ports = set()
        for table in ("tcp", "tcp6"):
            try:
                rows = (self.proc / "net" / table).read_text().splitlines()[1:]
            except OSError:
                continue
            for row in rows:
                f = row.split()
                if len(f) < 10 or f[3] != "0A" or f[9] not in inodes:      # (0A: LISTEN)
                    continue
                addr, _, port = f[1].partition(":")
                if addr in _LOOPBACK_HEX:
                    ports.add(int(port, 16))
        return sorted(ports)


_LOOPBACK_HEX = {"0100007F", "00000000", "00000000000000000000000001000000", "00000000000000000000000000000000"}


def _lsof_ports(out):
    """lsof -F n lines of listening sockets ("n127.0.0.1:4096", "n*:4096", "n[::1]:4096") -> loopback/any ports."""
    ports = set()
    for name in _lsof_names(out):
        host, _, port = name.rpartition(":")
        if port.isdigit() and host in ("127.0.0.1", "*", "[::1]", "localhost", "[::]", "0.0.0.0"):
            ports.add(int(port))
    return sorted(ports)


def _die_with_parent():
    import ctypes
    ctypes.CDLL("libc.so.6").prctl(1, 15)                   # PR_SET_PDEATHSIG, SIGTERM


_KINFO_PROC = 648               # sizeof(struct kinfo_proc) on 64-bit macOS
_P_PID = 40                     # offsetof(struct kinfo_proc, kp_proc.p_pid); p_starttime (a struct timeval) is at offset 0


def _darwin_kinfo(pid):
    """-> the raw kinfo_proc of pid, or b"" when there is no such process (sysctl CTL_KERN, KERN_PROC, KERN_PROC_PID)."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 4)(1, 14, 1, pid)
    buf = ctypes.create_string_buffer(_KINFO_PROC)
    size = ctypes.c_size_t(_KINFO_PROC)
    if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        return b""
    return buf.raw[:size.value]


def _run(argv, timeout=10):
    try:
        return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _lsof_names(out):
    return [ln[1:] for ln in out.splitlines() if ln.startswith("n")]


class MacOS(_Posix):
    name = "macos"
    onnx_providers = ["CPUExecutionProvider"]
    service = Service("launchd", "~/.config/voice-line/launchd", "~/Library/Logs/voice-line")   # (not ~/Library/LaunchAgents: no start at login unless copied there)

    def __init__(self, kinfo=_darwin_kinfo, run=_run):
        self.kinfo, self.run = kinfo, run           # (tests give stand-ins for sysctl and for ps / lsof)

    def process_start(self, pid):
        if not isinstance(pid, int) or not 0 < pid < 2 ** 31:
            return None
        raw = self.kinfo(pid)
        if len(raw) < _P_PID + 4 or struct.unpack_from("=i", raw, _P_PID)[0] != pid:
            return None                             # no such process (or not the record we asked for)
        return lstart(struct.unpack_from("=q", raw, 0)[0])

    def parent_death(self):
        return None

    def processes(self):
        out = []
        for ln in self.run(["ps", "-axww", "-o", "pid=,command="]).splitlines():
            pid, _, cmd = ln.strip().partition(" ")
            if pid.isdigit():
                out.append((int(pid), cmd.strip()))
        return out

    def open_files(self, pid):
        return _lsof_names(self.run(["lsof", "-n", "-P", "-w", "-p", str(pid), "-Fn"]))

    def cwd(self, pid):
        names = _lsof_names(self.run(["lsof", "-a", "-n", "-P", "-w", "-d", "cwd", "-p", str(pid), "-Fn"]))
        return names[0] if names else None

    def parents(self):
        out = {}
        for ln in self.run(["ps", "-axo", "pid=,ppid="]).splitlines():
            f = ln.split()
            if len(f) == 2 and f[0].isdigit() and f[1].isdigit():
                out[int(f[0])] = int(f[1])
        return out

    def listening_ports(self, pid):
        return _lsof_ports(self.run(["lsof", "-a", "-n", "-P", "-w", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"]))


CREATE_NEW_PROCESS_GROUP = 0x00000200
_FILETIME_UNIX = 116444736000000000     # 1970-01-01 as a FILETIME (100 ns ticks since 1601-01-01)


def _win_creation_time(pid):
    """-> the process's creation time as a FILETIME integer (GetProcessTimes), or None."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        ft = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(h, *(ctypes.byref(x) for x in ft)):
            return None
        return (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime
    finally:
        k32.CloseHandle(h)


class Windows:
    """See the module text. Untested on real Windows: every part here is covered by unit tests with stand-ins only."""
    name = "windows"
    start_field = "procStartFt"
    has_inbox = False
    has_unix_sockets = False
    codex_prompt_on_stdin = True
    onnx_providers = ["CPUExecutionProvider"]
    service = Service("task-scheduler", "~/AppData/Local/voice-line/tasks", "~/AppData/Local/voice-line/logs")

    def __init__(self, creation_time=_win_creation_time, run=_run, env=None):
        self.creation_time, self.run = creation_time, run
        self.env = env                  # (tests: {name: value}; None reads the variables through config.foreign)

    def process_start(self, pid):
        if not isinstance(pid, int) or not 0 < pid < 2 ** 32:
            return None
        ft = self.creation_time(pid)
        return None if ft is None else str(ft)

    def inbox_socket(self):
        return None                 # (no Unix socket in CPython on Windows; the door says so and the hand-off goes headless)

    def parent_death(self):
        return None

    def child_options(self):
        return {"creationflags": CREATE_NEW_PROCESS_GROUP}

    def signal_group(self, p, force=False):
        if p.poll() is not None:
            return
        if not force:
            try:
                p.send_signal(signal.CTRL_BREAK_EVENT)
                return
            except (OSError, AttributeError, ValueError):   # (no console to deliver the break to)
                pass
        try:
            r = subprocess.run(["taskkill.exe", "/pid", str(p.pid), "/t", "/f"], capture_output=True, timeout=5)
            if r.returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
        if p.poll() is None:
            p.kill()

    def lock(self, fd):
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def open_regular(self, path):
        """No O_NOFOLLOW here: the file is checked before (a regular file, not a reparse point) and after the open (the
        same file), so a link swapped in between is refused."""
        import stat as st
        before = os.lstat(path)
        if not st.S_ISREG(before.st_mode) or getattr(before, "st_reparse_tag", 0):
            raise ValueError("not a regular file")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        if not os.path.samestat(before, os.fstat(fd)):
            os.close(fd)
            raise ValueError("the file changed while it was opened")
        return fd

    def split_command(self, text):
        """As cmd.exe reads one: double quotes group (a backslash is a path separator, not an escape)."""
        return [t[1:-1] if len(t) >= 2 and t[0] == t[-1] == '"' else t for t in shlex.split(text, posix=False)]

    def which(self, name):
        return shutil.which(name) or name           # (codex is codex.cmd or codex.exe: CreateProcess needs the suffix)

    def codex_home(self):
        if self.env is None:
            from . import config
            home = config.foreign("CODEX_HOME")
        else:
            home = self.env.get("CODEX_HOME")
        return pathlib.Path(home) if home else pathlib.Path.home() / ".codex"

    def processes(self):
        out = []
        text = self.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                         "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"], 20)
        for ln in text.splitlines():
            pid, _, cmd = ln.partition("\t")
            if pid.strip().isdigit():
                out.append((int(pid), cmd.strip()))
        return out

    def open_files(self, pid):
        return []                   # (not readable without a driver: writers are found by command line only)

    def cwd(self, pid):
        return None

    def parents(self):
        out = {}
        text = self.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                         "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.ParentProcessId)\" }"], 20)
        for ln in text.splitlines():
            a, _, b = ln.strip().partition("\t")
            if a.isdigit() and b.isdigit():
                out[int(a)] = int(b)
        return out

    def listening_ports(self, pid):
        if not isinstance(pid, int):
            return []
        text = self.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                         f"Get-NetTCPConnection -State Listen -OwningProcess {pid} -ErrorAction SilentlyContinue | "
                         "ForEach-Object { \"$($_.LocalAddress)`t$($_.LocalPort)\" }"], 20)
        ports = set()
        for ln in text.splitlines():
            addr, _, port = ln.strip().partition("\t")
            if port.isdigit() and addr in ("127.0.0.1", "::1", "0.0.0.0", "::"):
                ports.add(int(port))
        return sorted(ports)


class Unknown(_Posix):
    """A system nobody has run the line on: POSIX is assumed, and the door's process check finds nothing (never a false
    "there")."""
    service = Service("none", "", "")

    def __init__(self, name):
        self.name = name

    def process_start(self, pid):
        return None

    def parent_death(self):
        return None

    def processes(self):
        return []

    def open_files(self, pid):
        return []

    def cwd(self, pid):
        return None

    def parents(self):
        return {}

    def listening_ports(self, pid):
        return []


def current(system=None):
    system = system or sys.platform
    if system.startswith("linux"):
        return Linux()
    if system == "darwin":
        return MacOS()
    if system in ("win32", "cygwin"):
        return Windows()
    return Unknown(system)


HERE = current()
