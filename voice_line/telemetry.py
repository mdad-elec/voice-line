"""The call's numbers (design rule: the call's network readings, latency, usage and response time are shown on the screen).

Every number is measured on the line at a named point; the page only shows them. Fed by line.Line (on the line's own loop,
never from an audio thread) and by the WebRTC leg's RTCP statistics (net_reading, sent over the leg's socket every few seconds).

One turn of the caller's, from the caller's speech end to the first sound of the answer:
    heard     the caller's speech end (the audio shell's voice_ended_ago) -> the caller's words final (CallerTurnEnd)
    waited    the caller's words final -> sent to the talker (non-zero when an update or pick-up turn was in flight)
    thinking  sent -> the talker's first whole sentence (first token: -> its first text)
    speaking  first sentence -> its first sound out (the page/leg reports the piece playing)
    total     the caller's speech end -> first sound out: what the caller waits
"""
from __future__ import annotations

import threading

NET_KEYS = ("rtt_ms", "loss_in_pct", "loss_out_pct", "jitter_in_ms", "jitter_out_ms")
NET_TEXT = {"path": ("relay", "direct")}
RTP_RATE = 48000            # opus: RTP timestamps (and so RTCP jitter) count 48 kHz samples


def _r(x, n=1):
    return None if x is None else round(x, n)


def norm_usage(u):
    """-> {input: all prompt tokens, cached: of them read from the cache, output}. Claude: input_tokens is only the uncached
    rest (cache reads and writes come apart); Codex: input_tokens already includes cached_input_tokens."""
    u = u or {}
    n = lambda k: int(u.get(k) or 0)  # noqa: E731
    if "cached_input_tokens" in u:
        return {"input": n("input_tokens"), "cached": n("cached_input_tokens"), "output": n("output_tokens")}
    return {"input": n("input_tokens") + n("cache_read_input_tokens") + n("cache_creation_input_tokens"),
            "cached": n("cache_read_input_tokens"), "output": n("output_tokens")}


def _add(a, b):
    return {k: a.get(k, 0) + b.get(k, 0) for k in ("input", "cached", "output")}


def net_reading(stats, keep):
    """The leg's aiortc getStats() values -> one reading, and what to keep for the next one (loss is over the interval).
    in = the phone's microphone stream as the line receives it; out = my voice as the phone reports receiving it (RTCP RR)."""
    inbound = next((s for s in stats if getattr(s, "type", "") == "inbound-rtp" and getattr(s, "kind", "audio") == "audio"), None)
    remote = next((s for s in stats if getattr(s, "type", "") == "remote-inbound-rtp" and getattr(s, "kind", "audio") == "audio"), None)
    r = {k: None for k in NET_KEYS}
    nxt = dict(keep or {})
    if inbound is not None:
        lost, got = int(inbound.packetsLost or 0), int(inbound.packetsReceived or 0)
        if keep and "lost" in keep:
            dl, dg = max(0, lost - keep["lost"]), max(0, got - keep["got"])
            r["loss_in_pct"] = _r(100.0 * dl / (dl + dg), 1) if dl + dg > 0 else None
        elif lost + got > 0:
            r["loss_in_pct"] = _r(100.0 * lost / (lost + got), 1)
        nxt.update(lost=lost, got=got)
        if got > 0:
            r["jitter_in_ms"] = _r(1000.0 * (inbound.jitter or 0) / RTP_RATE, 1)
    if remote is not None:
        rtt = getattr(remote, "roundTripTime", None)
        r["rtt_ms"] = int(round(rtt * 1000)) if rtt is not None else None
        if getattr(remote, "fractionLost", None) is not None:
            r["loss_out_pct"] = _r(100.0 * remote.fractionLost / 256, 1)
        r["jitter_out_ms"] = _r(1000.0 * (remote.jitter or 0) / RTP_RATE, 1)
    return r, nxt


