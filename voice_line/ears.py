"""The ears: when the caller starts and stops (Silero VAD + Smart Turn v3), and a transcriber that is
not allowed to invent words (faster-whisper on this machine's CPU, no key).

The rule this module enforces in code: a transcript is one of
  ok       the caller's words, confident enough to act on;
  unsure   something was said but the recogniser is not sure what: the call says "I didn't catch that" and nothing is relayed;
  nothing  no speech in it (a cough, a click, room noise): ignored silently.
`Heard.relayable` is True only for `ok`; the call refuses to pass anything else on.
"""
from __future__ import annotations

import asyncio
import dataclasses
import os
import re
import threading
import time
import zlib

import numpy as np

from . import config

RATE = 16000
WIN = 512                       # Silero's window at 16 kHz (32 ms)
WIN_SECS = WIN / RATE

CFG = config.settings()
VAD_ON = CFG.hearing.vad_on
VAD_ON_WHILE_VOICE = CFG.hearing.vad_on_voice    # while our voice plays: harder to trigger
START_SECS = CFG.hearing.start_s
# THE END OF THE CALLER'S TURN (2026-11-28). A pause is a turn's end only when it has lasted: Smart Turn alone at 0.35 s ended 328
# of 378 turns in the call journal, and in 34% of those the caller went on within 1.5 s (11-25..28); LiveKit's eot-bench gives Smart
# Turn v3.2 a 46.8% false cut-off at a 300 ms pause, 22.9% at 600 ms. Now Smart Turn is asked twice:
#   at FAST_ASK_SECS a SHORT sound (under FAST_VOICED_SECS) ends if Smart Turn is sure (FAST_PROB): "Stop.", "Go on.";
#   at HOLD_SECS any turn ends if Smart Turn calls it complete;
#   otherwise the turn ends after MAX_PAUSE_SECS of silence, LONG_MAX_PAUSE_SECS once the caller has spoken LONG_VOICED_SECS.
# Design rule: the silence that ends a turn whatever Smart Turn says is 0.6 s, for short and long turns
# alike (it was 1.4 s, and 2.2 s for a long turn). A pause mid-thought may now end the caller's turn; the caller can speak over me at any time
# and I stop. Smart Turn's asks are unchanged (the second ask at HOLD_SECS falls after the 0.6 s end, so it no longer fires).
PAUSE_SECS = CFG.hearing.pause_s               # first ask (the fast path for short sounds)
HOLD_SECS = CFG.hearing.hold_s                 # second ask: any complete turn ends here
FAST_PROB = CFG.hearing.fast_prob
# The early end (2026-12-03): from EARLY_END_SECS of silence the model is asked every EARLY_END_EVERY_SECS until PAUSE_SECS;
# a turn it is sure of (EARLY_END_PROB) ends there. Under it nothing changes: the asks above and MAX_PAUSE_SECS end it.
EARLY_END_SECS = CFG.hearing.early_end_s
EARLY_END_EVERY_SECS = CFG.hearing.early_end_every_s
EARLY_END_PROB = CFG.hearing.early_end_prob
EARLY_END_MAX_VOICE_SECS = CFG.hearing.early_end_max_voice_s
# (2026-12-04) the early end's voice limit counts the caller's stretch of talk, as the floor's long quiet does: a turn that starts
# within this of the last one's last voice continues it (an answer of several sentences is not ended at each of them)
STRETCH_GAP_SECS = CFG.floor.long_turn_quiet_s
FAST_VOICED_SECS = 1.5
MAX_PAUSE_SECS = CFG.hearing.max_pause_s       # silence that ends a turn whatever Smart Turn says
LONG_VOICED_SECS = 4.0
LONG_MAX_PAUSE_SECS = CFG.hearing.long_max_pause_s
SOFT_TURN_SECS = CFG.hearing.soft_turn_s               # past this, the recording is split at the caller's next pause of SPLIT_PAUSE_SECS (not mid-word at 28 s)
SPLIT_PAUSE_SECS = CFG.hearing.split_pause_s
PREROLL_SECS = 0.4
MAX_TURN_SECS = CFG.hearing.max_turn_s                # Moonshine was trained on clips up to 30 s

