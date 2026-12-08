"""The working sounds: what the line is doing, told by short sounds, and silence when nothing is happening.
Design rule: silence when nothing is happening; the sounds as behaviour, one per state: hearing, thinking that evolves over
a long think, and one sound per tool call.

Three states, each with its own sounds:
  hearing   ([hearing_sound]) the caller's voice has ended and the caller's words are being read: one short sound, once
            per turn of the caller's;
  tool      ([tool_sound]) one sound for each tool call the working session starts (it does not repeat while the call
            runs); optionally one more (`end_file`) when the tool calls have all finished after running a while;
  thinking  ([thinking_sound]) the copy or the working session works with no tool call running: a sound at once, again
            every `every_s`; over a long piece of work it changes (`steps`: from `after_s` after the work began, a
            further sound).

Each sound has its file (decoded once at start on this machine to mono 48 kHz, by the ffmpeg decoders inside PyAV, so no
ffmpeg program is needed; empty: the generated tick, a soft tick of noise between 3 and 7 kHz, no pitch, no tone), its
pitch (`pitch_semitones`: played slower or faster, as a tape is, so a lower pitch is also longer and slower) and its peak
level (`level_db`). The defaults are the six sounds packaged with the line (voice_line/sounds/, named `builtin:<name>` in
settings; docs/sounds.md); a file of the user's replaces one. A file that is missing or cannot be decoded stops the start
(exit 78) with one message naming it, as any bad setting does; so does a sound the line's own
voice detector would take for speech at its level: every sound is checked.

When (`Conductor`, pure, one per call; the line decides, the WebRTC leg or the page only plays and stops):
  - one sound at a time, never stacked, never cut by another working sound: a sound due while one plays waits for its
    end (and `GAP_S`);
  - never over the line's voice or the caller's: no play starts unless the floor is quiet, and a play sounding when either voice
    starts is stopped at once (a 15 ms fade);
  - hearing: due when a reading of the caller's words starts; it may play while the reading goes on (the caller's voice has ended); it is
    dropped if not played within STALE_S;
  - tool: each tool call started adds one sound; while one plays, at most `max_queued` wait (further ones are skipped:
    a burst of calls is a short run of sounds, not a pile); a waiting one not played within STALE_S is dropped (it would
    no longer mark its call). No tool or thinking sound plays while the caller's words are being read;
  - tool end (with `end_file`): when the tool calls running have all finished and they ran at least `end_after_s`;
  - thinking: due when thinking starts, unless a tool or thinking sound began less than `every_s` ago (then at that
    time), and again every `every_s`; which sound plays is the last step whose `after_s` has passed since the work
    (thinking or tool calls, without a break) began;
  - when several are due at once: hearing, then tool, then tool end, then thinking.
A play is the whole sound, to its end, even when the work ends meanwhile.

Where it is made: in the call's outgoing sound, beside the voice and never mixed into it. On a WebRTC call the leg plays it
into the call's track, only in frames that carry no voice. On a call over the page's own socket the line sends the page
each sound once at the call's start (`PID`) and the page plays it into the same output as the voice. Either way the
phone's own echo canceller removes it as it removes the voice. It is NOT placed in the line's echo reference: the gate
would then take those windows as "over my voice". Instead each sound must be one the line's voice detector does not take
for speech even when it reaches the microphone whole (checked at start, `check_not_speech`, and in tests)."""
from __future__ import annotations

import dataclasses
import pathlib
import re
from functools import lru_cache

import numpy as np

from . import config
from . import sound_sets as SS

STATES = ("hearing", "tool", "thinking")
QUIET_AFTER_CALLER_S = config.settings().floor.quiet_after_caller_s

