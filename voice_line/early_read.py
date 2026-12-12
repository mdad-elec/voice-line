"""The early reading (2026-12-03): the caller's words are read at the caller's first short pause, not after the turn has ended.

Before: the turn ended after max_pause_s of silence (0.6 s) and only then did both recognisers read the whole recording
(0.3-0.9 s more). Now, at early_read_s of silence (0.2 s), both recognisers start on the caller's turn so far:

    pause      -> read the turn so far (one reading at a time; never twice for the same pause)
    the caller goes on -> that reading is dropped, or (a long turn, early_read_segment_s or more, both readings clean) kept as a
                  closed part, so the next readings start after it
    turn ends  -> no voice after the reading (nothing in the tail reached early_read_tail_vad): the reading IS the turn's
                  reading, ready or nearly; else the rest is read now (from the last kept part, or the whole turn)

Only the time the words are ready changes. The turn's end, the acoustic evidence, the echo guards and the hearing boundary
(hearing.decide) are the same, at the same moment, on the same audio; a kept part is used only when every part was read
cleanly by both recognisers, otherwise the whole turn is read again as before. Nothing here starts the copy (the talker).

This module is the state machine only (no models, no event loop): audio.Audio drives it and owns the readings.
"""
from __future__ import annotations

import dataclasses

from . import hearing as K

BYTES_PER_S = 32000                 # 16 kHz PCM16 mono


@dataclasses.dataclass
class Job:
    """One reading of turn[start:end] (bytes) by both recognisers. `task` is anything with done() and result(); its result
    is (readings, seconds): readings in the reader's order (parakeet, first recogniser), seconds each took."""
    start: int
    end: int
    pause: int                      # the detector's speech_wins when it was taken: the pause it belongs to
    speech_secs: float              # the voice in this part (what the first recogniser was told)
    quiet_n: int                    # windows of silence already in the part when it was taken
    task: object = None


@dataclasses.dataclass
class Plan:
    """What the reader does at the end of a turn: kept parts (in order), then either `last` (the reading of the rest) or a
    fresh reading of audio[base:]."""
    parts: list
    last: Job | None
    base: int


def clean(readings):
    """Active recogniser(s) read this part cleanly: all found words confidently, or all found nothing.
    Supports both solo-primary (1 reading) and dual-ear (2 readings)."""
    if not readings or len(readings) not in (1, 2):
        return False
    if any(isinstance(r, BaseException) for r in readings):
        return False
    if len(readings) == 1:
        r = readings[0]
        return r.verdict in ("read", "ok") if K.normalized(r.text) else r.verdict == "nothing"
    second, first = readings
    words = (bool(K.normalized(second.text)), bool(K.normalized(first.text)))
    if words == (True, True):
        return second.verdict == "read" and first.verdict == "ok"
    return words == (False, False) and second.verdict == "nothing" and first.verdict == "nothing"


def merge(parts, last_len, readings_seq):
    """The readings of consecutive parts as one reading per recogniser: words joined in order, the confidence weighted by
    each part's length, the verdict the parts' (all clean: "ok"/"read" if any part had words, else "nothing")."""
    out = []
    lens = [p.end - p.start for p in parts] + [last_len]
    n_ears = len(readings_seq[0])
    for i in range(n_ears):
        rs = [seq[i] for seq in readings_seq]
        text = " ".join(r.text.strip() for r in rs if r.text and r.text.strip())
        conf = [(r.confidence, n) for r, n in zip(rs, lens) if r.confidence is not None and K.normalized(r.text)]
        c = sum(a * n for a, n in conf) / sum(n for _, n in conf) if conf else None
        if text:
            verdict = "read" if i == 0 else "ok"
        else:
            verdict = "nothing"
        why = f"read in {len(rs)} parts at the caller's pauses" if len(rs) > 1 else rs[0].reason
        out.append(K.Reading(rs[0].recognizer, text, None if c is None else round(c, 4), verdict, why))
    return tuple(out)


class EarlyRead:
    def __init__(self, after_s, segment_s=0.0, tail_vad=0.3):
        self.after_s = after_s
        self.segment_bytes = int(segment_s * BYTES_PER_S) if segment_s > 0 else 0
        self.tail_vad = tail_vad
        self.reset()

    def reset(self):
        """A new turn (or none): nothing read, nothing kept."""
        self.parts, self.job, self.base, self.base_wins = [], None, 0, 0

    @property
    def on(self):
        return self.after_s > 0

    def step(self, det):
        """After each piece of microphone audio. -> (start, end, speech_secs) of a reading to start now, or None. The caller
        starts it and hands it back with started()."""
        if not self.on or not det.open or det.turn is None:
            return None
        j = self.job
        if j is not None and det.speech_wins != j.pause:        # the caller went on after that reading's pause
            if not j.task.done():
                return None                                     # one reading at a time: wait for it
            self.job = None
            if self.segment_bytes and j.end - j.start >= self.segment_bytes and clean(_result(j)):
                self.parts.append(j)                            # a closed part of a long turn: kept
                self.base, self.base_wins = j.end, j.pause
        if self.job is None and det.silence >= self.after_s - 1e-6:
            return self.base, len(det.turn), round((det.speech_wins - self.base_wins) * _win_secs(), 3)
        return None

    def started(self, det, start, end, speech_secs, task):
        self.job = Job(start, end, det.speech_wins, speech_secs, len(det.quiet_confs), task)

    def take(self, audio_len, speech_wins, quiet_confs):
        """At the turn's end (the detector has just ended it): -> Plan, or None (read the whole turn, as before). The state
        is reset for the next turn."""
        j, parts, base = self.job, list(self.parts), self.base
        self.reset()
        last = None
        if j is not None and j.start == base and j.end <= audio_len:
            if j.pause == speech_wins and max(quiet_confs[j.quiet_n:], default=0.0) < self.tail_vad:
                last = j                                        # nothing of the caller's after it: it is this turn's reading
            elif j.pause != speech_wins and self.segment_bytes and j.end - j.start >= self.segment_bytes:
                parts.append(j)                                 # went on, then ended at its longest length: may be kept
                base = j.end                                    # (the reader keeps it only if it read cleanly)
        if not parts and last is None:
            return None
        return Plan(parts, last, base)


def _result(job):
    try:
        readings, _ = job.task.result()
        return readings
    except BaseException:  # noqa: BLE001 (a failed reading is a doubt)
        return None


def _win_secs():
    from . import ears
    return ears.WIN_SECS