ENGINE = CFG.hearing.engine                           # parakeet (default) | moonshine | whisper
MOONSHINE_SIZE = CFG.hearing.moonshine_size
WHISPER_MODEL = CFG.hearing.whisper_model
# gates (see transcribe()): measured on this machine, NOTES-voice-prototype.md
MIN_LOGPROB = CFG.hearing.min_logprob            # mean token log-probability (3 words or more)
MIN_LOGPROB_SHORT = CFG.hearing.min_logprob_short # one or two words ("Stop." scores -0.75 to -0.86 clean)
LOW_TOKEN_LOGPROB = -1.6                                                     # a token the model gave under 20 %
MAX_LOW_SHARE = CFG.hearing.max_low_share         # share of guessed tokens/words that means `unsure`
MAX_NO_SPEECH = CFG.hearing.max_no_speech
MAX_COMPRESSION = 2.4
MIN_WORD_PROB = CFG.hearing.min_word_prob        # share of words below this decides `unsure`
# What Whisper writes when it is handed noise or silence (its training captions). Never the caller's words on a call.
_STOCK = re.compile(r"^(thanks? (you )?(for watching|for listening)|thank you( very much)?|please subscribe|subtitles by.*|"
                    r"you|bye|\.+|so|okay|oh|uh+|um+|hmm+|mm+|i'm sorry)[.!?, ]*$", re.I)


@dataclasses.dataclass
class Heard:
    text: str
    verdict: str            # ok | unsure | nothing
    why: str
    secs: float             # length of the audio
    speech_secs: float      # of which the VAD called speech
    stt_secs: float = 0.0
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    low_words: list | None = None

    @property
    def relayable(self):
        return self.verdict == "ok" and bool(self.text.strip())