RATE = 48000                # the sounds are kept at the call's output rate
PID0 = 0xFFFFFF80           # (socket calls) each sound sent to the page once, as PID0 + its index in names()
MAX_STEPS = 8
FADE_S = 0.015              # a play stopped by a voice fades out over this
GAP_S = 0.2                 # silence between two working sounds
STALE_S = 2.0               # a due hearing, tool or tool-end sound not played within this is dropped
EVENT_STALE_S = 10.0        # an event sound not played within this is dropped (it waits for a voice to end)
MAX_EVENTS = 3              # event sounds waiting at most; further ones are skipped
TICK_S, TICK_LO, TICK_HI, TICK_DECAY_S = 0.05, 3000.0, 7000.0, 0.006   # the generated default
_SEED = 11


class SoundError(Exception):
    """A working sound cannot be used: one message naming the setting and the file."""


@dataclasses.dataclass(frozen=True)
class Sound:
    name: str           # hearing | tool | tool_end | thinking | thinking_1 ...
    key: str            # the setting it comes from, for messages: tool_sound, thinking_sound.steps[1] ...
    file: str           # "" for the generated tick
    pitch: float
    level_db: float
    file_key: str = ""  # the settings named in messages (default: <key>.file, <key>.level_db)
    level_key: str = ""

    def keys(self):
        return self.file_key or f"{self.key}.file", self.level_key or f"{self.key}.level_db"


@dataclasses.dataclass(frozen=True)
class Plan:
    """The configured sounds and the rules' numbers, from the settings."""
    sounds: dict                # name -> Sound, in a fixed order (their PIDs follow it)
    think_steps: tuple = ()     # ((after_s, name), ...) from 0.0, increasing
    think_every_s: float = 16.0
    max_queued: int = 3
    end_after_s: float = 4.0
    events: tuple = ()          # the event sounds configured (sound_sets.EVENTS, in that order)

    def lengths(self):
        return {n: length_s(n) for n in self.sounds}


SOUNDS = config.PACKAGE / "sounds"      # the sounds packaged with the line: <name>.ogg, named by their state


def packaged(name, key="tool_sound.file"):
    """-> the path of a packaged sound (`builtin:<name>` in a setting is `name` here). Raises SoundError on an unknown
    name."""
    path = SOUNDS / f"{name}.ogg"
    if not re.fullmatch(r"[a-z0-9-]+", name) or not path.is_file():
        have = ", ".join(sorted(p.stem for p in SOUNDS.glob("*.ogg")))
        raise SoundError(f"{key}: no packaged sound named {name!r} (there are: {have})")
    return path


def resolve(value, key):
    """A file setting -> a path: `builtin:<name>` is the packaged sound, anything else is the user's file as it is."""
    return str(packaged(value[len(config.BUILTIN):], key)) if value.startswith(config.BUILTIN) else value


def _step_path(value, cfg):
    if value.startswith(config.BUILTIN):
        return value
    p = pathlib.Path(value).expanduser()
    if not p.is_absolute():
        p = (pathlib.Path(cfg.source).resolve().parent if cfg.source else pathlib.Path.cwd()) / p
    return str(p)


def _of_set(cfg, section, key, state):
    """A working sound's file setting: the user's when given (in the file or a variable), else the set's (sounds.set)."""
    if (section, key) in getattr(cfg, "given", ()):
        return getattr(getattr(cfg, section), key)
    return config.BUILTIN + SS.name(cfg.sounds.set, state)


