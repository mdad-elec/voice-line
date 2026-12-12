"""Is THE CALLER speaking while our voice sounds? Decided from SOUND only (design §10c, 2026-11-14). Words never decide this; they
may only confirm, after the sound has.

Two witnesses, per 32 ms window, each judged against what it has MEASURED of our own voice in this call:
  canceller  the mic with our voice removed (AEC3, reference = the audio we played, on the page's clock). Its voice
             activity counts when the cancelled energy is clearly above what the canceller leaves of our voice here.
  echo path  the RAW mic: when it is clearly LOUDER than our voice reaches the mic in this call, the excess is the caller (AEC3
             suppresses everything, the caller's words included, for a few hundred ms at the start of a line; the raw mic has no
             such blind spot).

THE START OF EACH LINE IS ITS OWN STATE (review 2026-11-14 §2.2, a real phone call). On the caller's iPhone the phone's own
echo canceller let a 0.3-0.5 s burst of our voice through at each playback onset (-18 to -48 dB against -58 to -92 dB
steady), arriving 0.6-0.9 s after the line's audio started on the page clock (the phone's output path is that late).
The gate judged those bursts against its TYPICAL measurement and cut the voice 8 times in 116 s with nobody speaking. Now:
  - ONSET = the first ONSET_SECS after our voice resumes from silence (QUIET_WINS), long enough to cover the device's
    output delay, the burst and its decay measured on that call (~0.5 + 0.5 + 1 s). Inside it a window is THE CALLER only if BOTH
      (a) the raw mic is above the LOUDEST onset leftover measured in this call (not p90), and
      (b) it is a voice that is not ours: the last 128 ms of the mic are NOT coherent with anything we played in the
          last ONSET_SECS (normalised cross-correlation of the pre-emphasised waveforms under COHERENT, 0.65, at every delay).
          A leaked burst is our own waveform, delayed and distorted: coherence 0.70-0.96 measured on the phone model
          (bench note B17); the caller's voice against our line: p99 0.42, max 0.61 (one window of 3515). (A pitch-track test was measured first and
          rejected: our voice alba and a male voice share 100-140 Hz, and it took the caller for us in 9 of 39 stretches.)
  - outside onsets the gate is as before (both of the caller's real cuts in that call were right).
DUCK, THEN DECIDE (§2.3). A sound start (START_WINS windows) DUCKS the voice (the call lowers it -15 dB at once). It is
CONFIRMED as the caller after CONFIRM_WINS windows of the caller (~0.3 s), or released when the caller is not there for RELEASE_WINS windows
(a burst, a cough, a door: a dip under 0.5 s, no restart). A released duck teaches the gate: its level is stored as our
voice for that state, so the next burst of that size is not even ducked. What a confirmed sound is (a word, a
backchannel) is the call's to judge from the words afterwards.
Each window's verdict is kept (`log`) so the hearing contract can ask, for any stretch of the caller's turn, whether the sound was
the caller's or explained by our own voice (the design rule: our own audio never becomes the caller's words).
"""
from __future__ import annotations

import collections

import numpy as np

from . import config

CFG = config.settings().gate
VAD_ON = CFG.vad
START_WINS = CFG.wins              # 3 x 32 ms: duck
CONFIRM_WINS = CFG.confirm_wins   # ~0.32 s of the caller in all: the caller is speaking
RELEASE_WINS = CFG.release_wins    # ~0.19 s with no the caller: the duck is released
SHORT_WORD_WINS = 5                                                    # ~0.16 s of a voice not ours: a word, read
DUCK_MAX_WINS = CFG.duck_max_wins # ~0.9 s ducked without confirmation: released
LAG_WINS = CFG.lag_wins           # our voice reaches the mic up to 320 ms later (delay + room)
K_RAW_DB = CFG.k_raw_db
K_CAN_DB = CFG.k_can_db
ONSET_SECS = CFG.onset_s   # 11-14: bursts arrived 0.6-0.9 s into a line, lasted 0.3-0.5 s, then decayed ~50 dB over ~1 s
ONSET_WINS = int(round(ONSET_SECS / 0.032))
QUIET_WINS = 10                                                        # 320 ms of no reference = the next sound is an onset
ONSET_EXCESS_DB = CFG.onset_excess_db
CLEAN_DB = CFG.clean_db        # echo path at or under this: the ears take the raw mic
MIN_SAMPLES = CFG.min_samples
HIST = 150
STEADY_PRIOR = CFG.steady_prior
# Which part of what a witness measured counts as "our voice at its loudest here". Steady: the raw mic's echo path is
# stable (p90); the canceller's leftovers are not (its loudest). ONSETS: the loudest, for both (§2.2 (a)).
PCT = {("raw", "steady"): CFG.raw_pct, ("can", "steady"): CFG.can_pct,
       ("raw", "onset"): 100.0, ("can", "onset"): 100.0}