class Ears:
    """The recogniser, loaded once. transcribe() is blocking: call it in an executor.

    Default: Moonshine base (moonshine.py), which encodes only what was said: 0.05-0.5 s per turn on this machine.
    hearing.engine = "whisper": faster-whisper (0.6-2.5 s per turn here: it always encodes 30 s). Measured 2026-11-12."""

    def __init__(self, engine=ENGINE, model=None):
        self.engine = engine
        self.model_name = ("parakeet tdt int8" if engine == "parakeet"
                           else f"moonshine {MOONSHINE_SIZE}" if engine == "moonshine"
                           else f"whisper {model or WHISPER_MODEL}")
        self._whisper_name = model or WHISPER_MODEL
        self._model = None
        self._lock = threading.Lock()
        self.load_secs = None

    def load(self):
        with self._lock:
            if self._model is None:
                t0 = time.monotonic()
                if self.engine == "moonshine":
                    from . import moonshine
                    self._model = moonshine.Moonshine(MOONSHINE_SIZE, threads=CFG.hearing.moonshine_threads).load()
                    self._model.transcribe(np.zeros(RATE, dtype=np.float32))        # first run allocates
                else:
                    from faster_whisper import WhisperModel
                    self._model = WhisperModel(self._whisper_name, device="cpu", compute_type="int8",
                                               cpu_threads=CFG.hearing.whisper_threads)
                self.load_secs = time.monotonic() - t0
        return self._model

    def _recognise(self, x):
        """-> (text, mean log-probability, no-speech probability or None, compression ratio, [low-confidence words], low_share)."""
        model = self.load()
        if self.engine == "moonshine":
            text, lps = model.transcribe(x)
            if not text:
                return "", None, None, 0.0, [], 0.0
            raw = text.encode()
            comp = len(raw) / max(1, len(zlib.compress(raw)))
            low_count = sum(1 for p in lps if p < LOW_TOKEN_LOGPROB)
            low = [f"{low_count} of {len(lps)} tokens"] if low_count else []
            low_share = low_count / max(1, len(lps))
            return text, float(np.mean(lps)) if lps else None, None, comp, low, low_share
        from . import vocab
        prompt = vocab.prompt_default() or None
        with self._lock:
            segs, _ = model.transcribe(x, language="en", beam_size=1, temperature=0.0, condition_on_previous_text=False,
                                       initial_prompt=prompt,
                                       vad_filter=False, word_timestamps=True, no_speech_threshold=None, log_prob_threshold=None,
                                       compression_ratio_threshold=None)
            segs = list(segs)
        text = " ".join(s.text.strip() for s in segs).strip()
        if not segs or not text:
            return "", None, None, 0.0, [], 0.0
        dur = sum(max(0.0, s.end - s.start) for s in segs) or 1e-6
        logp = sum(s.avg_logprob * max(0.0, s.end - s.start) for s in segs) / dur
        words = [w for s in segs for w in (s.words or [])]
        low = [w.word.strip() for w in words if w.probability < MIN_WORD_PROB]
        low_share = len(low) / max(1, len(words))
        return text, logp, max(s.no_speech_prob for s in segs), max(s.compression_ratio for s in segs), low, low_share

    def transcribe(self, pcm: bytes, speech_secs: float) -> Heard:
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        secs = len(x) / RATE
        if speech_secs < 0.2 or secs < 0.3:
            return Heard("", "nothing", f"only {speech_secs:.2f} s of speech", secs, speech_secs)
        t0 = time.monotonic()
        res = self._recognise(x)
        if len(res) == 6:
            text, logp, nsp, comp, low, low_share = res
        else:
            text, logp, nsp, comp, low = res
            low_share = 0.0
        stt = time.monotonic() - t0
        if not text:
            return Heard("", "nothing", "the recogniser found no words", secs, speech_secs, stt)
        h = Heard(text, "ok", "", secs, speech_secs, stt, None if logp is None else round(logp, 3), None if nsp is None else round(nsp, 3), low)
        n_words = len(re.findall(r"[\w']+", text))
        short = n_words <= 2
        floor = MIN_LOGPROB_SHORT if short else MIN_LOGPROB
        # --- nothing: the recogniser's own no-speech signal, or its stock captions on little sound
        if nsp is not None and nsp > MAX_NO_SPEECH and (logp or 0) < -0.5:
            h.verdict, h.why = "nothing", f"no-speech probability {nsp:.2f} with log-probability {logp:.2f}"
        elif _STOCK.match(text) and (speech_secs < 0.6 or (logp or 0) < -0.5 or (nsp or 0) > 0.3):
            h.verdict, h.why = "nothing", "a stock caption on very little speech"
        # --- unsure: said something, but not reliably recognised
        elif logp is not None and logp < floor:
            h.verdict, h.why = "unsure", f"low confidence (mean log-probability {logp:.2f} < {floor})"
        elif comp > MAX_COMPRESSION:
            h.verdict, h.why = "unsure", f"repeating text (compression ratio {comp:.1f})"
        elif n_words > max(3.0, speech_secs * 6.5):
            h.verdict, h.why = "unsure", f"{n_words} words in {speech_secs:.1f} s of speech: more than a person says"
        elif not short and low_share > MAX_LOW_SHARE:
            h.verdict, h.why = "unsure", f"{round(low_share * 100)} % of it is guesswork"
        return h

    @staticmethod
    def with_holes(h: Heard, missing_ms: float):
        """The audio of this turn had holes (the capture lost blocks): whatever the recogniser wrote is not the caller's words."""
        if h.verdict == "ok":
            h.verdict, h.why = "unsure", f"{round(missing_ms)} ms of this turn's audio never arrived from the microphone"
        return h