def plan_of(cfg):
    """-> Plan from a configuration. Raises SoundError on a step that is not one."""
    h, t, k = cfg.hearing_sound, cfg.tool_sound, cfg.thinking_sound
    sounds = {}
    if h.on:
        sounds["hearing"] = Sound("hearing", "hearing_sound", resolve(_of_set(cfg, "hearing_sound", "file", "hearing"),
                                                                      "hearing_sound.file"), h.pitch_semitones, h.level_db)
    if t.on:
        sounds["tool"] = Sound("tool", "tool_sound", resolve(_of_set(cfg, "tool_sound", "file", "tool"), "tool_sound.file"),
                               t.pitch_semitones, t.level_db)
        end = _of_set(cfg, "tool_sound", "end_file", "tool_end")
        if end:
            sounds["tool_end"] = Sound("tool_end", "tool_sound", resolve(end, "tool_sound.end_file"), 0.0,
                                       t.end_level_db, "tool_sound.end_file", "tool_sound.end_level_db")
    if t.max_queued < 0:
        raise SoundError(f"tool_sound.max_queued: expected 0 or more, got {t.max_queued}")
    steps = []
    if k.on:
        sounds["thinking"] = Sound("thinking", "thinking_sound", resolve(_of_set(cfg, "thinking_sound", "file", "thinking"),
                                                                         "thinking_sound.file"), k.pitch_semitones, k.level_db)
        steps.append((0.0, "thinking"))
        if len(k.steps) > MAX_STEPS:
            raise SoundError(f"thinking_sound.steps: at most {MAX_STEPS} steps, got {len(k.steps)}")
        given = k.steps
        if ("thinking_sound", "steps") not in getattr(cfg, "given", ()):     # (the default steps: the set's sounds)
            given = [dict(st, file=config.BUILTIN + SS.name(cfg.sounds.set, f"thinking_{i}"))
                     for i, st in enumerate(given, 1)]
        for i, st in enumerate(given, 1):
            key = f"thinking_sound.steps[{i}]"
            extra = set(st) - {"after_s", "file", "level_db", "pitch_semitones"}
            if extra:
                raise SoundError(f"{key}: unknown key {sorted(extra)[0]} (a step has after_s, file, level_db, "
                                 "pitch_semitones)")
            after, f = st.get("after_s"), st.get("file")
            if not isinstance(after, (int, float)) or isinstance(after, bool) or after <= steps[-1][0]:
                raise SoundError(f"{key}: after_s must be a number of seconds, more than the step before's "
                                 f"({steps[-1][0]}), got {after!r}")
            if not isinstance(f, str) or not f.strip():
                raise SoundError(f"{key}: file is required (a sound file)")
            num = {}
            for n, d in (("level_db", k.level_db), ("pitch_semitones", 0.0)):
                v = st.get(n, d)
                if not isinstance(v, (int, float)) or isinstance(v, bool):
                    raise SoundError(f"{key}: {n} must be a number, got {v!r}")
                num[n] = float(v)
            name = f"thinking_{i}"
            sounds[name] = Sound(name, key, resolve(_step_path(f, cfg), f"{key}.file"), num["pitch_semitones"],
                                 num["level_db"])
            steps.append((float(after), name))
    e = cfg.event_sound
    bad = [x for x in e.states if x not in SS.EVENTS]
    if bad:
        raise SoundError(f"event_sound.states: no event {bad[0]!r} (there are: {', '.join(SS.EVENTS)})")
    events = tuple(x for x in SS.EVENTS if x in e.states) if e.on else ()
    for x in events:
        f = getattr(e, x) or config.BUILTIN + SS.name(cfg.sounds.set, x)
        sounds[x] = Sound(x, "event_sound", resolve(f, f"event_sound.{x}"), 0.0, getattr(e, f"{x}_level_db"),
                          f"event_sound.{x}", f"event_sound.{x}_level_db")
    return Plan(sounds, tuple(steps), k.every_s, t.max_queued, t.end_after_s, events)


@lru_cache(maxsize=1)
def plan():
    """The plan of the configuration in use (config.settings())."""
    return plan_of(config.settings())


def names():
    return list(plan().sounds)


def pid(name):
    return PID0 + names().index(name)


def tick(rate=RATE):
    """The default sound: one soft tick, noise between TICK_LO and TICK_HI with a fast decay (no pitch, no tone)."""
    n = int(rate * TICK_S)
    noise = np.random.default_rng(_SEED).standard_normal(n * 4)
    spec = np.fft.rfft(noise)
    f = np.fft.rfftfreq(len(noise), 1 / rate)
    spec[(f < TICK_LO) | (f > TICK_HI)] = 0
    x = np.fft.irfft(spec, len(noise))[:n]
    t = np.arange(n) / rate
    env = np.exp(-t / TICK_DECAY_S)
    a = max(1, int(rate * 0.0005))
    env[:a] *= np.linspace(0, 1, a)
    return (x * env).astype(np.float32)


