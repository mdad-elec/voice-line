"""A stand-in for voice_line.machine.Machine in the setup and doctor tests: programs, versions, memory, addresses and
services as the test says; every command it is asked to run is kept, and nothing runs."""
import pathlib

from voice_line import system


class FakeMachine:
    def __init__(self, home, installed=None, ram_gb=16, services=None, page_up=False, tailscale=None, lan="192.168.1.20",
                 rc=None, platform=None):
        self.home = pathlib.Path(home)
        self.installed = dict(installed or {})          # name -> version
        self.ram = ram_gb * 1024 ** 3
        self.services = services
        self.page_up = page_up
        self.tailscale = tailscale
        self.lan = lan
        self.rc = rc or {}                              # a command's first word (or the shell line) -> (status, output)
        self.ran, self.played, self.urls, self.inputs = [], [], [], []
        self.platform = platform or system.HERE
        self.live = set()                               # Claude Code session ids a live process holds

    def which(self, name):
        return f"/fake/bin/{name}" if name in self.installed else None

    def version(self, cli):
        return self.installed.get(cli)

    def run(self, argv, timeout=60, shell=False, input=None):
        self.ran.append(argv if shell else list(argv))
        if input is not None:
            self.inputs.append(input)
        key = argv if shell else pathlib.Path(argv[0]).name
        if not shell and len(argv) > 1 and f"{key} {argv[1]}" in self.rc:
            return self.rc[f"{key} {argv[1]}"]
        return self.rc.get(key, (0, ""))

    def live_sessions(self):
        return set(self.live)

    def ram_bytes(self):
        return self.ram

    def lan_ip(self):
        return self.lan

    def tailscale_name(self):
        return self.tailscale

    def http_ok(self, url, timeout=3.0):
        self.urls.append(url)
        return self.page_up

    def service_state(self):
        return self.services

    def play(self, path):
        self.played.append(str(path))
        return True

    def accessibility_trusted(self, *, prompt=False):
        return getattr(self, "accessibility", True)