class TurnDetector:
    """PCM in (any chunking) -> events, by Silero VAD and Smart Turn v3.

    feed() returns a list of events:
      ("start", t)                         the caller started speaking (confirmed after START_SECS of voice)
      ("pause", audio_bytes, kind)         silence: the caller asks Smart Turn and answers with pause_verdict(). kind is
                                           "early" (from early_end_s, every early_end_every_s, before pause_s), "first"
                                           (pause_s) or "hold" (hold_s)
      ("end", audio_bytes, speech_secs, t_speech_end, why)   the turn is over
    `t` values are on the caller's clock: the arrival time of the audio that held the last voiced window.
    """

    def __init__(self, vad=None):
        if vad is None:
            from pipecat.audio.vad.silero import SileroVADAnalyzer
            vad = SileroVADAnalyzer(sample_rate=RATE)
            vad.set_sample_rate(RATE)      # the analyzer refuses audio until its rate is set (Pipecat does this at StartFrame)
        self.vad = vad
        self.voice_playing = False      # set by the call: raises the bar while our own voice is audible
        # per-call settings (mode=best changes them; the defaults are the module's)
        self.start_secs, self.start_secs_voice = START_SECS, START_SECS
        self.pause_secs, self.max_pause_secs = PAUSE_SECS, MAX_PAUSE_SECS
        self.hold_secs = HOLD_SECS
        self.early_end_secs, self.early_end_every = EARLY_END_SECS, EARLY_END_EVERY_SECS
        self.early_end_prob = EARLY_END_PROB
        self.early_end_max_voice = EARLY_END_MAX_VOICE_SECS
        self.vad_on_voice = VAD_ON_WHILE_VOICE
        self.buf = b""
        self.pre = b""
        self.turn = None                # bytes of the open turn (pre-roll included)
        self.voiced = 0                 # consecutive voiced windows while idle
        self.speech_wins = 0
        self.silence = 0.0
        self.asked = 0                  # Smart Turn asked this many times in this pause (0, 1 at pause_secs, 2 at hold_secs)
        self.next_early = 0.0           # the silence of the next early ask in this pause (0: none asked yet)
        self.asking = None              # the kind of the last ask reported ("early" | "first" | "hold")
        self.quiet_confs = []           # the voice activity of each window of the current silence (the early reading's tail)
        self.ended_quiet = []           # the same, of the turn that ended last (read by the early reading at the end)
        # the caller's stretch of talk: voice of the turns before this one that followed each other with gaps under STRETCH_GAP_SECS
        self.stretch_secs, self.last_end_t = 0.0, None
        self.last_voice_t = None
        self.conf = 0.0

    def reset(self):
        self.turn, self.voiced, self.speech_wins, self.silence, self.asked = None, 0, 0, 0.0, 0
        self.next_early, self.asking, self.quiet_confs = 0.0, None, []

    @property
    def open(self):
        return self.turn is not None

    def feed(self, pcm: bytes, t: float, conf: float | None = None):
        out = []
        self.buf += pcm
        n_windows = len(self.buf) // (WIN * 2)
        preroll_bytes = int(PREROLL_SECS * RATE) * 2
        for i in range(n_windows):
            w = self.buf[i * WIN * 2:(i + 1) * WIN * 2]
            # this window ended (n_windows - 1 - i) windows before the newest audio arrived
            wt = t - (n_windows - 1 - i) * WIN_SECS
            if conf is not None and n_windows == 1:
                c = float(conf)
            else:
                c = float(np.asarray(self.vad.voice_confidence(w)).reshape(-1)[0])
            self.conf = c
            on = c >= (self.vad_on_voice if self.voice_playing else VAD_ON)
            if self.turn is None:
                if not isinstance(self.pre, bytearray):
                    self.pre = bytearray(self.pre)
                self.pre.extend(w)
                if len(self.pre) > preroll_bytes:
                    del self.pre[:-preroll_bytes]
                self.voiced = self.voiced + 1 if on else 0
                start_secs = self.start_secs_voice if self.voice_playing else self.start_secs
                if self.voiced * WIN_SECS >= start_secs - 1e-6:
                    self.turn, self.pre = self.pre, bytearray()
                    self.speech_wins, self.silence, self.asked, self.last_voice_t = self.voiced, 0.0, 0, wt
                    self.next_early, self.quiet_confs = 0.0, []
                    self.voiced = 0
                    start_t = wt - self.speech_wins * WIN_SECS
                    self.begin_stretch(start_t)
                    out.append(("start", start_t))
                continue
            if not isinstance(self.turn, bytearray):
                self.turn = bytearray(self.turn)
            self.turn.extend(w)
            if on:
                self.speech_wins += 1
                self.silence, self.asked, self.last_voice_t = 0.0, 0, wt
                self.next_early, self.quiet_confs = 0.0, []
            else:
                self.silence += WIN_SECS
                self.quiet_confs.append(c)
                limit = self.max_pause_secs
                if self.speech_wins * WIN_SECS >= LONG_VOICED_SECS:
                    limit = max(limit, LONG_MAX_PAUSE_SECS)
                if self.silence >= limit - 1e-6:
                    out.append(self._end(f"{round(limit, 2)} s of silence"))
                elif len(self.turn) / 2 / RATE >= SOFT_TURN_SECS and self.silence >= SPLIT_PAUSE_SECS - 1e-6:
                    out.append(self._end("the turn reached its longest length (split at the caller's pause)"))
                elif self.asked == 0 and self.silence >= self.pause_secs - 1e-6:
                    self.asked, self.asking = 1, "first"
                    out.append(("pause", bytes(self.turn), "first"))
                elif self.asked == 1 and self.silence >= self.hold_secs - 1e-6:
                    self.asked, self.asking = 2, "hold"
                    out.append(("pause", bytes(self.turn), "hold"))
                elif (self.asked == 0 and self.early_end_secs > 0 and self.silence < self.pause_secs - 1e-6
                      and self.stretch_secs + self.speech_wins * WIN_SECS <= self.early_end_max_voice + 1e-6
                      and self.silence >= max(self.early_end_secs, self.next_early) - 1e-6):
                    again = self.early_end_every if self.early_end_every > 0 else float("inf")    # (0: asked once)
                    self.next_early, self.asking = self.silence + max(WIN_SECS, again), "early"
                    out.append(("pause", bytes(self.turn), "early"))
            if self.turn is not None and len(self.turn) / 2 / RATE >= MAX_TURN_SECS:
                out.append(self._end("the turn reached its longest length"))
        self.buf = self.buf[n_windows * WIN * 2:]
        return out

    def begin_stretch(self, start_t):
        """A turn of the caller's opens at start_t (by the detector, or by the gate over my voice): it continues the caller's stretch of talk
        if it starts within STRETCH_GAP_SECS of the last turn's last voice, else a new stretch begins."""
        if self.last_end_t is None or start_t - self.last_end_t > STRETCH_GAP_SECS:
            self.stretch_secs = 0.0

    def pause_verdict(self, complete: bool, prob=None):
        """Smart Turn's answer for the pause just reported. Returns an ("end", ...) event or None (keep listening)."""
        if self.turn is not None and self.asking == "early" and not self.asked:
            if self.silence < self.early_end_secs - 1e-6:
                return None             # the caller started again while the model was thinking
            if complete and prob is not None and prob >= self.early_end_prob:
                return self._end(f"smart turn: complete early (p={prob:.2f}, {self.silence:.2f} s of silence)")
            return None                 # unsure: the asks at pause_s and the silence wait decide, as before
        if self.turn is None or not self.asked or self.silence < self.pause_secs - 1e-6:
            return None                 # the caller started again while the model was thinking
        if self.asked == 1 and not (prob is not None and prob >= FAST_PROB):
            return None                 # the first ask ends a turn Smart Turn is sure of (round 6: any length); the rest wait
        if complete:
            return self._end("smart turn: complete" + (f" (p={prob:.2f})" if prob is not None else ""))
        return None

    def _end(self, why):
        audio = bytes(self.turn) if self.turn is not None else b""
        wins, t_end = self.speech_wins, self.last_voice_t
        self.ended_quiet = self.quiet_confs
        self.stretch_secs, self.last_end_t = self.stretch_secs + wins * WIN_SECS, t_end
        self.reset()
        # (2026-12-04) the next turn's pre-roll runs on from this one's end: a turn that ends early (after 0.2 s of
        # silence) may be followed by the caller's voice within a few windows, and that voice's soft onset lies in this turn's tail
        self.pre = bytearray(audio[-int(PREROLL_SECS * RATE) * 2:])
        return ("end", audio, wins * WIN_SECS, t_end, why)


class SmartTurn:
    """Smart Turn v3 (Pipecat's local model), asked directly: is this audio a finished thought?"""

    def __init__(self):
        self._m = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._m is None:
                from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
                self._m = LocalSmartTurnAnalyzerV3(sample_rate=RATE)
        return self._m

    def complete(self, pcm: bytes):
        """-> (bool, probability). Blocking (tens of ms)."""
        m = self.load()
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        with self._lock:
            r = m._predict_endpoint(x)
        return bool(r.get("prediction", 0) == 1), float(r.get("probability", 0.0))


async def in_thread(fn, *a):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *a)