def pitched(x, semitones):
    """Play a sound `semitones` higher (lower when negative) the way a tape played faster (slower) is: pitch and speed
    change together, so lower is also longer. Linear interpolation; a band above the new Nyquist cannot occur when
    lowering."""
    if not semitones:
        return x
    f = 2 ** (semitones / 12)
    n = max(1, int(round(len(x) / f)))
    return np.interp(np.arange(n) * f, np.arange(len(x)), x).astype(np.float32)


def decode(path, rate=RATE, key="tool_sound.file"):
    """A sound file -> float32 mono at `rate`, by PyAV (ffmpeg's decoders, bundled) on this machine. Raises SoundError with
    a plain reason."""
    import av
    p = pathlib.Path(path)
    if not p.is_file():
        raise SoundError(f"{key}: no such file: {p}")
    parts, total = [], 0
    try:
        with av.open(str(p)) as container:
            if not container.streams.audio:
                raise ValueError("no audio stream")
            resampler = av.AudioResampler(format="flt", layout="mono", rate=rate)
            for frame in container.decode(container.streams.audio[0]):
                for out in resampler.resample(frame):
                    parts.append(out.to_ndarray().reshape(-1))
                    total += len(parts[-1])
                if total > rate * 30:
                    raise SoundError(f"{key}: {p} is longer than 30 s")
            parts += [f.to_ndarray().reshape(-1) for f in resampler.resample(None)]
    except (av.error.FFmpegError, ValueError, OSError):
        raise SoundError(f"{key}: {p} is not a sound ffmpeg can read") from None
    x = np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, np.float32)
    if len(x) < rate // 100:
        raise SoundError(f"{key}: {p} is not a sound ffmpeg can read")
    if not np.any(np.abs(x) > 1e-4):
        raise SoundError(f"{key}: {p} is silent")
    if len(x) > rate * 30:
        raise SoundError(f"{key}: {p} is longer than 30 s")
    return x


def render(sound, rate=RATE):
    """A Sound -> int16 at `rate`, its peak at its level_db: its file, else the generated default."""
    x = pitched(decode(sound.file, rate, sound.keys()[0]) if sound.file else tick(rate), sound.pitch)
    x = x / (float(np.max(np.abs(x))) or 1.0) * 10 ** (sound.level_db / 20)
    return (np.clip(x, -1, 1) * 32767).astype("<i2")


@lru_cache(maxsize=64)
def sample(name, rate=RATE):
    """A configured sound as int16 at `rate`."""
    return render(plan().sounds[name], rate)


def length_s(name, rate=RATE):
    return len(sample(name, rate)) / rate


def voice_confidence(pcm16k, vad=None):
    """The highest voice confidence the line's own detector (Silero, through its turn detector) gives a sound, and whether
    a turn of the caller's would open on it."""
    from . import ears as E
    if vad is not None and hasattr(vad, "reset_states"):
        vad.reset_states()
    det = E.TurnDetector(vad=vad)
    top, opened = 0.0, False
    x = np.concatenate([pcm16k, pcm16k])            # (twice: the detector's state carries over from one play to the next)
    for i in range(0, len(x) - 640 + 1, 640):
        opened |= any(e[0] == "start" for e in det.feed(x[i:i + 640].tobytes(), i / 16000))
        top = max(top, det.conf)
    return top, opened


