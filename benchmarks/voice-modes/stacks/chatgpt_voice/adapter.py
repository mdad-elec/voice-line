"""Stack adapter for ChatGPT Voice in the macOS desktop app (DESIGN.md §4 & §10.3).

Drives ChatGPT Desktop using macOS Accessibility / AppleScript:
  - Focuses the ChatGPT app and toggles voice chat via the user-configured voice hotkey (`VM_CHATGPT_HOTKEY`,
    set once in ChatGPT Settings -> Voice) or button click fallback.
  - Polls the window Accessibility tree every 2 s to capture visible transcript updates (`chatgpt-ax.jsonl`).
  - Optionally records a low-rate (2 fps) screen capture with wall-clock timestamp overlay via `ffmpeg` as
    non-scoring visual evidence (DESIGN.md §10.3).

Note: Per DESIGN.md §5 & §13, ChatGPT Desktop runs in the owner's real account and home; use a dedicated
project and scratch folder.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import threading
import time


def _osascript(script: str, timeout: float = 15.0) -> tuple[int, str, str]:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


class ChatGPTVoiceAdapter:
    def __init__(
        self,
        *,
        run_dir: pathlib.Path,
        hotkey: str | None = None,
        record_screen: bool = False,
    ):
        self.run_dir = pathlib.Path(run_dir)
        self.hotkey = hotkey or os.environ.get("VM_CHATGPT_HOTKEY", "")
        self.record_screen = record_screen
        self._stop_poll = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._ffmpeg: subprocess.Popen | None = None

    def version_line(self) -> str:
        plist = pathlib.Path("/Applications/ChatGPT.app/Contents/Info.plist")
        ver = "unknown"
        if plist.exists():
            r = subprocess.run(
                ["defaults", "read", str(plist), "CFBundleShortVersionString"],
                capture_output=True, text=True,
            )
            if r.returncode == 0 and r.stdout.strip():
                ver = r.stdout.strip()
        return f"chatgpt-voice desktop {ver} hotkey={self.hotkey or 'ui_button'}"

    def _focus_app(self) -> None:
        _osascript('tell application "ChatGPT" to activate')
        time.sleep(0.8)

    def _trigger_voice_toggle(self) -> bool:
        """Send configured hotkey or click the Voice button via Accessibility API."""
        self._focus_app()
        if self.hotkey:
            # Format: e.g. "option+space" or "command+shift+v"
            parts = [p.strip().lower() for p in self.hotkey.split("+")]
            key = parts[-1]
            mods = parts[:-1]
            mod_map = {"command": "command down", "cmd": "command down", "option": "option down",
                       "alt": "option down", "shift": "shift down", "control": "control down", "ctrl": "control down"}
            using = ", ".join(mod_map[m] for m in mods if m in mod_map)
            using_clause = f" using {{{using}}}" if using else ""
            if key == "space":
                sc = f'tell application "System Events" to key code 49{using_clause}'
            else:
                sc = f'tell application "System Events" to keystroke "{key}"{using_clause}'
            rc, _, _ = _osascript(sc)
            return rc == 0

        # Accessibility button fallback
        sc = '''
        tell application "System Events"
          tell process "ChatGPT"
            repeat with b in (every button of window 1)
              set d to (description of b as text) & " " & (name of b as text)
              if d contains "Voice" or d contains "voice" then
                click b
                return "clicked"
              end if
            end repeat
          end tell
        end tell
        return "not_found"
        '''
        rc, out, _ = _osascript(sc)
        return rc == 0 and out == "clicked"

    def _read_ax_text(self) -> str:
        sc = '''
        tell application "System Events"
          tell process "ChatGPT"
            if (count of windows) = 0 then return ""
            set vals to {}
            try
              repeat with el in (entire contents of window 1)
                try
                  if role of el is in {"AXStaticText", "AXTextArea"} then
                    set v to value of el as text
                    if length of v > 0 then set end of vals to v
                  end if
                end try
              end repeat
            end try
            set AppleScript's text item delimiters to linefeed
            return vals as text
          end tell
        end tell
        '''
        rc, out, _ = _osascript(sc, timeout=10.0)
        return out if rc == 0 else ""

    def _poll_loop(self) -> None:
        log_p = self.run_dir / "chatgpt-ax.jsonl"
        last_text = ""
        while not self._stop_poll.is_set():
            txt = self._read_ax_text()
            if txt and txt != last_text:
                last_text = txt
                with log_p.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": round(time.time(), 3), "text": txt}) + "\n")
            self._stop_poll.wait(2.0)

    def start_voice(self) -> bool:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "stack-version.txt").write_text(self.version_line() + "\n", encoding="utf-8")
        ok = self._trigger_voice_toggle()
        self._stop_poll.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        if self.record_screen:
            mp4 = self.run_dir / "screen.mp4"
            self._ffmpeg = subprocess.Popen(
                ["ffmpeg", "-loglevel", "error", "-f", "avfoundation", "-framerate", "2", "-i", "1:none",
                 "-vf", "drawtext=text='%{pts\\:gmtime\\:%s}':x=10:y=10:fontsize=20:fontcolor=white:box=1:boxcolor=black@0.6",
                 "-y", str(mp4)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        return ok

    def stop_voice(self) -> None:
        self._trigger_voice_toggle()
        self._stop_poll.set()
        if self._poll_thread:
            self._poll_thread.join(timeout=4.0)
        if self._ffmpeg and self._ffmpeg.poll() is None:
            self._ffmpeg.terminate()
            try:
                self._ffmpeg.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._ffmpeg.kill()