class _Turn:
    def __init__(self, speech_end, heard_at, typed):
        self.speech_end, self.heard_at, self.typed = speech_end, heard_at, typed
        self.sent_at = self.fork_turn = self.first_text = self.first_sentence = self.first_sound = self.ended = None
        self.first_tool = None
        self.usage, self.subtype = None, None
        self.closed = False

    def parts(self):
        d = lambda a, b: _r(a - b) if a is not None and b is not None else None  # noqa: E731
        return {"heard_s": None if self.typed else d(self.heard_at, self.speech_end), "waited_s": d(self.sent_at, self.heard_at),
                "thinking_s": d(self.first_sentence, self.sent_at), "first_token_s": d(self.first_text, self.sent_at),
                "speaking_s": d(self.first_sound, self.first_sentence), "total_s": d(self.first_sound, self.speech_end),
                "typed": self.typed, "tool_first": self.tool_first()}

    def tool_first(self):
        """Did a tool call (a look-up) come before my first spoken sentence of the turn? A timing fact, not a fault."""
        return self.first_tool is not None and (self.first_sentence is None or self.first_tool < self.first_sentence)


def _s(x):
    return f"{x:.1f} s"


class Telemetry:
    """One call's numbers. on_line(text) receives the per-turn timing line for the call transcript. `version` changes with
    every change, so the server can send the snapshot at a low rate, level-triggered."""

    def __init__(self, on_line=None):
        self.on_line = on_line or (lambda text: None)
        self.lock = threading.Lock()
        self.version = 0
        self._reset(None)

    def _reset(self, at):
        self.call_at, self.ready_at, self.first_sound_at, self.pickup_written = at, None, None, False
        self.heard_last, self.pending, self.open, self.by_fork, self.pid_turn = None, None, [], {}, {}
        self.call_usage, self.turn_usage = {"input": 0, "cached": 0, "output": 0}, None
        self.updates = self.entries = 0
        self.last, self.net_now = None, None

    def _changed(self):
        self.version += 1

    # ------------------------------------------------------------------------------------------------- the call
    def call_start(self, at):
        with self.lock:
            self._reset(at)
            self._changed()

    def ready(self, at):
        with self.lock:
            if self.ready_at is None and self.call_at is not None:
                self.ready_at = at
                self._changed()

    def call_end(self, at):
        with self.lock:
            for t in list(self.open):
                self._close(t, "the call ended")
            if self.pending is not None:
                self._close(self.pending, "the call ended")
            self._pickup_line()
            self._changed()

    # ------------------------------------------------------------------------------------------------- the caller's turn
    def heard(self, at, voice_ended_ago=0.0, typed=False):
        """The caller's words final (CallerTurnEnd) or typed. A turn in parts (`more`) is timed from its last part."""
        with self.lock:
            self.heard_last = (at - (voice_ended_ago or 0.0), at, typed)

    def words_in(self, at):
        """The caller's words went to the talker's side (ToTalker). Earlier words that got no sound yet are closed as superseded."""
        with self.lock:
            for t in list(self.open):
                if t.first_sound is None:
                    self._close(t, "the caller's next words came first")
            if self.pending is not None and self.pending.sent_at is None:
                self._close(self.pending, "the caller's next words came first")
            end, heard, typed = self.heard_last or (at, at, True)
            self.heard_last = None
            self.pending = _Turn(end, heard, typed)
            self._changed()

    def sent(self, fork_turn, kind, at):
        with self.lock:
            if kind == "update":
                self.updates += 1
            if kind == "caller" and self.pending is not None:
                t, self.pending = self.pending, None
                t.sent_at, t.fork_turn = at, fork_turn
                self.by_fork[fork_turn] = t
                self.open.append(t)
            self._changed()

    def update_entries(self, n):
        with self.lock:
            self.entries += n
            self._changed()

    # ------------------------------------------------------------------------------------------------- the talker
    def first_text(self, fork_turn, at):
        with self.lock:
            t = self.by_fork.get(fork_turn)
            if t is not None and t.first_text is None:
                t.first_text = at

    def sentence(self, fork_turn, at):
        with self.lock:
            t = self.by_fork.get(fork_turn)
            if t is not None and t.first_sentence is None:
                t.first_sentence = at
                if t.first_text is None:            # (a provider that gives whole messages: its first text is this)
                    t.first_text = at

    def tool(self, fork_turn, at):
        with self.lock:
            t = self.by_fork.get(fork_turn)
            if t is not None and t.first_tool is None:
                t.first_tool = at

    def say(self, pid, fork_turn):
        with self.lock:
            self.pid_turn[pid] = fork_turn

    def playing(self, pid, at):
        with self.lock:
            if pid not in self.pid_turn:
                return
            ft = self.pid_turn.pop(pid)
            if self.first_sound_at is None and self.call_at is not None:
                self.first_sound_at = at
                self._pickup_line()
            t = self.by_fork.get(ft)
            if t is not None and t.first_sound is None:
                t.first_sound = at
                self._maybe_close(t)
            self._changed()

    def usage(self, fork_turn, u):
        with self.lock:
            n = norm_usage(u)
            self.call_usage = _add(self.call_usage, n)
            t = self.by_fork.get(fork_turn)
            if t is not None:
                t.usage = n
                self.turn_usage = n
            self._changed()

    def turn_end(self, fork_turn, subtype, at):
        with self.lock:
            t = self.by_fork.get(fork_turn)
            if t is not None and t.ended is None:
                t.ended = at
                t.subtype = subtype
                self._maybe_close(t)
            self._changed()

    def net(self, sample):
        """The leg's reading: only the known numbers (and the path word) are kept; anything else is dropped."""
        with self.lock:
            out = {}
            for k in NET_KEYS:
                if k in sample:
                    v = sample[k]
                    out[k] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
            if sample.get("path") in NET_TEXT["path"]:
                out["path"] = sample["path"]
            self.net_now = out
            self._changed()

    # ------------------------------------------------------------------------------------------------- closing a turn
    def _maybe_close(self, t):
        if t.closed:
            return
        if t.first_sound is not None and t.ended is not None:
            self._close(t)
        elif t.ended is not None and t.first_sentence is None:
            why = "I said nothing" if t.subtype == "success" else f"my turn ended: {t.subtype}"
            self._close(t, why + f"; turn ended after {t.ended - t.sent_at:.1f} s")

    def _close(self, t, why=None):
        if t.closed:
            return
        t.closed = True
        if t in self.open:
            self.open.remove(t)
        for pid in [k for k, ft in self.pid_turn.items() if ft == t.fork_turn]:
            self.pid_turn.pop(pid, None)
        p = t.parts()
        p["why"] = why if t.first_sound is None else None
        self.last = p
        bits = ["typed"] if t.typed else ([f"heard {_s(p['heard_s'])}"] if p["heard_s"] is not None else [])
        if p["waited_s"] is not None and p["waited_s"] >= 0.05:
            bits.append(f"waited {_s(p['waited_s'])}")
        if p["thinking_s"] is not None:
            bits.append(f"thinking {_s(p['thinking_s'])}" + (f" (first token {_s(p['first_token_s'])})" if p["first_token_s"] is not None
                                                             and p["first_token_s"] != p["thinking_s"] else ""))
        if t.first_sound is not None:
            bits += [f"speaking {_s(p['speaking_s'])}", f"total {_s(p['total_s'])}"]
        else:
            bits.append(f"no reply sounded ({why})")
        bits.append(f"first tool before first word: {'yes' if p['tool_first'] else 'no'}")
        if t.usage is not None:
            bits.append(f"tokens {t.usage['input']} in, {t.usage['cached']} cached, {t.usage['output']} out")
        self.on_line(" · ".join(bits))

    def _pickup_line(self):
        if self.pickup_written or self.call_at is None:
            return
        self.pickup_written = True
        ready = f"talker ready {_s(self.ready_at - self.call_at)}" if self.ready_at is not None else "talker not ready"
        first = f"first sound {_s(self.first_sound_at - self.call_at)}" if self.first_sound_at is not None else "no sound"
        self.on_line(f"pick-up · {ready} · {first}")

    # ------------------------------------------------------------------------------------------------- the page's view
    def snapshot(self):
        with self.lock:
            c = self.call_at
            return {"type": "telemetry", "net": dict(self.net_now) if self.net_now is not None else None,
                    "turn": dict(self.last) if self.last is not None else None,
                    "usage": {"turn": self.turn_usage, "call": dict(self.call_usage)},
                    "updates": self.updates, "update_entries": self.entries,
                    "pickup": {"ready_s": _r(self.ready_at - c) if c is not None and self.ready_at is not None else None,
                               "first_sound_s": _r(self.first_sound_at - c) if c is not None and self.first_sound_at is not None else None}}