def check_not_speech(name, vad=None):
    """At the line's start: a sound at its level must not be taken for the caller's voice. -> its top confidence, or SoundError."""
    from . import ears as E
    s = plan().sounds[name]
    top, opened = voice_confidence(sample(name, 16000), vad=vad)
    if opened or top >= E.VAD_ON:
        level = s.keys()[1]
        raise SoundError(f"{level} = {s.level_db}: at this level the line's voice detector takes the sound for speech "
                         f"(confidence {top:.2f}, speech from {E.VAD_ON}); lower {level} or choose another sound")
    return top


def load(check=True):
    """At the start of the line (check=True) or the leg: every configured sound decoded and, for the line, checked. ->
    {name: top voice confidence (None unchecked)}. Raises SoundError."""
    vad = None
    if check:
        from pipecat.audio.vad.silero import SileroVADAnalyzer
        vad = SileroVADAnalyzer(sample_rate=16000)
        vad.set_sample_rate(16000)
    return {n: (check_not_speech(n, vad=vad) if check else (sample(n), None)[1]) for n in plan().sounds}


def allowed(*, floor_open, speaking, caller_open, caller_quiet_s, caller_hold_s=None):
    """Pure: is the floor quiet enough for a working sound? Nothing of the line's voice in the mouth, waiting or still
    sounding, no voice of the caller's (`caller_open`: the caller's turn is open) and none in the last floor.quiet_after_caller_s."""
    hold = QUIET_AFTER_CALLER_S if caller_hold_s is None else caller_hold_s
    return bool(floor_open and not speaking and not caller_open and caller_quiet_s >= hold)


