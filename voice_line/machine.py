"""What `voice-line setup` and `voice-line doctor` ask of this machine, in one place so the tests can stand in for it: which
programs are installed and their versions, memory, addresses, the services, the page. Nothing here changes anything except
`run` (a command the user said yes to) and `play` (a sound preview).

    Machine().which(name) / version(cli) / run(argv|shell) / ram_bytes() / lan_ip() / tailscale_name() / http_ok(url)
    / service_state() / play(path) / home"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import urllib.request

from . import system

CLIS = ("claude", "codex", "opencode", "agy", "gemini")
LABELS = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "agy": "Antigravity", "gemini": "Gemini CLI"}


class Machine:
    def __init__(self, platform=None, home=None):
        self.platform = platform or system.HERE
        self.home = pathlib.Path(home or pathlib.Path.home())

    def which(self, name):
        return shutil.which(name)

    def run(self, argv, timeout=60, shell=False, input=None):
        """-> (exit status, stdout + stderr); a program that is missing or hangs is an exit status, never an exception."""
        try:
            r = subprocess.run(argv, shell=shell, capture_output=True, text=True, timeout=timeout, input=input,
                               stdin=None if input is not None else subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 127, f"{type(e).__name__}: {e}"
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def version(self, cli):
        path = self.which(cli)
        if not path:
            return None
        rc, out = self.run([path, "--version"], timeout=20)
        m = re.search(r"\d+\.\d+(\.\d+)?", out or "")
        return m.group(0) if rc == 0 and m else (out.strip().splitlines() or ["?"])[0][:40]

    def live_sessions(self):
        """The Claude Code session ids a live process holds now: registry files whose pid runs with the start time they
        name (door.ClaudeCodeDoor's rule, without connecting to anything)."""
        out = set()
        for f in (self.home / ".claude" / "sessions").glob("*.json"):
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            pid = d.get("pid") if isinstance(d, dict) else None
            if isinstance(pid, int) and d.get("sessionId") and \
                    self.platform.process_start(pid) == str(d.get(self.platform.start_field)):
                out.add(d["sessionId"])
        return out

    def ram_bytes(self):
        try:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        except (ValueError, OSError, AttributeError):
            return None

    def lan_ip(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))         # (no packet is sent: only the route is chosen)
            return s.getsockname()[0]
        except OSError:
            return None
        finally:
            s.close()

    def tailscale_name(self):
        """This machine's name on its tailnet (machine.tailnet.ts.net), or None."""
        ts = self.which("tailscale")
        if not ts:
            return None
        rc, out = self.run([ts, "status", "--json"], timeout=15)
        if rc != 0:
            return None
        try:
            name = (json.loads(out[out.index("{"):]).get("Self") or {}).get("DNSName") or ""
        except ValueError:
            return None
        return name.rstrip(".") or None

    def http_ok(self, url, timeout=3.0):
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:     # noqa: S310  (a loopback address of the line)
                return 200 <= r.status < 300
        except Exception:  # noqa: BLE001
            return False

    def service_state(self):
        """-> {"voice-line": bool, "voice-line-rtc": bool} (loaded/active), or None where the system has no service check."""
        kind = self.platform.service.kind
        out = {}
        for name in ("voice-line", "voice-line-rtc"):
            if kind == "launchd":
                rc, _ = self.run(["launchctl", "print", f"gui/{os.getuid()}/local.{name}"], timeout=10)
            elif kind == "systemd":
                rc, _ = self.run(["systemctl", "--user", "is-active", "--quiet", name], timeout=10)
            else:
                return None
            out[name] = rc == 0
        return out

    def play(self, path):
        """Play a sound once (a preview): ffplay plays any format; afplay, paplay and aplay get it decoded to WAV first
        (the packaged sounds are Ogg, which afplay does not read). -> False when nothing here can play it."""
        if self.which("ffplay"):
            return self.run(["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)], timeout=40)[0] == 0
        player = next((p for p in ("afplay", "paplay", "aplay") if self.which(p)), None)
        if player is None:
            return False
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            wav = pathlib.Path(d) / "preview.wav"
            try:
                _to_wav(path, wav)
            except Exception:  # noqa: BLE001
                return False
            return self.run([player, str(wav)], timeout=40)[0] == 0

    def accessibility_trusted(self, *, prompt=False):
        """macOS Accessibility trust (None on non-macOS)."""
        if self.platform.service.kind != "launchd":
            return None
        from . import permissions
        return permissions.ax_is_trusted(prompt=prompt)


def _to_wav(src, dst, rate=48000):
    import wave

    import av
    import numpy as np
    with av.open(str(src)) as f:
        r = av.AudioResampler(format="s16", layout="mono", rate=rate)
        pcm = [a.to_ndarray().reshape(-1) for fr in f.decode(audio=0) for a in r.resample(fr)]
    data = np.concatenate(pcm).astype("<i2").tobytes() if pcm else b""
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)