REF_ON = 1e-4                                                          # reference energy that counts as our voice sounding (-40 dBFS)
COHERENT = CFG.coherent     # (b): at or above, the mic's sound is our own waveform
RESID_DB = CFG.resid_db         # (c): the canceller removed more than this: ours (0 = off)
CONTINUATION_S = CFG.continuation_s   # (2026-12-04) the caller's voice back this soon after the caller's last voice: see window()
COH_WINS = 4                                                           # (b) looks at the last 4 windows (128 ms) of the mic


def _db(v):
    return None if v is None else round(10 * np.log10(max(v, 1e-12)), 1)


def coherence(mic, ref):
    """Highest |normalised cross-correlation| of `mic` (the last 128 ms) against any equally long stretch of `ref` (what
    we played over the last ONSET_SECS + 128 ms), both pre-emphasised so the low-frequency body of any voice does not
    correlate with any other. 1.0 = the mic is our own sound, delayed and scaled."""
    m, r = np.diff(np.asarray(mic, np.float64)), np.diff(np.asarray(ref, np.float64))
    L, n = len(m), len(r)
    em = float(np.sum(m * m))
    if L < 256 or n < L or em <= 0:
        return 0.0
    N = 1 << int(np.ceil(np.log2(n + L)))
    c = np.fft.irfft(np.fft.rfft(r, N) * np.fft.rfft(m[::-1], N), N)[L - 1:n]
    e = np.concatenate([[0.0], np.cumsum(r * r)])
    er = e[L:n + 1] - e[:n - L + 1]
    ok = er > L * 1e-7
    if not ok.any():
        return 0.0
    return float(np.max(np.abs(c[ok]) / np.sqrt(er[ok] * em)))