class Conductor:
    """Pure: which working sound plays when, and when one is stopped (the rules in the module's docstring).
    step(now, quiet=, hearing=, tool_starts=, tools_running=, thinking=, events=) -> ("play" | "stop", name) or None.
    events: {event: how many so far} (cumulative, like tool_starts): each new one is one play of its sound."""

    def __init__(self, lengths, *, think_steps=((0.0, "thinking"),), think_every_s=16.0, max_queued=3,
                 end_after_s=4.0, gap_s=GAP_S, stale_s=STALE_S):
        self.lengths = dict(lengths)
        self.think_steps = tuple((a, n) for a, n in think_steps if n in self.lengths)
        self.every_s, self.max_queued, self.end_after_s = think_every_s, max_queued, end_after_s
        self.gap_s, self.stale_s = gap_s, stale_s
        self.playing = None             # (name, started, ends) of the sound sounding now
        self.last_end = -1e9            # when the last sound ended or was stopped
        self.last_work = -1e9           # when the last tool or thinking sound started
        self.hear_due = None            # when a hearing sound became due
        self.was_hearing = False
        self.tool_seen = None           # tool calls started, as last seen (None: not yet: the call's start is the base)
        self.tool_q = []                # when each waiting tool sound became due
        self.skipped = 0                # tool sounds skipped (more than max_queued waiting)
        self.tool_since = None          # when the tool calls now running began
        self.end_due = None
        self.work_since = None          # when the work (thinking or tool calls, without a break) began
        self.think_due = None
        self.plays = []                 # [(started, name)]
        self.event_seen = None          # {event: count} as last seen (None: not yet: the call's start is the base)
        self.event_q = []               # [(due, event)] waiting, oldest first

    @classmethod
    def of(cls, p, lengths):
        return cls(lengths, think_steps=p.think_steps, think_every_s=p.think_every_s, max_queued=p.max_queued,
                   end_after_s=p.end_after_s)

    def sounding(self, now):
        return self.playing is not None and now < self.playing[2]

    def thinking_sound(self, now):
        """The thinking sound for now: the last step whose after_s has passed since the work began."""
        since = now - (self.work_since if self.work_since is not None else now)
        name = None
        for after, n in self.think_steps:
            if since >= after:
                name = n
        return name

    def _play(self, now, name):
        self.playing = (name, now, now + self.lengths[name])
        self.plays.append((now, name))
        return ("play", name)

    def step(self, now, *, quiet, hearing=False, tool_starts=0, tools_running=False, thinking=False, events=None):
        # what became due
        events = dict(events or {})
        if self.event_seen is None:
            self.event_seen = events
        for ev, n in events.items():
            for _ in range(max(0, n - self.event_seen.get(ev, 0))):
                if ev in self.lengths and len(self.event_q) < MAX_EVENTS:
                    self.event_q.append((now, ev))
        self.event_seen = events
        if hearing and not self.was_hearing and "hearing" in self.lengths:
            self.hear_due = now
        self.was_hearing = hearing
        if self.tool_seen is None:
            self.tool_seen = tool_starts
        new, self.tool_seen = max(0, tool_starts - self.tool_seen), tool_starts
        for _ in range(new):
            if "tool" not in self.lengths:
                break
            if len(self.tool_q) < self.max_queued + (0 if self.sounding(now) else 1):
                self.tool_q.append(now)
            else:
                self.skipped += 1
        if tools_running and self.tool_since is None:
            self.tool_since = now
        elif not tools_running and self.tool_since is not None:
            if "tool_end" in self.lengths and now - self.tool_since >= self.end_after_s:
                self.end_due = now
            self.tool_since = None
        if thinking or tools_running:
            if self.work_since is None:
                self.work_since = now
        else:
            self.work_since = None
        if thinking and self.think_steps:
            if self.think_due is None:
                self.think_due = max(now, self.last_work + self.every_s)
        else:
            self.think_due = None
        # what is stale
        self.tool_q = [t for t in self.tool_q if now - t <= self.stale_s]
        self.event_q = [(t, ev) for t, ev in self.event_q if now - t <= EVENT_STALE_S]
        if self.hear_due is not None and now - self.hear_due > self.stale_s:
            self.hear_due = None
        if self.end_due is not None and now - self.end_due > self.stale_s:
            self.end_due = None
        # the sound sounding
        if self.playing is not None and now >= self.playing[2]:
            self.last_end, self.playing = self.playing[2], None
        if not quiet:
            if self.playing is not None:
                name, self.playing, self.last_end = self.playing[0], None, now
                return ("stop", name)
            return None
        if self.playing is not None or now < self.last_end + self.gap_s:
            return None
        # what plays next
        if self.hear_due is not None:
            self.hear_due = None
            return self._play(now, "hearing")
        if hearing:
            return None             # (the caller's words are being read: the hearing sound only)
        if self.event_q:
            return self._play(now, self.event_q.pop(0)[1])
        if self.tool_q:
            self.tool_q.pop(0)
            self.last_work = now
            return self._play(now, "tool")
        if self.end_due is not None:
            self.end_due = None
            return self._play(now, "tool_end")
        if self.think_due is not None and now >= self.think_due:
            self.last_work, self.think_due = now, now + self.every_s
            return self._play(now, self.thinking_sound(now))
        return None


class OneShot:
    """The leg's side: one play of a working sound at a time, only in frames with no voice. take(n) -> int16 samples or
    None. stop() fades what is sounding over one frame; hush() stops it at once (a sentence of the line's takes the track)."""

    def __init__(self, rate=RATE, samples=None):
        self.samples = {n: sample(n, rate) for n in names()} if samples is None else samples
        self.cur, self.pos, self.on, self.fading = None, 0, False, False

    def play(self, name):
        if name in self.samples:
            self.cur, self.pos, self.on, self.fading = self.samples[name], 0, True, False

    def stop(self):
        if self.on:
            self.on, self.fading = False, True

    def hush(self):
        self.on, self.fading = False, False

    def take(self, n):
        if self.cur is None or not (self.on or self.fading):
            return None
        out = np.zeros(n, np.int16)
        m = min(n, len(self.cur) - self.pos)
        if m > 0:
            out[:m] = self.cur[self.pos:self.pos + m]
            self.pos += m
        if self.fading:
            self.fading = False
            return (out * np.linspace(1, 0, n)).astype(np.int16)
        if self.pos >= len(self.cur):
            self.on = False
        return out
