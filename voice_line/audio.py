"""The audio shell. Sound in, sound out, and nothing else: it turns the microphone into the core's sound inputs and the core's
speech effects into audio. It holds no conversation state and never looks at a word.

    microphone frame -> echo canceller + sound gate + voice activity + Smart Turn + two recognisers
                     -> CallerVoiceOn | CallerVoiced(secs) | CallerTurnEnd(verified) | HearingUncertain(private evidence)
    Say | CloseSpeech | Cut | Duck | Unduck -> one continuous voice stream per turn, streamed to the page
    the page's reports (playing, played) -> PiecePlaying | PiecePlayed

The parts are proven sound parts, used as parts: frames (capture), ears (Silero, Smart Turn, Moonshine), voice
(Parakeet, the AEC3 echo canceller, Pocket TTS), gate (the sound-only gate: is that sound the caller's voice or mine coming back),
speech (one voice stream per utterance). The page protocol is the one the WebRTC leg already speaks."""
from __future__ import annotations

import asyncio
import pathlib
import json
import collections
from dataclasses import dataclass
import math
import os
import re
import statistics
import struct
import threading
import time
import zlib

import numpy as np


from . import config  # noqa: E402
from . import core as C  # noqa: E402
from . import hearing as K  # noqa: E402
from . import frames as A  # noqa: E402
from . import voice as B  # noqa: E402
from . import ears as E  # noqa: E402
from . import gate as G  # noqa: E402
from . import speech as MO  # noqa: E402
from . import first_reading as NF  # noqa: E402
from . import early_read as ER  # noqa: E402
from . import system  # noqa: E402
from . import vocab  # noqa: E402

CFG = config.settings()
CHUNK_MAGIC = 0xFFFFFFFE
VOICE = CFG.speech.voice
MIC_LINE_S = CFG.logging.mic_report_s   # (measure only) one line on what the microphone delivered, this often during a call
PLACED_HOLE_S = 0.05                # (measure only) a gap between two chunks of one sentence counted as a hole (the leg jitters ~20 ms)
VOICE_TAIL = 0.6                    # seconds after my voice stops during which the mic may still hear it
# After my sentence: any reference in the gate's 2 s history counts as "over my voice" (the caller's reply must pass the gate). The
# older rule counted only VOICE_TAIL (round 2: both measured in tools/audio/line_bench.py reply/echo).
TAIL_RULE = "reference"
OWN_WORDS_SECS = 12.0               # a reading over my voice that is a run of what I said this recently is my echo
# A provisional sound over my voice does not lower it (2026-11-28): an earlier leg ducked -15 dB at every one (61 in 48.5 min
# of calls, 20 in 3.8 min of the echo bench with nobody speaking), each an audible dip; a line that never ducked cut 3x less
# often. speech.duck_db (negative) brings the duck back for an experiment.
DUCK_DB = CFG.speech.duck_db
DUCK_GAIN = 10 ** (DUCK_DB / 20)
# (2026-12-05) one voice stream holds its decoder state for this many seconds of speech (0.29 GB for 90 s, made in 0.1-0.3 s);
# a reply longer than STREAM_SECS - 10 s goes on in a new stream (one onset more, inside a long reply)
STREAM_SECS = 45.0
EARS = E.Ears()
SMART = E.SmartTurn()
_SECOND = {}
_SECOND_LOCK = threading.RLock()    # reentrant so partial_reading / keep-warm can non-blocking acquire before second_reading()


class ModelNotLoaded(RuntimeError):
    """A speech model the line needs did not load: the message names the model and where it was looked for."""


def _load(name, fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        raise ModelNotLoaded(f"the line cannot start: the speech model {name} did not load ({type(e).__name__}: {e})") from e


def warm(log=lambda *a: None):
    """Load every model once, off the call path (blocking: run in a thread). A model that does not load raises
    ModelNotLoaded naming it; the server then stops (server.warm_or_stop)."""
    t0 = time.monotonic()
    if E.ENGINE != "parakeet":
        from . import moonshine
        first = (f"Moonshine {E.MOONSHINE_SIZE} ({moonshine.REPO} at {moonshine.REVISION[:8]}, from models.hf_home)"
                 if E.ENGINE == "moonshine" else f"Whisper {E.WHISPER_MODEL}")
        _load(first, EARS.load)
    _load("Smart Turn v3 (in the pipecat-ai package)", SMART.load)
    _load(f"Pocket TTS with the voice {VOICE} (kyutai/pocket-tts-without-voice-cloning, from models.hf_home)",
          lambda: (B.MOUTH.load(VOICE), list(B.MOUTH.generate("Ready.", VOICE))))
    _load("the AEC3 echo canceller (in the livekit package)", B.Echo)
    def _load_parakeet():
        if E.ENGINE == "parakeet" and not B.SECOND_MODEL_DIR.exists():
            raise FileNotFoundError(f"not found at {B.SECOND_MODEL_DIR}")
        second_reading(b"\0\0" * 16000)
        if E.ENGINE == "parakeet" and _SECOND.get("m") is None:
            raise FileNotFoundError(f"Parakeet did not initialize from {B.SECOND_MODEL_DIR}")

    _load(f"Parakeet TDT 0.6B v2 (from models.parakeet_dir, {B.SECOND_MODEL_DIR})", _load_parakeet)
    if PARTIAL_EVERY_S > 0 and E.ENGINE != "parakeet":
        _load(f"{first}, the instance for the page's live words", lambda: partial_reading(b"\0\0" * 16000))
    if CFG.speaker.on:
        gate = speaker_gate(log)
        if gate is not None:
            gate.warm()
    if E.ENGINE == "parakeet":
        log(f"audio ready in {time.monotonic() - t0:.1f} s: ears {'parakeet int8 (solo)' if _SECOND.get('m') else 'off'}, voice pocket-tts {VOICE}")
    else:
        log(f"audio ready in {time.monotonic() - t0:.1f} s: ears {EARS.model_name}, second ears {'parakeet int8' if _SECOND.get('m') else 'off'}, voice pocket-tts {VOICE}")


def rewarm(log=lambda *a: None):
    """Loaded recognisers, Smart Turn, Pocket TTS and speaker verification run once lightly when a call starts
    (blocking: run in a thread). After an hour or more with no call the first turn's recognisers took 4-7 s where
    later turns of the same length took under 1 s; this pages the weights back in before the caller speaks."""
    t0 = time.monotonic()
    silence = b"\0\0" * 16000
    try:
        second_reading(silence)
        if E.ENGINE == "whisper":
            segs, _ = EARS.load().transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)
            list(segs)
        elif E.ENGINE == "moonshine":
            EARS.load().transcribe(np.zeros(16000, dtype=np.float32))
        SMART.complete(silence)
        if PARTIAL_EVERY_S > 0 and E.ENGINE == "whisper":
            partial_reading(silence)
        B.MOUTH.touch(VOICE)
        gate = speaker_gate(log)
        if gate is not None:
            gate.warm()
    except Exception as x:  # noqa: BLE001
        log(f"rewarm at call start: {type(x).__name__}")
        return
    log(f"recognisers rewarmed at call start in {time.monotonic() - t0:.2f} s")


def second_reading(pcm):
    """Parakeet's words and its own confidence (mean token log-probability). Blocking."""
    with _SECOND_LOCK:
        if "m" not in _SECOND:
            _SECOND["m"] = None
            if B.SECOND_MODEL_DIR.exists():       # (Parakeet TDT 0.6B v2 from its int8 files: 0.65 GB resident)
                import onnx_asr
                import onnxruntime as ort
                so = ort.SessionOptions()
                so.intra_op_num_threads = CFG.hearing.parakeet_threads
                # (system.onnx_providers: the CPU provider on macOS and Windows, where onnx-asr would pick CoreML or
                # DirectML; Linux keeps onnx-asr's own choice, which is the CPU there)
                pick = {"providers": system.HERE.onnx_providers} if system.HERE.onnx_providers else {}
                _SECOND["m"] = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v2", str(B.SECOND_MODEL_DIR), quantization="int8",
                                                   sess_options=so, **pick).with_timestamps()
        if _SECOND["m"] is None:
            return "", None
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        r = _SECOND["m"].recognize(x, sample_rate=16000)
    lp = getattr(r, "logprobs", None)
    return (getattr(r, "text", "") or "").strip(), (float(np.mean(lp)) if lp is not None and len(lp) else None)


def first_reading(pcm, speech_secs):
    h = EARS.transcribe(pcm, speech_secs)
    return (h.text or "").strip(), h.avg_logprob


FAR_MARGIN_DB = CFG.hearing.far_margin_db  # a turn this much under the caller's own voice level is a distant sound
FAR_MIN_TURNS = 3                   # the caller's level is known after this many of the caller's turns
FAR_KEEP = 20                       # the caller's level: the median of the last this many
OVER_COLD_FLOOR_DB = -32.0          # before caller level is known, drop very faint short bursts over our own playback
OVER_COLD_MAX_SECS = 0.8            # (quiet headsets speaking a real sentence >= 0.8 s still pass)


class CallerLevel:
    """The caller's own voice level: the median voiced loudness (dBFS) of the caller's recent turns the line took, measured on
    clean sound only (never over my voice, whose echo would raise it). A distant voice, a television or people nearby reach the
    phone's microphone well under the caller's own close voice; the voice detector hears speech in them all the same.
    Kept for the process: one caller, one phone."""

    def __init__(self, margin_db=None, min_turns=FAR_MIN_TURNS, keep=FAR_KEEP):
        self.margin_db = FAR_MARGIN_DB if margin_db is None else margin_db
        self.min_turns = min_turns
        self.levels = collections.deque(maxlen=keep)

    def add(self, db):
        if db is not None and math.isfinite(db):
            self.levels.append(float(db))

    def ref(self):
        return statistics.median(self.levels) if len(self.levels) >= self.min_turns else None

    def too_far(self, db):
        r = self.ref()
        return bool(self.margin_db > 0 and r is not None and db is not None and db < r - self.margin_db)


CALLER_LEVEL = CallerLevel()


def voiced_level_db(windows, vad_on=None):
    """Voiced loudness (dBFS) of acoustic-history windows (n, energy, voice confidence): the mean energy of the voiced
    windows (all windows when none is voiced). None for no windows."""
    if not windows:
        return None
    vad_on = E.VAD_ON if vad_on is None else vad_on
    es = [x[1] for x in windows if x[2] >= vad_on] or [x[1] for x in windows]
    return round(10.0 * math.log10(max(sum(es) / len(es), 1e-12)), 1)


SPEAKER = {}