class BargeGate:
    def __init__(self):
        self.ref = collections.deque(maxlen=max(LAG_WINS, ONSET_WINS) + 1)
        self.ref_wav = collections.deque(maxlen=ONSET_WINS + COH_WINS + 1)     # 512-sample windows of what we played
        self.mic_wav = collections.deque(maxlen=COH_WINS)
        self.h = {(w, c): collections.deque(maxlen=HIST) for w in ("raw", "can") for c in ("onset", "steady")}
        self._h_ver = {}
        self._pct_cache = {}
        self._ours_cache = None
        self.run = 0
        self.quiet = QUIET_WINS
        self.since_on = 10 ** 6
        self.state = "idle"             # idle | ducked | the caller's (confirmed, until the call says the caller's turn is over)
        self.duck = None                # the open duck: {start, wins, voice, miss, cls, ratios}
        self.n = 0                      # window counter (the clock of `log`)
        self.now = None                 # the current window's time (set by the caller; None: no continuation rule)
        self.caller_back_by = float("-inf")   # the caller's last voice + CONTINUATION_S (set by the call when the caller's turn ends)
        self.log = collections.deque(maxlen=2000)     # (n, ref sounding, vad raw on, the caller) per window
        self.stats = {"windows": 0, "voice_windows": 0, "by_canceller": 0, "by_echo_path": 0, "starts": 0, "ducks": 0, "confirmed": 0,
                      "released": 0, "released_ours_by_coherence": 0, "onset_windows_ours_by_coherence": 0}

    # ------------------------------------------------------------------ measurements
    def _record_h(self, key, val):
        self.h[key].append(val)
        self._h_ver[key] = self._h_ver.get(key, 0) + 1
        self._pct_cache.pop(key, None)

    def _pct(self, key):
        d = self.h[key]
        if len(d) < MIN_SAMPLES:
            return None
        ver = (self._h_ver.get(key, 0), len(d))
        hit = self._pct_cache.get(key)
        if hit is None or hit[0] != ver:
            val = float(np.percentile(np.fromiter(d, float, count=len(d)), PCT[key]))
            self._pct_cache[key] = (ver, val)
            return val
        return hit[1]

    def level(self, who, cls):
        """What this witness has measured of our voice for this part of a line (energy ratio to the reference), or None."""
        steady = self._pct((who, "steady"))
        onset = self._pct((who, "onset"))
        if cls == "steady":
            return steady if steady is not None or not STEADY_PRIOR else onset
        prior = None if steady is None else steady * 10 ** (ONSET_EXCESS_DB / 10)
        if onset is None:
            return prior
        return max(onset, steady or 0.0)

    def ears_clean(self):
        g = self.level("raw", "steady")
        on = self._pct(("raw", "onset"))
        return g is not None and _db(g) <= CLEAN_DB and on is not None and _db(on) <= CLEAN_DB + ONSET_EXCESS_DB

    def measured(self):
        return {"echo_path_db": _db(self.level("raw", "steady")), "echo_path_onset_db": _db(self._pct(("raw", "onset"))),
                "canceller_leftover_db": _db(self.level("can", "steady")), "canceller_leftover_onset_db": _db(self._pct(("can", "onset"))),
                "samples": {f"{w}/{c}": len(v) for (w, c), v in self.h.items()}, "ears": "raw" if self.ears_clean() else "cancelled", **self.stats}

    # ------------------------------------------------------------------ one window
    def _ours(self):
        if self._ours_cache is not None:
            return self._ours_cache
        if len(self.mic_wav) < COH_WINS or not self.ref_wav:
            self._ours_cache = False
            return False
        self._ours_cache = coherence(np.concatenate(self.mic_wav), np.concatenate(self.ref_wav)) >= COHERENT
        return self._ours_cache

    def _recent_ref_max(self):
        n = len(self.ref)
        take = min(n, LAG_WINS + 1)
        m = 0.0
        for i in range(n - take, n):
            v = self.ref[i]
            if v > m:
                m = v
        return m

    def window(self, conf_can, e_can, conf_raw, e_raw, e_ref, mic_win=None, ref_win=None):
        """One 32 ms window (`mic_win`, `ref_win`: its raw mic and reference samples, float32 at 16 kHz).
        -> None | "start" (the caller started with no voice of ours sounding) | "duck" | "confirm" | "release"."""
        self.n += 1
        self._ours_cache = None
        self.stats["windows"] += 1
        if e_ref > REF_ON:
            if self.quiet >= QUIET_WINS:
                self.since_on = 0
            self.quiet = 0
        else:
            self.quiet += 1
        self.ref.append(e_ref)
        self.ref_wav.append(np.zeros(512, np.float32) if ref_win is None else ref_win)
        self.mic_wav.append(np.zeros(512, np.float32) if mic_win is None else mic_win)
        recent_ref = self._recent_ref_max()
        sounding = recent_ref > REF_ON
        onset = self.since_on < ONSET_WINS and max(self.ref) > REF_ON
        is_caller = False
        if sounding or onset:
            cls = "onset" if onset else "steady"
            self.since_on += 1
            self.stats["voice_windows"] += 1
            pred = max(self.ref) if onset else recent_ref
            # (2026-12-04) the onset bar (onset_excess_db over the steady echo) exists for bursts of OUR line's start. When
            # the caller's voice comes back within CONTINUATION_S of the caller's last voice, it is the rest of the caller's sentence after a pause
            # that our reply happened to start in (3 Dec/4 Dec benches: the caller's second halves "released: not the caller's voice" and
            # dropped). It is judged against the steady echo; the canceller (RESID_DB) and waveform tests below still apply.
            cont = onset and CONTINUATION_S > 0 and self.now is not None and self.now <= self.caller_back_by
            judge = "steady" if cont else cls
            g, rho = self.level("raw", judge), self.level("can", judge)
            if cont:
                self.stats["continuation_windows"] = self.stats.get("continuation_windows", 0) + 1
                if self.duck is not None:
                    self.duck["cont"] = True
            by_can = rho is not None and conf_can >= VAD_ON and e_can >= rho * pred * 10 ** (K_CAN_DB / 10)
            by_raw = g is not None and conf_raw >= VAD_ON and e_raw >= g * pred * 10 ** (K_RAW_DB / 10)
            if g is None and rho is None:
                # (J) NOTHING MEASURED YET: the first moments of a call's first line, or the caller has been speaking since before it began
                # (then no window of "our voice alone" exists to measure). The gate was deaf here, and the caller's words over the greeting
                # were never heard. The tail's rule applies: a voice on the raw mic that is not our own waveform is the caller.
                by_raw = conf_raw >= VAD_ON and not self._ours()
                self.stats["by_voice_unmeasured"] = self.stats.get("by_voice_unmeasured", 0) + int(by_raw)
            is_caller = by_can or by_raw
            if is_caller and RESID_DB and e_can < e_raw * 10 ** (-RESID_DB / 10):
                # (c) round 2 (2026-11-28): the canceller removed more than RESID_DB of this window: the sound is explained by
                # what we played, whatever the raw mic's level. Echo bench, nobody speaking: the false windows came from the raw
                # witness with the canceller removing a median 35.8 dB; in the caller's barge-ins it removed ~0 dB (p10 4 dB).
                is_caller = False
                self.stats["windows_ours_by_canceller"] = self.stats.get("windows_ours_by_canceller", 0) + 1
            if is_caller and self._ours():
                # (b) the mic's sound is our own waveform: not the caller, whatever its level. At the onset AND in the steady part
                # (2026-11-28): the leftovers are learned only from windows where the canceller output did not sound
                # like a voice, so a voice-like leak of our own sound (a delay change, a codec or phone-canceller artefact)
                # was above the steady bar by construction; an earlier build confirmed 74 of 95 ducks (an older one over WebRTC: 22 of 208).
                is_caller = False
                self.stats["onset_windows_ours_by_coherence" if onset else "steady_windows_ours_by_coherence"] = \
                    self.stats.get("onset_windows_ours_by_coherence" if onset else "steady_windows_ours_by_coherence", 0) + 1
            if is_caller:
                self.stats["by_canceller"] += int(by_can)
                self.stats["by_echo_path"] += int(by_raw and not by_can)
            elif conf_can < 0.3 and self.state == "idle" and (cls == "steady" or conf_raw < VAD_ON or self._ours()):
                # our voice alone, as far as the canceller can tell: what the mic and the canceller make of it here. At a
                # line's start the canceller hears nothing of THE CALLER either (AEC3 suppresses everything there), so a voice on
                # the raw mic that is not our own waveform is never stored as ours (it would raise the onset bar to the caller's
                # level: found in the 11-14 matrix, "Stop." 0.2 and 1.2 s into a line was missed)
                self._record_h(("raw", cls), e_raw / pred)
                self._record_h(("can", cls), e_can / pred)
            if self.duck is not None:
                self.duck["ratios"].append((cls, e_raw / pred, e_can / pred))
                if not is_caller and conf_raw >= VAD_ON and self._ours():
                    self.duck["ours"] = True
        else:
            cls = None
            # the TAIL: nothing of ours plays now, but it did within ONSET_SECS and a phone's output path can be ~0.5 s
            # late: a voice here is the caller only if it is not our own waveform (seen in the replay: our line's echo after
            # it ended was taken for the caller and cut the next line)
            tail = max(self.ref) > REF_ON
            is_caller = conf_raw >= VAD_ON and not (tail and self._ours())
            self.since_on += 1
            sounding = tail
        self.log.append((self.n, bool(sounding or onset), conf_raw >= VAD_ON, is_caller))
        return self._step(is_caller, sounding or onset, cls)

    # ------------------------------------------------------------------ duck, then decide
    def _step(self, is_caller, ours_sounding, cls):
        self.run = self.run + 1 if is_caller else 0
        if self.state == "idle":
            if self.run == START_WINS:
                self.stats["starts"] += 1
                if not ours_sounding:
                    # no sound of ours can reach the mic: a voice here is the caller (the call ducks + confirms at once when its
                    # voice is about to play: audio sent, not yet sounding; seen in the 11-14 replay, the caller's 6 s were lost)
                    self.state = "caller"
                    return "start"
                self.state = "ducked"
                self.stats["ducks"] += 1
                self.duck = {"start": self.n - START_WINS + 1, "wins": START_WINS, "voice": START_WINS, "miss": 0, "cls": cls, "ratios": []}
                return "duck"
            return None
        if self.state == "ducked":
            d = self.duck
            d["wins"] += 1
            if is_caller:
                d["voice"] += 1
                d["miss"] = 0
            else:
                d["miss"] += 1
            if d["voice"] >= CONFIRM_WINS:
                self.state = "caller"
                self.cont_confirmed = bool(d.get("cont"))
                self.stats["confirmed"] += 1
                return "confirm"
            if d["miss"] >= RELEASE_WINS or d["wins"] >= DUCK_MAX_WINS:
                if not d.get("ours") and d["voice"] >= SHORT_WORD_WINS:
                    # a short voice that ended and was not our own sound ("Stop.", "Yes."): confirmed so the caller's turn is READ;
                    # the words decide (a reaction, a stop, or nothing). Found in the 11-14 matrix: released, it was lost.
                    self.state = "caller"
                    self.cont_confirmed = bool(d.get("cont"))
                    self.stats["confirmed"] += 1
                    return "confirm"
                return self.release(learn=True)
        elif self.state == "caller":
            self.caller_quiet = 0 if is_caller else getattr(self, "caller_quiet", 0) + 1
            if self.caller_quiet >= 47:        # 1.5 s without the caller and no turn reported over (it never opened): judge afresh
                self.done()
        return None

    def release(self, learn=False):
        """The duck was not the caller (or the call says so): back to idle. With `learn`, what the mic heard during the duck is
        stored as our own voice for that state, so a burst of that size is not ducked again."""
        d, self.duck = self.duck, None
        self.last_duck = d              # (measure only: the call logs what the released duck saw)
        was = self.state
        self.state, self.run = "idle", 0
        if d is not None and learn:
            self.stats["released"] += 1
            if d.get("ours"):
                # proven ours (our own waveform): its level is our voice in this state. A cough or a door teaches nothing.
                self.stats["released_ours_by_coherence"] += 1
                for cls, r_raw, r_can in d["ratios"]:
                    self._record_h(("raw", cls), r_raw)
                    self._record_h(("can", cls), r_can)
        return "release" if was == "ducked" else None

    def done(self):
        """The caller's turn is over (the call read it): the next sound is judged afresh."""
        self.duck, self.state, self.run, self.caller_quiet = None, "idle", 0, 0
        self.cont_confirmed = False

    def caller_share(self, first_n, last_n):
        """For windows first_n..last_n: (seconds judged the caller's, seconds of voice explained by our own sound). The hearing
        contract: a turn whose voiced sound is all explained by our voice is not the caller's words, whatever a recogniser reads."""
        caller = ours = 0
        for n, sounding, vad, h in self.log:
            if first_n <= n <= last_n:
                caller += int(h)
                ours += int(vad and sounding and not h)
        return caller * 0.032, ours * 0.032
