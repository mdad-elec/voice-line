"""Stack adapter for Antigravity CLI voice (`/voice live` + `/voice duplex on`, DESIGN.md §4 & §10.3).

Starts or resumes an interactive `agy` session inside a dedicated tmux pane under `VM_HOME`, attaches
`tmux pipe-pane` to capture a timestamped screen log, sends `/voice live` and `/voice duplex on` to begin
each call, snapshots the pane on every caller step, sends `/voice stop` on hang-up, and archives the
conversation's `transcript_full.jsonl` into the run folder.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import time


def _tmux(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, check=check)


class AgyDuplexAdapter:
    def __init__(
        self,
        *,
        run_dir: pathlib.Path,
        cwd: pathlib.Path,
        vm_home: pathlib.Path,
        tmux_session: str,
        conversation_id: str | None = None,
        asking: bool = False,
        model: str | None = None,
    ):
        self.run_dir = pathlib.Path(run_dir)
        self.cwd = pathlib.Path(cwd)
        self.vm_home = pathlib.Path(vm_home)
        self.tmux_session = tmux_session
        self.conversation_id = conversation_id
        self.asking = asking
        self.model = model
        self._started = False

    def version_line(self) -> str:
        r = subprocess.run(["agy", "--version"], capture_output=True, text=True)
        ver = (r.stdout or r.stderr or "unknown").strip().splitlines()[0]
        return f"agy-duplex {ver} duplex=on asking={self.asking} model={self.model or 'default'}"

    def start_session(self) -> None:
        if self._started:
            return
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "stack-version.txt").write_text(self.version_line() + "\n", encoding="utf-8")
        parts = ["env", f"HOME={self.vm_home}", f"PATH={self.vm_home / 'bin'}:{os.environ.get('PATH', '')}", "agy"]
        if self.conversation_id:
            parts += ["--conversation", self.conversation_id]
        if self.model:
            parts += ["--model", self.model]
        # Asking mode: shipped default (no --mode, no --dangerously-skip-permissions).
        # Otherwise accept-edits/auto is avoided unless requested; keep shipped defaults per DESIGN.md §4.
        cmd = " ".join(subprocess.list2cmdline([p]) for p in parts)
        _tmux("new-session", "-d", "-s", self.tmux_session, "-c", str(self.cwd), "-x", "160", "-y", "45", cmd)
        log_file = self.run_dir / "agy-pane.log"
        _tmux("pipe-pane", "-o", "-t", self.tmux_session, f"cat >> {subprocess.list2cmdline([str(log_file)])}", check=False)

        deadline = time.time() + 45.0
        while time.time() < deadline:
            time.sleep(1.0)
            pane = self.capture_pane()
            if "Trust" in pane and ("folder" in pane or "workspace" in pane):
                _tmux("send-keys", "-t", self.tmux_session, "Enter", check=False)
                continue
            if ">" in pane or "Type" in pane or "Antigravity" in pane:
                break
        self._started = True

    def capture_pane(self, lines: int = 80) -> str:
        return _tmux("capture-pane", "-p", "-S", f"-{lines}", "-t", self.tmux_session, check=False).stdout

    def start_voice(self) -> None:
        self.start_session()
        _tmux("send-keys", "-t", self.tmux_session, "/voice live", "Enter")
        time.sleep(2.5)
        _tmux("send-keys", "-t", self.tmux_session, "/voice duplex on", "Enter")
        time.sleep(1.5)
        (self.run_dir / "agy-voice-start.txt").write_text(self.capture_pane(), encoding="utf-8")

    def on_step(self, rec: dict) -> None:
        snap = self.capture_pane(lines=120)
        p = self.run_dir / "agy-steps.log"
        with p.open("a", encoding="utf-8") as f:
            f.write(f"\n=== STEP {rec.get('id')} @ {rec.get('fired_epoch')} ({rec.get('why')}) ===\n{snap}\n")

    def stop_voice(self) -> None:
        if not self._started:
            return
        _tmux("send-keys", "-t", self.tmux_session, "/voice stop", "Enter", check=False)
        time.sleep(1.5)
        (self.run_dir / "agy-voice-stop.txt").write_text(self.capture_pane(), encoding="utf-8")

    def close(self) -> None:
        if self._started:
            (self.run_dir / "agy-pane-end.txt").write_text(self.capture_pane(lines=250), encoding="utf-8")
            _tmux("kill-session", "-t", self.tmux_session, check=False)
            self._started = False
        self.copy_transcripts()

    def copy_transcripts(self) -> list[str]:
        brain = self.vm_home / ".gemini/antigravity-cli/brain"
        copied: list[str] = []
        if not brain.exists():
            return copied
        dst_root = self.run_dir / "agy-transcripts"
        dst_root.mkdir(parents=True, exist_ok=True)
        for tf in sorted(brain.glob("*/.system_generated/logs/transcript_full.jsonl")):
            cid = tf.parents[2].name
            if self.conversation_id and cid != self.conversation_id:
                continue
            target = dst_root / f"{cid}.jsonl"
            shutil.copy2(tf, target)
            copied.append(str(target))
        return copied