def speaker_gate(log=lambda *a: None):
    """speaker.on: the one speaker-verification gate (speaker.Gate), made on first use; off: None."""
    if not CFG.speaker.on:
        return None
    if "g" not in SPEAKER:
        from . import speaker as SP
        SPEAKER["g"] = SP.Gate(pathlib.Path(CFG.speaker.model).expanduser(), CFG.speaker.voices_dir,
                               pathlib.Path(CFG.line.state_dir).expanduser() / "voices-collect",
                               threshold=CFG.speaker.threshold, min_s=CFG.speaker.min_s, collect=CFG.speaker.collect, log=log)
    return SPEAKER["g"]


PARTIAL_EVERY_S = CFG.hearing.partial_every_s   # a reading of the caller's open turn for the page this often
PARTIAL_SEG_S = 4.0                 # round 6: the turn is read in segments this long; a closed segment's words never change
PARTIAL_PAUSE_S = 0.14              # <= early_read_s so partials never contend with early_read on Moonshine's 6-thread session
PARTIAL_MAX_S = 10.0                # of the last this many seconds (a long turn's page line shows its latest part)
PARTIAL_SLOW_S = 0.35               # solo-Parakeet mode: back off live partial cadence once a partial exceeds this cost
PARTIAL_COOLDOWN_COST_S = 1.5       # solo-Parakeet mode: pause live partials briefly when Parakeet is under CPU/swap pressure
PARTIAL_COOLDOWN_S = 15.0           # pause duration for live partials during Parakeet pressure
KEEP_WARM_S = 45.0                  # during silent stretches of an active call, touch speech weights this often


_PARTIAL = {}
_PARTIAL_LOCK = threading.Lock()


def partial_reading(pcm):
    """Live preview of the caller's open turn for the page only; never admitted.
    With engine = parakeet, reuses Parakeet directly so no Moonshine model is loaded,
    yielding immediately whenever final or early STT already holds Parakeet."""
    if E.ENGINE == "parakeet":
        if not _SECOND_LOCK.acquire(blocking=False):
            return ""
        try:
            text, _ = second_reading(pcm)
        finally:
            _SECOND_LOCK.release()
        return (text or "").strip()
    from . import moonshine
    with _PARTIAL_LOCK:
        if "m" not in _PARTIAL:
            m = moonshine.Moonshine(E.MOONSHINE_SIZE, threads=CFG.hearing.partial_threads)
            main = EARS.load() if E.ENGINE == "moonshine" else None
            if isinstance(main, moonshine.Moonshine) and main.size == m.size:
                # (2026-12-05) the same model's sessions, not a second copy of it (0.47 GB on this machine): onnxruntime runs
                # them from two threads at once; this instance keeps its own lock, so a partial never waits for the final
                # reading or holds it
                m.enc, m.dec, m.tok = main.enc, main.dec, main.tok
            _PARTIAL["m"] = m.load()
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        text, _ = _PARTIAL["m"].transcribe(x)
    return (text or "").strip()


NEAR_VAD = 0.8                      # the canceller output's voice confidence
NEAR_RESID_DB = 6.0                 # the canceller removed less than this of the window (round 2: echo median 35.8 dB, the caller's ~0)
NEAR_FLOOR = 10 ** (-60 / 10)       # and the canceller output is above -60 dBFS
NEAR_WINS = 6                       # consecutive windows (192 ms) of near-end voice the gate agrees with: pause at once (round 7: 128 ms posted echo words as the caller's and raised loud-path false stops to 3.6 a minute)
NEAR_HOLD_WINS = 2                  # 64 ms of near-end voice already holds a sentence start (a pause needs NEAR_WINS)
NEAR_SLOW_WINS = CFG.gate.near_slow_wins   # the near-end signal alone pauses only after this run (640 ms; measured: 450 ms gave 2.4 false stops a minute on the loud paths)
NEAR_BEFORE_S = 0.5                 # near-end voice this soon before a candidate began counts for it
NEW_START_GAP_S = 0.25              # a sentence starting this long after my last one ended is a new start (holds for a raw voice)
MIC_FRESH_S = 0.15                  # no sentence starts while the newest processed mic window is older than this
OWN_TEXT_MIN = 0.4                  # round 8: share of the reading's word pairs found in my own recent text that makes it mine
OWN_TEXT_SECS = 12.0                #   (echo posts measured 0.4-1.0 except garbled 1-2 word ones; the caller's scripted words <= 0.33)
NEAR_QUIET_S = 0.3                  # no sentence of mine starts until there has been no near-end voice this long


def _same_word(a, b):
    """Round 8: an echo comes back respelled ('canceller' -> 'canceler'): one letter apart, or the same first 5 letters."""
    if a == b:
        return True
    if len(a) >= 5 and len(b) >= 5 and a[:5] == b[:5]:
        return True
    if abs(len(a) - len(b)) > 1 or min(len(a), len(b)) < 5:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return a[i + 1:] == b[i + 1:] or a[i + 1:] == b[i:] or a[i:] == b[i + 1:]


def near_end(conf_can, e_raw, e_can):
    """Round 5, the one signal for "the caller's voice is present": voice on the mic AFTER the echo canceller that the canceller
    did not explain (it removed under NEAR_RESID_DB of the window)."""
    return conf_can >= NEAR_VAD and e_can >= NEAR_FLOOR and e_can >= e_raw * 10 ** (-NEAR_RESID_DB / 10)


def first_candidate(pcm, speech_secs):
    h = EARS.transcribe(pcm, speech_secs)
    text, conf = vocab.apply_default((h.text or "").strip()), h.avg_logprob
    if not text and h.why.startswith("only "):
        # The old first-ear wrapper skips very short clips by duration. The
        # acoustic gate has a separate confirmed-short-word path; get its
        # independent textual witness without treating duration as evidence
        # that the caller didn't speak. Reuse the loaded recognizer.
        x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        text, conf, *_ = EARS._recognise(x)
        return K.Reading(EARS.model_name, vocab.apply_default((text or "").strip()), conf,
                         "short_candidate", h.why)
    return K.Reading(EARS.model_name, text, conf, h.verdict, h.why)


PARAKEET_MIN_LOGPROB = -1.25


def second_candidate(pcm, speech_secs=None):
    text, conf = second_reading(pcm)
    text = vocab.apply_default(text)
    if not text:
        return K.Reading("parakeet tdt int8", "", conf, "nothing")
    n_words = len(re.findall(r"[\w']+", text))
    raw = text.encode()
    comp = len(raw) / max(1, len(zlib.compress(raw)))
    secs = speech_secs if speech_secs is not None else (len(pcm) / 32000.0 if pcm else None)
    if E._STOCK.match(text) and ((secs is not None and secs < 0.6) or (conf is not None and conf < -0.5)):
        return K.Reading("parakeet tdt int8", text, conf, "nothing", "a stock caption on very little speech")
    if conf is not None and conf < PARAKEET_MIN_LOGPROB:
        return K.Reading("parakeet tdt int8", text, conf, "unsure", f"low confidence ({conf:.2f} < {PARAKEET_MIN_LOGPROB})")
    if comp > E.MAX_COMPRESSION or K._is_looping_hallucination(text):
        return K.Reading("parakeet tdt int8", text, conf, "unsure", f"repeating text (compression ratio {comp:.1f})")
    if speech_secs is not None and speech_secs > 0 and n_words > max(3.0, speech_secs * 6.5):
        return K.Reading("parakeet tdt int8", text, conf, "unsure", f"{n_words} words in {speech_secs:.1f} s of speech")
    return K.Reading("parakeet tdt int8", text, conf, "read")


@dataclass(frozen=True)
class SoundWindow:
    raw: bytes
    cancelled: bytes
    action: str | None
    reference_active: bool
    at: float
    near: bool = False                  # round 5: a voice on the mic after the echo canceller (near_end)
    conf_raw: float | None = None
    conf_can: float | None = None


