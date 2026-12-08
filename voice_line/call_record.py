"""The call transcript. One plain text file per call, lines only added, one event per line:

    HH:MM:SS.mmmZ  <who/what>: <text>

This file IS what the working session reads when the talker raises a flag (design rule: the call's transcript is fully
available to the working session): the caller's words as heard (both readings when they differ),
each sentence the talker said with heard / cut / not said, the talker's own tool calls, every flag. Line numbers are the
addresses the markers point at."""
from __future__ import annotations

import os
import pathlib
import time


class CallRecord:
    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            with self.path.open(encoding="utf-8", errors="replace") as fh:
                self.lines = sum(1 for _ in fh)
        else:
            self.lines = 0

    def add(self, what, text=""):
        """-> the line number (1-based) of the new line."""
        t = time.time()
        stamp = time.strftime("%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"
        body = " ".join(str(text).split())          # (one event, one line)
        raw = f"{stamp}  {what}: {body}\n".encode()
        fd = os.open(str(self.path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            view = memoryview(raw)
            written = 0
            while written < len(raw):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        self.lines += 1
        return self.lines