class Hearing:
    """The mic in, my own voice out, and the sound-only judgement of whether the caller is speaking over it. The reference is what
    was PLAYED: each streamed chunk's 16 kHz copy is placed on the page's audio clock when the page reports when it will sound; every mic frame carries the same clock."""

    def __init__(self):
        from pipecat.audio.vad.silero import SileroVADAnalyzer
        self.echo = B.Echo()
        self.gate = G.BargeGate()
        # Keep only window identity / scheduled energy presence, never PCM.
        self.reference_history = collections.deque(maxlen=self.gate.log.maxlen)
        # Per-window acoustic summary: (n, e_raw, conf_raw) + adaptive idle room noise floor
        self.acoustic_history = collections.deque(maxlen=self.gate.log.maxlen)
        self.noise_e = 1e-6
        self.vad_raw, self.vad_can = (SileroVADAnalyzer(sample_rate=16000) for _ in range(2))
        for v in (self.vad_raw, self.vad_can):
            v.set_sample_rate(16000)
        self.raw = self.can = b""
        self.far = []
        self.anchors = collections.deque()
        self.seq0 = self.base0 = self.t0 = None
        self.gain = 1.0

    def place(self, pid, at_ms, ref):
        self.echo.place(pid, at_ms, ref * self.gain if self.gain != 1.0 else ref)

    def duck(self, at_ms, gain):
        e = self.echo
        ratio = gain / self.gain if self.gain > 0 else 1.0
        idx, end = int(at_ms * 16), e.far_end
        if ratio != 1.0 and end > idx:
            for a in range(idx, end, 16000):
                n = min(16000, end - a)
                k = a % e.N
                if k + n <= e.N:
                    e.far[k:k + n] *= ratio
                else:
                    e.far[k:] *= ratio
                    e.far[:n - (e.N - k)] *= ratio
        self.gain = gain

    def mic_clock(self, hdr):
        _path, seq, in_rate, before, ctx_ms, _ = hdr
        cand = ctx_ms / 1000.0 - before / float(in_rate)
        now = time.monotonic()
        self.anchors.append((now, cand))
        while self.anchors and now - self.anchors[0][0] > 10.0:
            self.anchors.popleft()
        base = min(c for _, c in self.anchors)
        if self.seq0 is None or seq < self.seq0 or abs(base - self.base0) > 0.02:
            self.seq0, self.base0, self.t0 = seq, base, base + before / float(in_rate)
        return 1000.0 * (self.t0 + (seq - self.seq0 + 1) * 0.04)

    def process(self, hdr, pcm):
        e = self.echo
        n = len(pcm) // 2
        clk = self.mic_clock(hdr)
        ctx_ms = min(clk, hdr[4]) if hdr[0] == 0 else clk
        est = int(ctx_ms * 16) - n
        if e.pos is None or est > e.pos + 1600 or est < e.pos - 160:
            e.pos = est
        a = e.pos % e.N
        far = e.far[a:a + n].copy() if a + n <= e.N else np.concatenate([e.far[a:], e.far[:n - (e.N - a)]])
        return e.process(ctx_ms, pcm), far

    def windows(self, raw, can, far, at):
        """Yield one complete gate/detector window in clock order.

        Do not compute a whole batch of gate acts before running Smart Turn:
        detector end may reset either state machine and no later act may be
        applied to a candidate that has already ended.
        """
        self.raw += raw
        self.can += can
        self.far.append(far)
        W = 512 * 2
        farcat = np.concatenate(self.far) if len(self.far) > 1 else self.far[0]
        count = min(len(self.raw) // W, len(self.can) // W, len(farcat) // 512)
        for i in range(count):
            k = i * W
            r, c = self.raw[k:k + W], self.can[k:k + W]
            f = farcat[k // 2:k // 2 + 512]
            cr = float(np.asarray(self.vad_raw.voice_confidence(r)).reshape(-1)[0])
            cc = float(np.asarray(self.vad_can.voice_confidence(c)).reshape(-1)[0])
            rf = np.frombuffer(r, "<i2").astype(np.float32) / 32768
            er = float(np.mean(rf ** 2))
            ec = float(np.mean((np.frombuffer(c, "<i2").astype(np.float32) / 32768) ** 2))
            ef = float(np.mean(f ** 2)) if len(f) else 0.0
            self.gate.now = at - (count - 1 - i) * E.WIN_SECS
            action = self.gate.window(cc, ec, cr, er, ef, rf, np.asarray(f, np.float32))
            near = near_end(cc, er, ec)
            n, ref_active, _, _ = self.gate.log[-1]
            self.reference_history.append((n, ef > G.REF_ON))
            if hasattr(self, "acoustic_history"):
                if not ref_active and cr < 0.2 and er > 0:
                    # Slow adaptive room noise floor on quiet idle windows
                    self.noise_e = getattr(self, "noise_e", 1e-6) * 0.97 + er * 0.03
                self.acoustic_history.append((n, er, cr))
            yield SoundWindow(r, c, action, ref_active, at - (count - 1 - i) * E.WIN_SECS, near, cr, cc)
        k = count * W
        self.raw, self.can = self.raw[k:], self.can[k:]
        rest = farcat[k // 2:]
        self.far = [rest] if len(rest) else []


class Audio:
    """One call's sound. `emit(input)` hands an input to the core; `post(obj | bytes)` sends to the page."""

    def __init__(self, post, emit, info, log=lambda *a: None):
        self.post, self.emit, self.info, self.log = post, emit, info, log
        self.rx = A.CaptureReceiver(keep_secs=0)
        self.hearing = Hearing()
        # Reuse Hearing's Silero VAD instance instead of loading a 3rd ONNX session per call
        self.det = E.TurnDetector(vad=self.hearing.vad_raw)
        self.det.vad_on_voice = 1.01        # while my voice sounds, the detector never opens the caller's turn by itself: the gate does
        self._smart_gen = 0
        self._smart_task = None
        self.by_gate = None                 # the caller's open sound was opened by the gate over my voice: {"confirmed", "cut"}
        self.candidate = None               # acoustic evidence starts before recognition
        self.q = []                         # my sentences in the mouth: {"pid", "turn", "text", "sent"}, until the page says played
        self.closed = set()                 # turns that will add no more sentences
        self.gen = 0                        # bumped on a cut: audio made before it is not sent
        self.ref = {}                       # (pid, seq) -> 16 kHz copy of a chunk sent and not yet scheduled by the page
        self.tail_until = 0.0
        self.wake = asyncio.Event()
        self.readings = asyncio.Queue()     # the caller's ended turns, read in order
        self.reader_busy = False
        self.ended = False
        self.frames = 0
        self.lat = {}                       # pid -> when it was handed over (first-word latency)
        self.said_log = collections.deque(maxlen=32)
        # (measure only, never acted on) how each sentence of mine really sounded on the page's audio clock: its chunks'
        # lengths as made, then where the page placed them; a hole between two chunks of one sentence is the page running
        # dry mid-sentence (heard as stopping and going on), the silence before a sentence is the join the caller heard
        self.chunk_secs = {}                # (pid, seq) -> seconds of sound in that chunk
        self.placed = {}                    # pid -> {"seq", "end", "holes", "hole_s", "longest", "before", "secs"}
        self.placed_end = None              # page clock (s): where the last placed chunk of any sentence ends
        self.made = {}                      # pid -> (secs of sound made, secs it took to make, "new stream"/"same stream")
        self.near_voice_at, self.near_run = -1e9, 0     # round 5: the last near-end voice (after the canceller)
        self.near_caller_run, self.near_paused, self.near_fired_at = 0, False, -1e9
        self.cand_at, self.turn_near = time.monotonic(), collections.deque()
        self.partial_len, self.partial_job, self.partial_cost = 0, None, []
        self.partial_pause_until = 0.0
        self.p_frozen, self.p_seg, self.p_last, self.p_last_len = [], 0, "", 0    # (when its first sound was sent, sentence): the second echo net
        self.mic_mark = (0, 0, 0, 0.0)      # (measure only) frames, lost, restarts, hole ms at the last mic line
        self.mic_peak = 0                   #   loudest sample since the last mic line
        self.on_voice = None                # () -> None, called at each window of the caller's voice (server.sound_check)
        # the early reading (early_read.py): the caller's turn read at the caller's first short pause; its plan travels with the turn
        self.early = ER.EarlyRead(CFG.hearing.early_read_s, CFG.hearing.early_read_segment_s, CFG.hearing.early_read_tail_vad)
        self.turn_early = collections.deque()
        self.turn_ended_at = collections.deque()      # (measure only) when each read turn was ended, for its timing line
        # (2026-12-05) the voice stream for my next reply, made while the copy thinks (a new stream costs 0.1-0.3 s: its
        # decoder state for 90 s is allocated), so the reply's first sound does not wait for it
        self.spare_voice = None
        self.prep = None                    # a sentence's voice made ahead (Prepare), not sent until its Say
        self.last_stt_at = self.last_tts_at = time.monotonic()
        self.tasks = [asyncio.ensure_future(self._mouth()), asyncio.ensure_future(self._reader()),
                      asyncio.ensure_future(self._mic_lines()), asyncio.ensure_future(self._keep_warm())]
        self.prepare_voice()                # (the pick-up's first sentence does not wait for a new voice stream either)

    # ------------------------------------------------------------------------------------------------- the microphone
    def mic_line(self):
        """Measure only: what the microphone delivered since the last line (frames, peak level, lost, holes, restarts).
        No frames, or frames of silence, while the caller says the caller is speaking is a microphone lost on the phone's side."""
        f, lost, rs, hole = self.frames, self.rx.lost, len(self.rx.restarts), self.rx.hole_ms
        f0, lost0, rs0, hole0 = getattr(self, "mic_mark", (0, 0, 0, 0.0))
        peak = getattr(self, "mic_peak", 0)
        self.mic_mark, self.mic_peak = (f, lost, rs, hole), 0
        level = f"{20 * np.log10(peak / 32768):.1f} dBFS" if peak > 0 else "silence"
        return (f"mic: {f - f0} frames in the last {MIC_LINE_S:.0f} s, peak {level}, lost {lost - lost0}, holes "
                f"{hole - hole0:.0f} ms, restarts {rs - rs0}")

    async def _mic_lines(self):
        while not self.ended:
            await asyncio.sleep(MIC_LINE_S)
            if not self.ended:
                try:
                    self.log(self.mic_line())
                except Exception:  # noqa: BLE001
                    pass

    async def _keep_warm(self):
        """During long silent stretches of an active call, touch Parakeet and Pocket-TTS weights lightly so macOS
        does not compress or swap them out while the caller is listening or waiting on tools."""
        while not self.ended:
            await asyncio.sleep(KEEP_WARM_S)
            if self.ended:
                return
            if (self.det.open or self.reader_busy or not self.readings.empty()
                    or self.q or self.audible()):
                continue
            now = time.monotonic()
            need_stt = (now - getattr(self, "last_stt_at", 0.0)) >= KEEP_WARM_S and _SECOND.get("m") is not None
            need_tts = (now - getattr(self, "last_tts_at", 0.0)) >= KEEP_WARM_S and B.MOUTH.model is not None
            if not (need_stt or need_tts):
                continue

            def _poke():
                touched = []
                if need_stt and _SECOND_LOCK.acquire(blocking=False):
                    try:
                        if _SECOND.get("m") is not None:
                            second_reading(b"\0\0" * 4000)     # 0.25 s silence: keeps Parakeet weight pages hot
                            touched.append("stt")
                    finally:
                        _SECOND_LOCK.release()
                if need_tts and B.MOUTH.touch(VOICE, nonblocking=True):
                    touched.append("tts")
                return touched

            try:
                touched = await E.in_thread(_poke)
                t_done = time.monotonic()
                if "stt" in touched:
                    self.last_stt_at = t_done
                if "tts" in touched:
                    self.last_tts_at = t_done
            except Exception:  # noqa: BLE001 (keep-warm never affects a call)
                pass

    def audible(self):
        return bool(self.q) or time.monotonic() < self.tail_until

    async def feed(self, frame):
        t = time.monotonic()
        pcm = self.rx.feed(frame, t)
        if pcm is None:
            return
        self.frames += 1
        try:
            self.mic_peak = max(getattr(self, "mic_peak", 0), int(np.max(np.abs(np.frombuffer(pcm, dtype="<i2").astype(np.int32)))) if len(pcm) >= 2 else 0)
        except Exception:  # noqa: BLE001 (a measure never breaks the hearing)
            pass
        h = self.hearing
        can, far = h.process(A.parse(frame), pcm)
        for window in h.windows(pcm, can, far, t):
            # The measured playback reference includes the room tail even
            # after the mouth has exhausted its nominal playback queue.
            audible = self.audible() or (TAIL_RULE == "reference" and window.reference_active)
            act = window.action
            if act in ("duck", "start") and audible and not self.det.open:
                self._open_by_gate(confirmed=(act == "start"))     # ("start": my voice is on its way but not sounding yet: it is the caller)
            elif act == "duck":
                h.gate.release()            # nothing of mine to lower, or the caller's turn is already open
            elif act == "confirm" and self.by_gate is not None:
                self.by_gate["confirmed"] = True
            elif act == "release":
                self._released()
            self.det.voice_playing = self._detector_waits_for_gate(audible)
            clean = h.gate.ears_clean()
            ears = window.raw if clean else window.cancelled
            win_conf = (window.conf_raw if clean else window.conf_can) if isinstance(self.det, E.TurnDetector) else None
            events = self.det.feed(ears, window.at, conf=win_conf) if win_conf is not None else self.det.feed(ears, window.at)
            for ev in events:
                await self._vad(ev)
            self.last_window_at = time.monotonic()
            if self.det.conf >= E.VAD_ON:
                self.raw_voice_at = self.last_window_at
                if self.on_voice is not None:
                    try:
                        self.on_voice()     # (the working sound stops at the caller's first voiced window, not at the next poll)
                    except Exception:  # noqa: BLE001 (never breaks the hearing)
                        pass
            log = h.gate.log
            is_caller = bool(log and log[-1][3])
            if self._near_window(window.near, is_caller, window.at) and self.q:
                if not self.det.open and getattr(self, "near_both_at", -1e9) == window.at:
                    # Both canceller and gate confirmed the caller is interrupting before TurnDetector opened:
                    # open the turn from pre-roll right now so short interrupting speech is never lost.
                    self._open_by_gate(confirmed=True)
                self.emit(C.NearVoice())        # (my voice is in the mouth: pause it)
            if self.det.open and (self.by_gate is None or self.by_gate["confirmed"]):
                self.emit(C.CallerVoiced(self._floor_voice_secs()))
            self._early_step()
        self._maybe_partial()

    def _detector_waits_for_gate(self, audible):
        """While my voice may be in the microphone, the detector does not open the caller's turn (the gate does). Except (2026-12-04,
        words lost in long turns: 7 runs of 13-60 words on the 3 Dec bench): the gate said "start" (the caller's voice with nothing
        of mine sounding) and the detector had not yet opened the caller's turn (it needs start_s) when a sentence of mine went into
        the mouth. From then on the detector waited for the gate, and the gate, already "caller", never said start again while
        the caller kept talking: the caller's turn opened nowhere, and my voice paused and resumed over the caller for up to 20 s. Now a voice the
        gate judged the caller's with nothing of mine sounding, and still hears as the caller's, opens the caller's turn by the detector as before."""
        if not audible or self.det.open:
            return False
        g = self.hearing.gate
        caller_by_gate = getattr(g, "state", None) == "caller" and getattr(g, "caller_quiet", 0) < 4 and self.by_gate is None
        return not caller_by_gate

    def _early_step(self):
        """The early reading: at the caller's first short pause both recognisers start on the caller's turn so far (early_read.py). Never on
        a sound over my voice the gate has not confirmed as the caller's (it may be my echo: it is read only at its end, as before)."""
        early = getattr(self, "early", None)
        if early is None or not early.on or self.ended or not self.det.open:
            return
        if self.by_gate is not None and not self.by_gate["confirmed"]:
            return
        want = early.step(self.det)
        if want is None:
            return
        start, end, speech_secs = want
        task = asyncio.ensure_future(self._read_both(self.det.turn[start:end], speech_secs))
        early.started(self.det, start, end, speech_secs, task)
        early.job.started_at = time.monotonic()

    def _early_reset(self):
        early = getattr(self, "early", None)
        if early is not None:
            early.reset()

    def _partials_reset(self):
        self.partial_len, self.p_frozen, self.p_seg, self.p_last, self.p_last_len = 0, [], 0, "", 0

    async def _clear_to_start(self, gen, limit=30.0):
        """Wait while a sentence of mine must not start (the caller's voice, my hearing behind); a cut (gen) ends the wait."""
        t0 = time.monotonic()
        while self._hold_start() and gen == self.gen and not self.ended and time.monotonic() - t0 < limit:
            await asyncio.sleep(0.03)

    def _hold_start(self):
        now = time.monotonic()
        # (round 7: also while my hearing is behind the microphone: it cannot have seen a voice that has begun)
        if now - self.near_voice_at < NEAR_QUIET_S or now - getattr(self, "last_window_at", now) > MIC_FRESH_S:
            return True
        # (round 8: a NEW start, not the next sentence of a reply played back to back, also waits for any voice on the raw
        # mic: right after my sentence the canceller can still be suppressing, so the near-end signal may not see the caller)
        # (design rule: nor while a turn of the caller's is open in the hearing or waiting for its reading: a breath inside the caller's turn is
        # not a free floor. Seen on a call: a sentence written as the caller's turn began started 7.8 s later, in a breath, over the caller)
        if now - getattr(self, "last_played_at", -1e9) < NEW_START_GAP_S:
            return False
        det, readings = getattr(self, "det", None), getattr(self, "readings", None)
        caller_turn = bool(det is not None and det.open) or getattr(self, "reader_busy", False) or bool(readings is not None and not readings.empty())
        return now - getattr(self, "raw_voice_at", -1e9) < NEAR_QUIET_S or caller_turn

    def _open_turn_far(self, turn_bytes):
        """Is the caller's open turn so far a distant sound (CallerLevel)? Measured on its windows in the acoustic history;
        never over my voice (the echo would raise it: the gate's own checks hold there)."""
        hearing = getattr(self, "hearing", None)
        hist = getattr(hearing, "acoustic_history", None)
        if not hist or CALLER_LEVEL.ref() is None or (getattr(self, "by_gate", None) is not None):
            return False
        n = max(1, int(turn_bytes // (E.WIN * 2)))
        return CALLER_LEVEL.too_far(voiced_level_db(list(hist)[-n:]))

    def _partial_every_s(self):
        every = PARTIAL_EVERY_S
        if every <= 0 or E.ENGINE != "parakeet":
            return every
        costs = getattr(self, "partial_cost", None)
        if not costs:
            return every
        last = costs[-1]
        if last >= PARTIAL_SLOW_S:
            return min(2.5, max(every, last * 3.0))
        return every

    def _maybe_partial(self):
        """Round 4: the caller's words on the page while the caller speaks. Every PARTIAL_EVERY_S of new turn audio (from 0.4 s of voice), one
        reading at a time, never while the final readings run, never of a sound the gate has not confirmed over my voice."""
        d = self.det
        early = getattr(self, "early", None)
        early_job = early.job if early is not None else None    # (a Job record: its reading is the task inside it)
        early_running = bool(early_job is not None and early_job.task is not None and not early_job.task.done())
        if PARTIAL_EVERY_S <= 0 or not d.open or d.turn is None or self.reader_busy or early_running:
            return
        if E.ENGINE == "parakeet" and time.monotonic() < getattr(self, "partial_pause_until", 0.0):
            return
        if (self.partial_job is not None and not self.partial_job.done()) or getattr(d, "silence", 0.0) >= PARTIAL_PAUSE_S:
            return                          # (round 5: never in a pause that may be the caller's turn's end: the final reading goes first)
        c = self.candidate
        if c is not None and c.get("origin") == "gate" and self.near_fired_at < getattr(self, "cand_at", 0.0) - NEAR_BEFORE_S:
            return                          # (round 6: a sound over my voice with no near-end voice is my echo: never shown)
        every = self._partial_every_s()
        if len(d.turn) - self.partial_len < every * 32000 or len(d.turn) < 0.3 * 32000:
            return
        if self._open_turn_far(len(d.turn)):
            return                          # (a distant sound: nothing of it on the page)
        self.partial_len = len(d.turn)
        if len(d.turn) - self.p_seg > PARTIAL_SEG_S * 32000 and self.p_last:
            self.p_frozen.append(self.p_last)           # (that segment's words stay as they are on the caller's page)
            self.p_seg, self.p_last = self.p_last_len, ""
        self.partial_job = asyncio.ensure_future(self._partial(d.turn[self.p_seg:], self.p_seg, len(d.turn)))

    async def _partial(self, pcm, seg, end):
        t0 = time.monotonic()
        try:
            text = await E.in_thread(partial_reading, pcm)
        except Exception as e:  # noqa: BLE001
            self.log(f"partial reading failed: {type(e).__name__}")
            return
        cost = time.monotonic() - t0
        self.partial_cost.append(cost)
        if E.ENGINE == "parakeet" and cost >= PARTIAL_COOLDOWN_COST_S:
            self.partial_pause_until = time.monotonic() + PARTIAL_COOLDOWN_S
            self.log(f"live partials paused for {PARTIAL_COOLDOWN_S:.0f} s (parakeet partial took {cost:.2f} s)")
        if seg != self.p_seg or not self.det.open:
            return
        if text:
            self.p_last, self.p_last_len = text, end
        shown = " ".join(self.p_frozen + ([self.p_last] if self.p_last else []))
        if shown:
            self.post({"type": "partial", "text": shown})

    def _floor_voice_secs(self):
        """Voiced duration eligible to take the floor, not clip duration.

        Clean VAD starts keep their existing timing. Over playback a gate
        confirmation opens the candidate for reading, not proof that every
        subsequent detector-voiced window belongs to the caller. In particular
        the gate can confirm a short word while the detector is still hearing
        our own reference or its tail. Never count such windows toward a cut.
        The existing detector duration remains an upper bound; this cannot
        make any cut earlier or alter the audio sent to the recognizers.
        """
        if self.by_gate is None:
            return self.det.speech_wins * E.WIN_SECS
        if not self.by_gate["confirmed"] or self.candidate is None:
            return 0.0
        g = self.hearing.gate
        first = self.candidate["first"]
        windows = [w for w in g.log if first <= w[0] <= g.n]
        if len(windows) != g.n - first + 1:
            return 0.0  # missing attribution must not authorize an irreversible cut
        caller_wins = sum(bool(w[3]) for w in windows)
        return min(self.det.speech_wins, caller_wins) * E.WIN_SECS

    def _near_window(self, near, is_caller, at):
        """Round 6, the stop in two speeds. -> True when my voice should pause now (once per run of near-end voice).
        Fast (NEAR_WINS): the near-end signal AND the gate (its waveform and canceller tests) both say not my own sound.
        Slow (NEAR_SLOW_WINS): the near-end signal alone (the loud-echo paths)."""
        self.near_run = self.near_run + 1 if near else 0
        self.near_caller_run = self.near_caller_run + 1 if near and is_caller else 0
        if not near:
            self.near_paused = False
            return False
        if self.near_run >= NEAR_HOLD_WINS:
            self.near_voice_at = at             # (holds any sentence start: cheap to be wrong, a 0.3 s wait)
        fire = self.near_caller_run >= NEAR_WINS or self.near_run >= NEAR_SLOW_WINS
        if fire:
            self.near_fired_at = at             # (the near-end signal fired: my voice pauses, like any interruption)
        if self.near_caller_run >= NEAR_WINS:
            self.near_both_at = at              # (round 8: canceller AND gate agree: only this makes a sound the caller's for posting)
        if fire and not self.near_paused:
            self.near_paused = True
            return True
        return False

    def _begin_candidate(self, origin, start_windows):
        self.cand_at = time.monotonic() - start_windows * E.WIN_SECS
        self.candidate = {"origin": origin, "first": max(1, self.hearing.gate.n - start_windows + 1),
                          "lost": self.rx.lost, "restarts": len(self.rx.restarts), "hole": self.rx.hole_ms}

    def _acoustic_evidence(self, audio, speech_secs, why):
        g = self.hearing.gate
        c = self.candidate or {"origin": "gate", "first": g.n, "lost": self.rx.lost,
                               "restarts": len(self.rx.restarts), "hole": self.rx.hole_ms}
        windows = [w for w in g.log if c["first"] <= w[0] <= g.n]
        history = {n: active for n, active in getattr(self.hearing, "reference_history", ()) if c["first"] <= n <= g.n}
        direct = {n for n, active in history.items() if active}
        # Missing attribution or reference history is not clean sound.
        measured = len(windows) == g.n - c["first"] + 1 == len(history)
        clean = (sum(bool(w[3] and not w[1] and w[0] not in direct) for w in windows) * E.WIN_SECS) if measured else None
        ac_hist = [x for x in getattr(self.hearing, "acoustic_history", ()) if c["first"] <= x[0] <= g.n]
        voiced_rms_db = snr_db = vad_max = None
        if ac_hist:
            vad_max = round(max(x[2] for x in ac_hist), 3)
            voiced_es = [x[1] for x in ac_hist if x[2] >= E.VAD_ON] or [x[1] for x in ac_hist]
            mean_e = sum(voiced_es) / len(voiced_es)
            voiced_rms_db = voiced_level_db(ac_hist)
            noise_e = max(getattr(self.hearing, "noise_e", 1e-6), 1e-12)
            snr_db = round(10.0 * math.log10(max(mean_e, 1e-12) / noise_e), 1)
        return K.AcousticEvidence(
            c["origin"], bool(self.by_gate and self.by_gate["confirmed"]), c["first"], g.n,
            sum(bool(w[3]) for w in windows), sum(bool(w[1]) for w in windows),
            sum(bool(w[1] and w[2] and not w[3]) for w in windows), round(speech_secs, 3),
            round(len(audio) / 32000.0, 3), why, self.rx.lost - c["lost"],
            len(self.rx.restarts) - c["restarts"], round(self.rx.hole_ms - c["hole"], 3),
            K.reference_diagnostics(c["first"], g.n, windows, getattr(self.hearing, "reference_history", ())),
            round(clean, 3) if clean is not None else None,
            voiced_rms_db, snr_db, vad_max,
        )

    def _own_words(self, text, acoustic):
        """The second net (R1): a reading made over my voice (or its tail) whose words are a run of what I said in the last
        OWN_WORDS_SECS is my own sentence coming back, whatever the gate let through."""
        heard = K.normalized(text)
        if not heard or not acoustic.over_my_voice(C.YIELD_SECS):
            return False
        now = time.monotonic()
        # my recent sentences in the order said, as one run: an echo can span a sentence boundary
        mine = tuple(w for at, said in self.said_log if now - at <= OWN_WORDS_SECS for w in K.normalized(said))
        n = len(heard)
        return any(mine[i:i + n] == heard for i in range(len(mine) - n + 1))

    def _mine(self, text):
        """Are these words (a reading, maybe garbled) mostly my own of the last OWN_WORDS_SECS? A run, or 60% of its words."""
        heard = K.normalized(text)
        if not heard:
            return False
        now = time.monotonic()
        recent = [tuple(w for at, said in self.said_log if now - at <= OWN_WORDS_SECS for w in K.normalized(said))]
        bag = {w for m in recent for w in m}
        n = len(heard)
        return (any(m[i:i + n] == heard for m in recent for i in range(len(m) - n + 1))
                or sum(w in bag for w in heard) >= 0.6 * n)

    def _echo_unread(self, result, acoustic, readings):
        """Round 2 (2026-11-28): a sound the gate confirmed over my voice (or its tail) that no reading makes into the caller's words
        (no words at all, or a reading that is my own words) is my echo: no "I didn't catch that". Readings that look like
        the caller's words but disagree are still said back."""
        if result.accepted or not result.evidence.get("clarify") or not acoustic.over_my_voice(C.YIELD_SECS):
            return False
        texts = [r.text for r in readings if K.normalized(r.text)]
        return not texts or any(self._mine(t) for t in texts)

    def _own_text(self, text, since):
        """Round 8, the second guard: are these words mostly the text I was speaking then? Word pairs of the reading found
        in one of my sentences (or two in a row) started since `since`; for a single word, the word itself."""
        heard = list(K.normalized(text))
        if not heard:
            return False
        mine = [list(K.normalized(said)) for at, said in self.said_log if at >= since]
        spans = mine + [a + b for a, b in zip(mine, mine[1:])]
        if len(heard) == 1:
            return any(heard[0] in m for m in spans)     # (one word: exact only; "stop" must not match "step")
        pairs = list(zip(heard, heard[1:]))

        def share(m):
            mp = list(zip(m, m[1:]))
            return sum(any(_same_word(a, x) and _same_word(b, y) for x, y in mp) for a, b in pairs) / len(pairs)
        return max((share(m) for m in spans), default=0.0) >= OWN_TEXT_MIN

    def _emit_hearing(self, acoustic, readings=(), more=False, t_end=None, near=None, near_any=None):
        result = K.decide(acoustic, readings, caller_floor_secs=C.YIELD_SECS)
        if t_end is not None:               # (round 4: the core's quiet runs from the caller's last voice, not from this moment)
            result.evidence["voice_ended_ago"] = round(max(0.0, time.monotonic() - t_end), 3)
        more = more or self.det.open or self.reader_busy or not self.readings.empty()
        over_me = bool(acoustic.reference_windows) and acoustic.over_my_voice(C.YIELD_SECS)
        level, ref = acoustic.voiced_rms_db, CALLER_LEVEL.ref()
        confs = [r.confidence for r in readings if r.confidence is not None and K.normalized(r.text)]
        conf_s = f", conf {max(confs):.2f}" if confs else ""
        self.log(f"turn level: voiced {level} dBFS, snr {acoustic.snr_db} dB, voice max {acoustic.vad_max}{conf_s}, "
                 f"the caller's voice {'not known yet' if ref is None else f'{ref:.1f} dBFS'}"
                 f"{', over my voice' if over_me else ''}")
        result.evidence["caller_level_db"] = ref
        if CALLER_LEVEL.too_far(level):
            why = (f"a distant sound: {level} dBFS, {ref - level:.1f} dB under the caller's own voice "
                   f"({ref:.1f} dBFS; the margin is {CALLER_LEVEL.margin_db:g} dB)")
            self.log(f"hearing not admitted: {why}")
            self.emit(C.HearingUncertain({**result.evidence, "reason": why, "clarify": False}, more=more))
            return
        if (over_me and ref is None and level is not None and level < OVER_COLD_FLOOR_DB
                and acoustic.detector_speech_secs < OVER_COLD_MAX_SECS):
            why = (f"faint short sound over my voice before the caller's level is known: "
                   f"{level} dBFS, {acoustic.detector_speech_secs:.2f} s voiced")
            self.log(f"hearing not admitted: {why}")
            self.emit(C.HearingUncertain({**result.evidence, "reason": why, "clarify": False}, more=more))
            return
        if near is not None and acoustic.reference_windows and acoustic.over_my_voice(C.YIELD_SECS):
            # a sound that began over my voice (or its tail) is the caller's exactly when the two kept echo guards admit it: the
            # canceller AND the gate agreed (near), and its words are not the text I was speaking then (own text). Design
            # rules B2/B3 (2026-11-28): no special stop words, a lone word is like any other words: no exemption, no drop.
            texts = [r for r in readings if K.normalized(r.text)]
            since = time.monotonic() - OWN_TEXT_SECS
            mine = any(self._own_text(r.text, since) for r in texts)     # (either reading being my text is enough)
            if mine or not near:
                why = "my own text came back" if mine else "my echo: canceller and gate did not agree"
                self.log(f"hearing not admitted: {why}")
                self.emit(C.HearingUncertain({**result.evidence, "reason": why, "clarify": False}, more=more))
                if result.evidence.get("acoustic", {}).get("gate_confirmed") and self.q:
                    self.emit(C.NearVoice())    # (the gate half-fired: pause, so the caller's next words land in silence)
                return
            if not texts:
                self.emit(C.HearingUncertain({**result.evidence, "reason": "the caller's sound, no words made out", "clarify": True},
                                             more=more))
                return
            verified = [r for r in texts if r.verdict not in ("nothing", "unsure", "error", "short_candidate")]
            if not verified:
                why = f"unverified reading over my voice ({texts[0].reason or texts[0].verdict})"
                self.log(f"hearing not admitted: {why}")
                self.emit(C.HearingUncertain({**result.evidence, "reason": why, "clarify": False}, more=more))
                return
            if not result.accepted:
                if result.evidence.get("clarify") is False and "noise read as words" in str(result.evidence.get("reason", "")):
                    self.log(f"hearing not admitted: {result.evidence['reason']}")
                    self.emit(C.HearingUncertain(result.evidence, more=more))
                    return
                other = verified[1].text if len(verified) > 1 else ""
                differ = bool(other) and K.agreement_tokens(other) != K.agreement_tokens(verified[0].text)
                if t_end is not None and hasattr(self, "hearing"):
                    self.hearing.gate.caller_back_by = t_end + G.CONTINUATION_S
                self.emit(C.CallerTurnEnd(verified[0].text, other if differ else "", verified[0].confidence, None,
                                       acoustic.clip_secs, more,
                                       evidence={**result.evidence, "lexical_uncertain": differ, "near_end": True}))
                return
        more = more or self.det.open or self.reader_busy or not self.readings.empty()
        if self._echo_unread(result, acoustic, readings):
            self.log("hearing not admitted: my own echo, unread")
            self.emit(C.HearingUncertain({**result.evidence, "reason": "my own echo, unread", "clarify": False}, more=more))
            return
        if result.accepted and self._own_words(result.text, acoustic):
            self.log("hearing not admitted: my own words came back")
            self.emit(C.HearingUncertain({**result.evidence, "reason": "my own words came back", "clarify": False}, more=more))
            return
        if result.accepted:
            if not over_me:
                CALLER_LEVEL.add(level)     # (the caller's own voice, on clean sound: what a distant sound is measured against)
            if t_end is not None and hasattr(self, "hearing"):
                self.hearing.gate.caller_back_by = t_end + G.CONTINUATION_S
            self.emit(C.CallerTurnEnd(result.text, result.other, result.confidence,
                                   result.confidence_other, acoustic.clip_secs, more,
                                   evidence=result.evidence))
        else:
            self.log(f"hearing not admitted: {result.evidence['reason']}")
            self.emit(C.HearingUncertain(result.evidence, more=more))

    def _open_by_gate(self, confirmed):
        """A sound over my voice: the caller's turn is opened on the audio so far (the pre-roll), and the core lowers my voice at once."""
        d = self.det
        self._partials_reset()
        self._early_reset()
        d.next_early, d.quiet_confs = 0.0, []
        if hasattr(d, "begin_stretch"):
            d.begin_stretch(time.monotonic() - G.START_WINS * E.WIN_SECS)
        d.turn, d.pre = d.pre, b""
        # The detector will consume the current window next; count the
        # already accumulated gate windows only once.
        d.speech_wins, d.silence, d.asked, d.last_voice_t, d.voiced = G.START_WINS - 1, 0.0, 0, time.monotonic(), 0
        self.by_gate = {"confirmed": confirmed, "cut": False}
        self._begin_candidate("gate", G.START_WINS)
        self.log(f"a sound over my voice (gate: {'the caller, my voice not sounding yet' if confirmed else 'lowering, not yet confirmed'})")
        self.post({"type": "vad", "speaking": True})
        self.emit(C.CallerVoiceOn())

    def _released(self):
        """The gate says the sound was not confirmed by window count alone: drop unread for echo/noise, EXCEPT when both
        the near-end canceller and gate already agreed on this candidate (`near_both`) and it is not our own waveform —
        then keep and read the short interrupting speech instead of throwing it away unread."""
        if self.by_gate is None:
            return
        turn_audio = bytes(self.det.turn or b"")
        speech_secs = self.det.speech_wins * E.WIN_SECS
        t_end = getattr(self.det, "last_voice_t", None) or time.monotonic()
        evidence = self._acoustic_evidence(turn_audio, speech_secs, "acoustic gate released")
        since = getattr(self, "cand_at", 0.0) - NEAR_BEFORE_S
        near = getattr(self, "near_both_at", -1e9) >= since
        near_any = self.near_fired_at >= since
        self.by_gate = self.candidate = None
        self.det.reset()
        self._early_reset()
        gate = getattr(getattr(self, "hearing", None), "gate", None)
        d = getattr(gate, "last_duck", None) or {}
        if near and not d.get("ours") and len(turn_audio) >= int(0.16 * 32000):
            self.log(f"the gate released a short interruption ({d.get('voice', '?')} of {d.get('wins', '?')} windows) "
                     f"after near-end voice agreed; keeping audio to transcribe")
            self.post({"type": "vad", "speaking": False})
            self.turn_near.append((True, bool(near_any)))
            if getattr(self, "early", None) is not None:
                self.turn_early.append(None)
                if hasattr(self, "turn_ended_at"):
                    self.turn_ended_at.append(time.monotonic())
            self.readings.put_nowait((turn_audio, evidence, t_end, False))
            return
        self.log(f"the gate released that sound: not the caller's voice (the caller's in {d.get('voice', '?')} of {d.get('wins', '?')} windows, "
                 f"{d.get('cls')}, ours by waveform {bool(d.get('ours'))}, continuation windows so far "
                 f"{getattr(gate, 'stats', {}).get('continuation_windows', 0)})")
        self.post({"type": "vad", "speaking": False})
        self._emit_hearing(evidence)

    def _cancel_smart(self):
        self._smart_gen = getattr(self, "_smart_gen", 0) + 1
        t = getattr(self, "_smart_task", None)
        if t is not None and not t.done():
            t.cancel()
        self._smart_task = None

    async def _run_smart(self, gen, pcm_tail):
        try:
            done, prob = await E.in_thread(SMART.complete, pcm_tail)
        except asyncio.CancelledError:
            return
        except Exception as x:  # noqa: BLE001
            self.log(f"smart turn failed: {type(x).__name__}")
            return
        if gen != getattr(self, "_smart_gen", 0) or getattr(self, "ended", False):
            return
        end = self.det.pause_verdict(done, prob)
        if end:
            await self._vad(end)

    async def _vad(self, ev):
        if ev[0] == "start":
            self._cancel_smart()
            self.by_gate = None
            self._begin_candidate("clean_vad", self.det.speech_wins)
            self._partials_reset()
            self._early_reset()
            self.log("the caller's voice began (no voice of mine sounding)")
            self.post({"type": "vad", "speaking": True})
            self.emit(C.CallerVoiceOn())
        elif ev[0] == "pause":
            if len(ev) > 2 and ev[2] == "early":
                if self.by_gate is not None and not self.by_gate["confirmed"]:
                    return                      # (a sound over my voice not confirmed as the caller's never ends early)
                self._early_step()              # (the reading starts before the model is asked: they run together)
            self._cancel_smart()
            gen = self._smart_gen
            task = asyncio.create_task(self._run_smart(gen, ev[1][-16000 * 2 * 8:]))
            self._smart_task = task
            # Allow fast/stubbed turns to finish inline without stalling live mic ingest on slow ONNX inference
            await asyncio.wait({task}, timeout=0.015)
        elif ev[0] == "end":
            self._cancel_smart()
            _, audio, speech_secs, t_end, why = ev
            self.log(f"the caller's sound ended ({why}): {speech_secs:.2f} s of voice in {len(audio) / 32000:.2f} s")
            # Capture the actual attribution BEFORE resetting the gate.
            # An endpoint can finish an unconfirmed duck; it cannot confirm it.
            evidence = self._acoustic_evidence(audio, speech_secs, why)
            cont_confirmed = bool(self.by_gate and self.by_gate["confirmed"]) and getattr(self.hearing.gate, "cont_confirmed", False)
            self.by_gate = self.candidate = None
            self.det.max_pause_secs = E.MAX_PAUSE_SECS
            self.hearing.gate.done()
            # (2026-12-12) caller_back_by is armed only in _emit_hearing once a turn is actually admitted as the caller,
            # never on unconfirmed/rejected echo turns (arming it here disabled the onset guard on the next TTS piece).
            self.post({"type": "vad", "speaking": False})
            more = why.startswith("the turn reached")
            since = getattr(self, "cand_at", 0.0) - NEAR_BEFORE_S
            near = getattr(self, "near_both_at", -1e9) >= since
            # (2026-12-05) the rest of the caller's sentence that the gate confirmed against the steady echo just after the caller's pause
            # (gate.continuation_s) stands as near-end voice too: a short phrase over my voice's onset often gives the
            # near-end signal no 6 windows to agree. The caller's words still pass the own-text guard (_emit_hearing).
            near = near or bool(cont_confirmed)
            near_any = self.near_fired_at >= since
            early = getattr(self, "early", None)
            plan = early.take(len(audio), int(round(speech_secs / E.WIN_SECS)), self.det.ended_quiet) if early else None
            if evidence.rejection and not (near_any and evidence.rejection.startswith("acoustic gate never confirmed")):
                if evidence.rejection.startswith("capture changed"):
                    self.log(f"capture rejected turn: lost={getattr(evidence, 'lost_frames', 0)}, "
                             f"restarts={getattr(evidence, 'capture_restarts', 0)}, "
                             f"hole={getattr(evidence, 'clock_hole_ms', 0.0):.0f} ms, "
                             f"ref_wins={getattr(evidence, 'reference_windows', 0)}, "
                             f"clip={getattr(evidence, 'clip_secs', 0.0):.2f} s")
                self._emit_hearing(evidence, t_end=t_end, near=near, near_any=near_any)
            else:                               # (round 6: a sound the near-end signal called the caller's is read even unconfirmed)
                hole_ms = getattr(evidence, "clock_hole_ms", 0.0)
                if hole_ms > 0 and not getattr(evidence, "reference_windows", 0):
                    self.log(f"clean turn kept despite {hole_ms:.0f} ms clock jitter (no playback reference)")
                self.turn_near.append((near, near_any))
                if early is not None:
                    self.turn_early.append(plan)
                    if hasattr(self, "turn_ended_at"):
                        self.turn_ended_at.append(time.monotonic())
                self.readings.put_nowait((audio, evidence, t_end, more))

    async def _split_still_open(self, t_end):
        """A part cut at the turn's longest length (split at a short pause) is `more` only while the caller goes on. Once the caller's
        silence after it has lasted the silence wait with no voice of the caller's again, nothing else will close the group: the
        core waited for a next part that never came, and a long passage stayed unsent until the caller's next word (seen on a call:
        22 s of silence after a split, released only by a later "hello"). Here the part closes the caller's turn instead."""
        wait = max(self.det.max_pause_secs, E.LONG_MAX_PAUSE_SECS)
        if t_end is not None:
            await asyncio.sleep(max(0.0, t_end + wait - time.monotonic()))
        going_on = self.det.open or self.det.voiced > 0 or not self.readings.empty()
        if not going_on:
            self.log("the caller's voice did not come back after the split: the caller's turn ends with this part")
        return going_on

    async def _read_both(self, pcm, speech_secs):
        """Run the active recogniser(s) on one piece of the caller's audio. -> (readings tuple, [seconds each took]).
        With engine = parakeet (default), only the primary Parakeet listener runs (no weak Moonshine second ear).
        A recogniser that fails gives an "error" reading."""
        t0 = time.monotonic()

        async def timed(fn, *args):             # (each reading's own finishing time, for the first-reading measure)
            try:
                r = await E.in_thread(fn, *args)
            except Exception as x:  # noqa: BLE001
                r = x
            return r, time.monotonic() - t0
        def run_second(buf, secs):
            try:
                return second_candidate(buf, secs)
            except TypeError:
                return second_candidate(buf)

        if E.ENGINE == "parakeet":
            jobs = [("parakeet tdt int8", timed(run_second, pcm, speech_secs))]
        else:
            jobs = [("parakeet tdt int8", timed(run_second, pcm, speech_secs)), (EARS.model_name, timed(first_candidate, pcm, speech_secs))]
        timed_outcomes = await asyncio.gather(*(coro for _, coro in jobs))
        readings = []
        for (name, _), (outcome, _) in zip(jobs, timed_outcomes):
            if isinstance(outcome, Exception):
                self.log(f"{name} failed: {type(outcome).__name__}")
                readings.append(K.Reading(name, verdict="error", reason=type(outcome).__name__))
            else:
                readings.append(outcome)
        return tuple(readings), [d for _, d in timed_outcomes]

    async def _turn_readings(self, audio, speech_secs, plan):
        """The readings of an ended turn: the early reading when it covers the turn (early_read.py), else the kept parts
        and a reading of the rest, else (no plan, or any doubt) both recognisers on the whole turn, as before.
        -> (readings, seconds each took, how)."""
        try:
            if plan is not None and not plan.parts and plan.last is not None:
                j = plan.last
                # (the first recogniser's "only a little speech" rule must see the same voice length as at the end)
                if j.speech_secs == speech_secs or min(j.speech_secs, speech_secs) >= 0.2:
                    readings, secs = await j.task
                    if not any(r.verdict == "error" for r in readings):
                        return readings, secs, "the early reading"
            elif plan is not None and plan.parts:
                seq = []
                for part in plan.parts:
                    readings, _ = await part.task
                    if not ER.clean(readings):
                        raise LookupError("a kept part was not read cleanly")
                    seq.append(readings)
                if plan.last is not None:
                    last, secs = await plan.last.task
                    last_len = plan.last.end - plan.last.start
                    how = f"{len(seq)} kept parts and the early reading"
                else:
                    rest = max(0.0, speech_secs - sum(p.speech_secs for p in plan.parts))
                    last, secs = await self._read_both(audio[plan.base:], round(rest, 3))
                    last_len = len(audio) - plan.base
                    how = f"{len(seq)} kept parts and the rest read now"
                if ER.clean(last):
                    return ER.merge(plan.parts, last_len, seq + [last]), secs, how
        except Exception as x:  # noqa: BLE001 (any doubt: the whole turn is read, as before)
            self.log(f"early reading not used: {type(x).__name__}")
        readings, secs = await self._read_both(audio, speech_secs)
        return readings, secs, "the whole turn"

    async def _reader(self):
        """Read acoustically eligible candidates in order. Keep independent readings as evidence."""
        while True:
            audio, acoustic, t_end, more = await self.readings.get()
            turn_early = getattr(self, "turn_early", None)
            plan = turn_early.popleft() if turn_early else None
            near, near_any = self.turn_near.popleft() if self.turn_near else (None, None)
            t0 = time.monotonic()
            self.reader_busy = True
            speech_secs = max(acoustic.detector_speech_secs, acoustic.caller_windows * E.WIN_SECS)
            gate = speaker_gate(self.log)
            skip_speaker = bool(
                gate is not None and near
                and getattr(acoustic, "over_my_voice", lambda *_: False)(C.YIELD_SECS)
            )
            speaker_fut = None
            if gate is not None and not skip_speaker:
                # Run speaker verification concurrently with STT so it never adds a serial spike after Parakeet.
                speaker_fut = asyncio.get_running_loop().run_in_executor(None, gate.check, audio, speech_secs)
            try:
                readings, done_s, how = await self._turn_readings(audio, speech_secs, plan)
                stt_now = time.monotonic()
                stt_s = stt_now - t0
                self.last_stt_at = stt_now
                if E.ENGINE == "parakeet":
                    if stt_s >= PARTIAL_COOLDOWN_COST_S:
                        self.partial_pause_until = stt_now + PARTIAL_COOLDOWN_S
                    elif stt_s < 0.5 and getattr(self, "partial_pause_until", 0.0) > 0.0:
                        self.partial_pause_until = 0.0
                ended_at = self.turn_ended_at.popleft() if getattr(self, "turn_ended_at", None) else None
                if ended_at is not None and t_end is not None:   # (measure only: where the time of hearing the caller goes)
                    job = plan.last if plan is not None else None
                    read_at = getattr(job, "started_at", None) if job is not None else None
                    self.log(f"turn timing: from the caller's last voice, turn ended +{ended_at - t_end:.3f} s, reading started "
                             f"{'+%.3f s' % (read_at - t_end) if read_at else 'at the end'}, words ready +{stt_now - t_end:.3f} s")
                self.log(f"recognizers finished in {stt_s:.2f} s ({stt_now - t_end:.2f} s after sound; "
                         f"{how})")
                if more:
                    more = await self._split_still_open(t_end)
            except BaseException:
                self.reader_busy = False
                if speaker_fut is not None and not speaker_fut.done():
                    speaker_fut.cancel()
                raise
            self.reader_busy = False
            self.prepare_voice()
            if gate is not None:                # (speaker.on: a voice that is not enrolled is not taken, e.g. a video)
                if skip_speaker:
                    # Playback overlap / AEC3 suppression degrades WeSpeaker cosine similarity; AEC3 + gate + _own_text
                    # already verify barge-in speech, so never silently drop a verified interruption on voice-print drift.
                    self.log("speaker: skipped (over my voice; near-end barge-in verified)")
                else:
                    t_spk = time.monotonic()
                    taken, why = await speaker_fut
                    spk_wait = time.monotonic() - t_spk
                    self.log(f"speaker: {why}" + (f" (+{spk_wait:.2f} s after STT)" if spk_wait >= 0.05 else ""))
                    if not taken:
                        ev = K.decide(acoustic, tuple(readings), caller_floor_secs=C.YIELD_SECS).evidence
                        self.log(f"hearing not admitted: {why}")
                        self.emit(C.HearingUncertain({**ev, "reason": why, "clarify": False}, more=more))
                        continue
            self._emit_hearing(acoustic, tuple(readings), more, t_end, near=near, near_any=near_any)
            try:                                # (measured beside, never acted on; no words in the log)
                m = NF.shadow(acoustic, tuple(readings), list(done_s), C.YIELD_SECS)
                self.log("first-reading measure: " + json.dumps(NF.public(m)))
            except Exception as x:  # noqa: BLE001
                self.log(f"first-reading measure failed: {type(x).__name__}")

    # ------------------------------------------------------------------------------------------------- the mouth
    def say(self, e: C.Say):
        self.q.append({"pid": e.pid, "turn": e.turn, "text": e.text, "sent": False, "complete": False})
        self.lat[e.pid] = time.monotonic()
        self.wake.set()

    def close(self, turn):
        self.closed.add(turn)

    def cut(self):
        self.gen += 1
        self.q.clear()
        self.ref.clear()
        self.chunk_secs.clear(), self.placed.clear(), self.made.clear()
        self.tail_until = time.monotonic() + VOICE_TAIL
        if self.by_gate is not None:
            self.by_gate["cut"] = True
        self.post({"type": "cut"})
        self.wake.set()

    def pause(self):
        """Round 8: hold my voice where it is (the leg keeps its buffer and plays silence; the reference after now is
        cleared). resume() continues the same sentence from that sample."""
        self.post({"type": "pause_voice"})

    def resume(self):
        self.post({"type": "resume_voice"})

    def duck(self, on):
        if DUCK_DB < 0:
            self.post({"type": "duck", "gain": round(DUCK_GAIN, 3)} if on else {"type": "unduck"})

    def on_page(self, j):
        """The page's reports about my audio."""
        t = j.get("type")
        if t == "playing":
            if any(p["pid"] == j.get("pid") for p in self.q):
                at = self.lat.pop(j.get("pid"), None)
                if at is not None:
                    self.log(f"piece {j.get('pid')} sounding {time.monotonic() - at:.2f} s after it was written")
                self.emit(C.PiecePlaying(j.get("pid")))
        elif t == "played":
            self.last_played_at = time.monotonic()
            self._log_played(j.get("pid"))
            self.ref = {k: r for k, r in self.ref.items() if k[0] != j.get("pid")}
            if any(p["pid"] == j.get("pid") and p["complete"] for p in self.q):
                self.q = [p for p in self.q if p["pid"] != j.get("pid")]
                self.tail_until = max(self.tail_until, time.monotonic() + VOICE_TAIL)
                self.emit(C.PiecePlayed(j.get("pid")))
                self.wake.set()
        elif t == "sched":
            # (kept, not popped: a resumed pause schedules the same chunks again at their new time)
            ref = self.ref.get((int(j.get("pid") or 0), int(j.get("seq") or 0)))
            self._measure_placed(int(j.get("pid") or 0), int(j.get("seq") or 0), float(j.get("at") or 0) / 1000.0)
            if ref is not None:
                self.hearing.place(int(j.get("pid") or 0), float(j.get("at") or 0), ref)
        elif t == "cut_at":
            self.hearing.echo.cut(float(j.get("at") or 0))
        elif t == "duck_at":
            self.hearing.duck(float(j.get("at") or 0), float(j.get("gain") or 1.0))

    def _measure_placed(self, pid, seq, at):
        """Measure only: where the page placed a chunk of my sentence. A chunk placed later than the end of the one before
        it in the same sentence is a hole in that sentence's sound. A chunk placed again (a resumed pause) is not a hole."""
        try:
            secs = float(self.chunk_secs.get((pid, seq), 0.0))
            m = self.placed.get(pid)
            if m is None:
                before = None if self.placed_end is None else max(0.0, at - self.placed_end)
                m = self.placed[pid] = {"seq": seq, "end": at + secs, "holes": 0, "hole_s": 0.0, "longest": 0.0,
                                        "before": before, "secs": secs}
            elif seq > m["seq"]:
                hole = at - m["end"]
                if hole > PLACED_HOLE_S:
                    m["holes"] += 1
                    m["hole_s"] += hole
                    m["longest"] = max(m["longest"], hole)
                m["seq"], m["end"], m["secs"] = seq, at + secs, m["secs"] + secs
            else:
                m["seq"], m["end"] = seq, at + secs
            self.placed_end = max(self.placed_end or 0.0, m["end"])
        except Exception:  # noqa: BLE001 (a measure never breaks the voice)
            pass

    def _log_played(self, pid):
        """Measure only: one line per sentence of mine the page says it played: what was made, how it was placed."""
        try:
            pid = int(pid or 0)
            m, made = self.placed.pop(pid, None), self.made.pop(pid, None)
            for k in [k for k in self.chunk_secs if k[0] == pid]:
                del self.chunk_secs[k]
            if m is None and made is None:
                return
            parts = []
            if made is not None:
                parts.append(f"{made[0]:.2f} s of sound made in {made[1]:.2f} s ({made[2]})")
            if m is not None:
                parts.append("silence before it " + ("none measured" if m["before"] is None else f"{m['before']:.2f} s"))
                parts.append(f"{m['holes']} holes inside it" + (f" ({m['hole_s']:.2f} s, longest {m['longest']:.2f} s)"
                                                                 if m["holes"] else ""))
            self.log(f"piece {pid} played: " + "; ".join(parts))
        except Exception:  # noqa: BLE001
            pass

    def _piece_failed(self, p, reason):
        """A failed segment must not be turned into a successful playback receipt."""
        pid = p["pid"]
        if not any(q["pid"] == pid for q in self.q):
            return
        self.q = [q for q in self.q if q["pid"] != pid]
        self.ref = {k: ref for k, ref in self.ref.items() if k[0] != pid}
        self.lat.pop(pid, None)
        self.placed.pop(pid, None), self.made.pop(pid, None)
        self.chunk_secs = {k: v for k, v in self.chunk_secs.items() if k[0] != pid}
        self.tail_until = max(self.tail_until, time.monotonic() + VOICE_TAIL)
        # The browser may already have a partial segment queued. Ask it to
        # stop this piece specifically; do NOT send the successful end bit.
        self.post({"type": "piece_failed", "pid": pid})
        self.emit(C.PieceFailed(pid, reason))
        self.wake.set()

    def prepare_voice(self):
        """Make the voice stream for my next reply now, in the background (the caller's words are being sent to the copy). One at
        a time; a stream made and not used waits for the next reply."""
        if not hasattr(self, "spare_voice") or getattr(self, "ended", True):
            return                              # (a test's bare shell: no mouth)
        if self.spare_voice is None:
            self.spare_voice = asyncio.ensure_future(E.in_thread(lambda: MO.Stream(B.MOUTH, VOICE, max_secs=STREAM_SECS)))

    async def _take_voice(self):
        spare, self.spare_voice = getattr(self, "spare_voice", None), None
        if spare is not None:
            try:
                return await spare
            except Exception as x:  # noqa: BLE001 (made again below, as before)
                self.log(f"voice stream made ahead failed: {type(x).__name__}")
        return await E.in_thread(lambda: MO.Stream(B.MOUTH, VOICE, max_secs=STREAM_SECS))

    def prepare(self, e):
        """(2026-12-05) A sentence held only by the caller's quiet time (core.Prepare): make its voice now into a queue; nothing is sent
        to the page until its Say. One at a time; a newer one replaces it."""
        if not hasattr(self, "prep") or getattr(self, "ended", True):
            return
        old = self.prep
        if old is not None:
            if old["pid"] == e.pid:
                return
            self._drop_prep()
        prep = {"pid": e.pid, "turn": e.turn, "text": e.text, "gen": self.gen, "q": asyncio.Queue(), "stream": None}
        self.prep = prep
        prep["task"] = asyncio.ensure_future(self._prepare_run(prep))

    def _drop_prep(self):
        prep, self.prep = self.prep, None
        if prep is not None and prep.get("stream") is not None:
            prep["stream"].stop.set()

    async def _prepare_run(self, prep):
        import soxr
        st = await self._take_voice()
        prep["stream"] = st
        if self.prep is not prep or prep["gen"] != self.gen:
            st.stop.set()
            return
        rate = int(self.info.get("ctx_rate") or 48000)
        prep["to_out"] = soxr.ResampleStream(B.MOUTH.rate, rate, 1, dtype="float32") if rate != B.MOUTH.rate else None
        prep["to_ref"] = soxr.ResampleStream(B.MOUTH.rate, 16000, 1, dtype="float32")
        self._synth(asyncio.get_running_loop(), st, prep["text"], False, prep["to_out"], prep["to_ref"], prep["q"])

    @staticmethod
    def _synth(loop, st, text, last, to_out, to_ref, q_out):
        """Make one sentence's voice on the stream in a thread; its chunks (pcm at the page's rate, 16 kHz reference,
        seconds) go to q_out, then None (or the exception)."""
        def run():
            try:
                for x in st.segment(text, last=last):
                    o = to_out.resample_chunk(x, last=False) if to_out is not None else x
                    r = to_ref.resample_chunk(x, last=False)
                    loop.call_soon_threadsafe(q_out.put_nowait, ((np.clip(o, -1, 1) * 32767).astype("<i2").tobytes(), np.asarray(r, dtype=np.float32), len(x) / st.rate))
                if last and not st.stop.is_set():
                    empty = np.zeros(0, dtype=np.float32)
                    o = to_out.resample_chunk(empty, last=True) if to_out is not None else empty
                    r = to_ref.resample_chunk(empty, last=True)
                    if len(o) or len(r):
                        loop.call_soon_threadsafe(q_out.put_nowait, ((np.clip(o, -1, 1) * 32767).astype("<i2").tobytes(), np.asarray(r, dtype=np.float32), 0.0))
                loop.call_soon_threadsafe(q_out.put_nowait, None)
            except Exception as e:  # noqa: BLE001
                loop.call_soon_threadsafe(q_out.put_nowait, e)
        loop.run_in_executor(None, run)

    async def _mouth(self):
        """ONE CONTINUOUS STREAM PER TURN, ONE SENTENCE PER SEGMENT (speech). A sentence is the unit everywhere: the core's
        piece, the transcript's line, the speech model's chunk. So each sound chunk belongs to exactly one sentence, the page
        reports a sentence as finished when its own sound is out, and the transcript holds exactly what was played. (Until
        2026-11-23 every sentence after the first went to the model as one long piece: beyond the model's range, see
        speech.Stream.chunks, and with the sentence boundaries only estimated from letter counts.)"""
        import soxr
        rate = int(self.info.get("ctx_rate") or 48000)
        loop = asyncio.get_running_loop()
        uv = None                           # the turn being voiced
        while True:
            p = next((x for x in self.q if not x["sent"]), None)
            if p is None:
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), 0.1)
                except asyncio.TimeoutError:
                    pass
                continue
            gen = self.gen
            if self._hold_start():
                # round 5: NO sentence of mine starts (a new turn, the next sentence of a reply, "I didn't catch that")
                # while there is near-end voice, even before any detector or gate has called it the caller's
                await asyncio.sleep(0.05)
                continue
            p["sent"] = True
            made_from, fresh = time.monotonic(), uv is None or uv["turn"] != p["turn"] or uv["gen"] != gen
            prep, made = getattr(self, "prep", None), None
            if prep is not None and prep["pid"] == p["pid"] and prep["gen"] == gen and prep["text"] == p["text"] and fresh:
                self.prep = None
                try:
                    await prep["task"]
                except Exception as x:  # noqa: BLE001 (made the usual way below)
                    self.log(f"voice made ahead failed: {type(x).__name__}")
                if prep.get("to_ref") is not None and prep.get("stream") is not None:
                    made = prep
            elif prep is not None and (prep["gen"] != gen or prep["pid"] == p["pid"] or fresh):
                self._drop_prep()           # (another sentence starts, or a cut: the voice made ahead is not used)
            try:
                if made is not None:
                    if uv is not None and uv["stream"] is not None:
                        uv["stream"].stop.set()
                    uv = {"turn": p["turn"], "gen": gen, "stream": made["stream"], "play_end": 0.0,
                          "to_out": made["to_out"], "to_ref": made["to_ref"]}
                elif uv is None or uv["turn"] != p["turn"] or uv["gen"] != gen:
                    if uv is not None and uv["stream"] is not None:
                        uv["stream"].stop.set()
                    uv = {"turn": p["turn"], "gen": gen, "stream": None, "play_end": 0.0,
                          "to_out": soxr.ResampleStream(B.MOUTH.rate, rate, 1, dtype="float32") if rate != B.MOUTH.rate else None,
                          "to_ref": soxr.ResampleStream(B.MOUTH.rate, 16000, 1, dtype="float32")}
                last = p["turn"] in self.closed and not any(not q["sent"] and q["turn"] == p["turn"] for q in self.q)
                if uv["stream"] is None or uv["stream"].secs > STREAM_SECS - 10:
                    uv["stream"] = await self._take_voice()
                else:
                    if uv["stream"].secs > STREAM_SECS - 18:
                        self.prepare_voice()        # pre-warm rollover stream before hitting STREAM_SECS - 10
                    if time.monotonic() > uv["play_end"]:
                        uv["stream"].gap()
            except Exception as exc:  # noqa: BLE001
                self.log(f"voice failed to initialize: {type(exc).__name__}")
                if uv is not None and uv["stream"] is not None:
                    uv["stream"].stop.set()
                uv = None
                if gen == self.gen and not self.ended:
                    self._piece_failed(p, f"synthesis initialization failed: {type(exc).__name__}")
                continue
            st = uv["stream"]
            if made is not None:
                q_out = made["q"]           # (its voice is being made, or made, already)
            else:
                q_out = asyncio.Queue()
                self._synth(loop, st, p["text"], last, uv["to_out"], uv["to_ref"], q_out)
            seq, err, sounded = 0, None, False
            while True:
                item = await q_out.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    err = item
                    break
                if gen != self.gen or self.ended:
                    st.stop.set()
                    continue
                pcm, ref, dur = item
                if not pcm:
                    continue
                sounded = sounded or bool(np.any(np.frombuffer(pcm, dtype="<i2")))
                if seq == 0:
                    await self._clear_to_start(gen)     # (round 8: checked again at the first sound, after synthesis)
                    if gen != self.gen or self.ended:
                        st.stop.set()
                        continue
                    self.post({"type": "say", "pid": p["pid"], "uid": p["turn"], "kind": "talk", "text": p["text"]})
                    self.said_log.append((time.monotonic(), p["text"]))
                self.ref[(p["pid"], seq)] = ref
                self.chunk_secs[(p["pid"], seq)] = dur
                self.post(struct.pack("<IIII", CHUNK_MAGIC, p["pid"], seq, rate) + pcm)
                uv["play_end"] = max(time.monotonic(), uv["play_end"]) + dur
                seq += 1
            if gen != self.gen or self.ended:
                continue
            if err is not None or not sounded:
                reason = f"synthesis failed: {type(err).__name__}" if err is not None else "no audible audio was synthesized"
                self.log(f"voice: {reason}")
                st.stop.set()
                uv = None
                self._piece_failed(p, reason)
                continue
            p["complete"] = True
            self.last_tts_at = time.monotonic()
            if last:
                uv["stream"] = None             # (its turn is over: its decoder state is not kept between turns)
            self.made[p["pid"]] = (sum(v for k, v in self.chunk_secs.items() if k[0] == p["pid"]), time.monotonic() - made_from,
                                   ("new voice stream" if fresh else "same voice stream") + (", last of its turn" if last else ""))
            self.post(struct.pack("<IIII", CHUNK_MAGIC, p["pid"], seq | 0x80000000, rate))      # this sentence is all out
            if last:
                uv = None

    async def end(self):
        self.log(f"the sound gate over this call: {self.hearing.gate.measured()}")
        self.ended = True
        self.gen += 1
        for t in self.tasks:
            t.cancel()
