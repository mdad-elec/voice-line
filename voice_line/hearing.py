"""The hearing boundary: acoustic attribution and transcription are distinct.

The VAD and Smart Turn can tell us that a candidate ended, and the recognisers
can tell us which words a waveform resembles. Neither supplies proof that
the waveform was the caller's voice. Only explicit acoustic attribution can
open the path to a caller utterance. Keep the independent readings even when
they agree; a missing second reading is not agreement.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import difflib
import re


CLEAN_CLOCK_HOLE_MIN_MS = 1500.0        # on clean speech (no playback ref), ignore minor WebRTC clock/anchor jitter
CLEAN_CLOCK_HOLE_SHARE = 0.15           # only reject clean speech when missing clock exceeds both min_ms and 15% of clip


@dataclass(frozen=True)
class AcousticEvidence:
    origin: str                  # clean VAD start | provisional barge gate
    gate_confirmed: bool
    first_window: int
    last_window: int
    caller_windows: int
    reference_windows: int
    echo_voice_windows: int
    detector_speech_secs: float
    clip_secs: float
    ended_by: str
    lost_frames: int = 0
    capture_restarts: int = 0
    clock_hole_ms: float = 0.0
    reference_diagnostics: dict | None = None  # optional diagnostic; never an admission predicate
    # Seconds of caller-attributed voice in windows where none of my playback
    # (direct or its held tail) was present. None = not measured (counts as 0).
    clean_caller_secs: float | None = None
    # Per-turn acoustic signal quality (populated from already-computed window energy & VAD).
    voiced_rms_db: float | None = None
    snr_db: float | None = None
    vad_max: float | None = None

    def over_my_voice(self, caller_floor_secs):
        """Overlap is a property of windows, not of a turn. A turn is over my
        voice only while its caller evidence lies inside my playback: once the caller's
        voice outside my playback reaches what already takes the floor from me,
        the turn stands on clean caller sound, as a clean VAD turn does."""
        return bool(self.reference_windows) and (self.clean_caller_secs or 0.0) < caller_floor_secs

    @property
    def rejection(self):
        if self.origin == "gate" and not self.gate_confirmed:
            return "acoustic gate never confirmed the caller"
        if self.reference_windows and not self.caller_windows:
            return "no caller-attributed window while playback reference was present"
        if self.lost_frames or self.capture_restarts:
            return "capture changed or lost frames during the candidate"
        if self.clock_hole_ms > 0:
            # When playback reference is present, any clock hole can misalign the AEC3 timeline and leak echo.
            # On clean speech with zero playback reference, brief WebRTC jitter or clock re-anchoring (e.g. 94 ms
            # in a 22 s turn) must not discard the caller's words unread.
            if self.reference_windows or self.clock_hole_ms > max(
                CLEAN_CLOCK_HOLE_MIN_MS, CLEAN_CLOCK_HOLE_SHARE * self.clip_secs * 1000.0
            ):
                return "capture changed or lost frames during the candidate"
        return None


def reference_diagnostics(first, last, gate_history, direct_history):
    """Summarize measured reference context, without changing acoustic attribution.

    `direct` means energy in the reference window scheduled on the existing
    echo clock, not proof of sound at the handset speaker. Residual windows
    include the gate's lag/onset/tail hold and quiet gaps; use the positional
    fields to distinguish a tail after the final direct window from gaps.
    Missing history must not look like zero reference.
    """
    gates = {n: (ref, raw_voice, caller) for n, ref, raw_voice, caller in gate_history if first <= n <= last}
    direct = {n: active for n, active in direct_history if first <= n <= last}
    total = max(0, last - first + 1)
    observed = sorted(gates.keys() & direct.keys())
    missing = total - len(observed)
    active = [n for n in observed if direct[n]]
    residual = [n for n in observed if gates[n][0] and not direct[n]]
    reference = [n for n in observed if gates[n][0] or direct[n]]
    post = [n for n in observed if reference and n > reference[-1] and gates[n][2]]
    return {
        "complete": total > 0 and missing == 0,
        "measured_windows": len(observed), "missing_windows": missing,
        "direct_reference_windows": len(active), "residual_reference_windows": len(residual),
        "first_direct_window": active[0] if active else None,
        "last_direct_window": active[-1] if active else None,
        "first_reference_window": reference[0] if reference else None,
        "last_reference_window": reference[-1] if reference else None,
        "caller_direct_windows": sum(gates[n][2] for n in active),
        "caller_residual_windows": sum(gates[n][2] for n in residual),
        "caller_after_reference_windows": len(post),
        "post_reference_windows": last - reference[-1] if reference and missing == 0 else None,
        "direct_without_gate_reference_windows": sum(not gates[n][0] for n in active),
    }


def diagnostic_suffix(pcm, acoustic, *, min_caller_windows=16):
    """OFFLINE analysis only: extract a measured post-reference waveform suffix.

    The detector appends complete PCM16 512-sample windows through the exact
    ending window. A prefix can include a negation or target. Never treat
    this cropped fragment as an admitted full utterance or as authorization.
    No recognition or admission path calls this helper.
    """
    diagnostic = acoustic.reference_diagnostics
    if (acoustic.rejection or acoustic.origin != "gate" or not acoustic.gate_confirmed
            or not diagnostic or not diagnostic["complete"]
            or diagnostic["direct_without_gate_reference_windows"]):
        return None
    n = diagnostic["post_reference_windows"]
    if (not n or diagnostic["caller_after_reference_windows"] < min_caller_windows
            or n * 1024 > len(pcm) or len(pcm) % 2
            or abs(len(pcm) / 32000.0 - acoustic.clip_secs) > .001):
        return None
    # One contiguous suffix, strictly after the last direct OR held reference.
    # The end-aligned mapping is robust to a partial pre-roll window at the front.
    return pcm[-n * 1024:]


@dataclass(frozen=True)
class Reading:
    recognizer: str
    text: str = ""
    confidence: float | None = None
    verdict: str = "read"
    reason: str = ""


@dataclass(frozen=True)
class Hearing:
    accepted: bool
    text: str
    other: str
    confidence: float | None
    confidence_other: float | None
    evidence: dict


def normalized(text):
    # Only punctuation/case are presentation differences. Preserve word
    # boundaries and apostrophes; a similar-looking or longer phrase is not
    # evidence of the same utterance.
    return tuple(re.findall(r"[\w]+(?:'[\w]+)*", text.casefold().replace("’", "'")))


_PRONOUN_CONTRACTIONS = {
    "i'm": ("i", "am"),
    **{f"{p}'re": (p, "are") for p in ("you", "we", "they")},
    **{f"{p}'ve": (p, "have") for p in ("i", "you", "we", "they")},
    **{f"{p}'ll": (p, "will") for p in ("i", "you", "he", "she", "it", "we", "they")},
}
_NEGATIVE_CONTRACTIONS = {
    "can't": ("can", "not"), "cannot": ("can", "not"), "won't": ("will", "not"),
    "shan't": ("shall", "not"),
    **{f"{v}n't": (v, "not") for v in ("is", "are", "was", "were", "do", "does", "did",
                                       "have", "has", "had", "could", "would", "should", "must")},
}
_FILLER = re.compile(r"u+h+|u+m+|erm+")
_REACTION = re.compile(r"u+h+|huh+|hm+|mm+")


def agreement_tokens(text):
    """Compare presentation variants, not paraphrases or missing content words.

    Hesitations within speech, punctuation, and unambiguous contractions can
    differ between recognizers. Keep standalone reactions and ambiguous
    contractions (including 's and 'd); never remove negation or other words.
    """
    tokens = normalized(text.replace("_", " "))
    has_content = any(not _FILLER.fullmatch(word) for word in tokens)
    expanded = []
    for i, word in enumerate(tokens):
        neighbors = tokens[max(0, i - 1):i] + tokens[i + 1:i + 2]
        if has_content and _FILLER.fullmatch(word) and not any(_REACTION.fullmatch(w) for w in neighbors):
            continue
        expanded.extend(_PRONOUN_CONTRACTIONS.get(word, _NEGATIVE_CONTRACTIONS.get(word, (word,))))
    return tuple(expanded)


# Noise read as words (call c18ef02392a3f1958, 2026-12-07): a far-off sound in a quiet room made the two recognisers
# hallucinate short, unrelated phrases ("Thanks." / "East east east east", "Yeah." / "Earting.", "That'll be hit." /
# "You can have a date"). Across 120 two-reading turns in 28 calls, every pair that shared even one word was the caller
# speaking (often misheard: "Has it started?" / "Heather started"); only short pairs sharing nothing were noise, apart
# from the same short answer in other words ("Yeah." / "Yep."), which _SAME_ANSWER keeps.
NOISE_MAX_WORDS = 5
_SAME_ANSWER = {**{w: "yes" for w in ("yeah", "yes", "yep", "yup", "yea", "ya", "sure", "right", "ok", "okay",
                                      "mhm", "mmhmm", "mhmm", "uhhuh")},
                **{w: "no" for w in ("no", "nope", "nah")}}
_STOPWORDS = frozenset({"a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "have", "he", "her",
                        "his", "i", "in", "is", "it", "its", "me", "my", "of", "on", "or", "our", "she", "so", "that",
                        "the", "their", "them", "they", "this", "to", "us", "was", "we", "were", "with", "you", "your"})


def _answer_words(text):
    out = set()
    cleaned = re.sub(r"\b(?:uh\s+huh|mm\s+hmm)\b", lambda m: m.group(0).replace(" ", ""), text.casefold())
    for w in agreement_tokens(cleaned.replace("-", "")):
        out.add(_SAME_ANSWER.get(w, w))
    return out


def _is_looping_hallucination(text):
    toks = agreement_tokens(text)
    return len(toks) >= 4 and len(set(toks)) <= 2


def _phonetically_close(texts):
    """Short misheard words (e.g. 'Claude'/'Cloud', 'Codex'/'Codec', 'Stop'/'Top') share high character similarity."""
    joined = ["".join(agreement_tokens(t)) for t in texts]
    if any(len(j) < 3 for j in joined):
        return False
    return difflib.SequenceMatcher(None, joined[0], joined[1]).ratio() >= 0.65


def unrelated_short_readings(texts, acoustic=None):
    """Two or more readings of a short sound that share no content word (an answer word counts as its meaning):
    the recognisers each made words out of noise.

    Acoustic & phonetic guard:
    - If acoustic telemetry confirms loud, clear close speech (high SNR & high VAD) AND the two readings are
      phonetically close (e.g. proper nouns/jargon like 'Claude'/'Cloud'), do NOT silently drop it as noise.
    - Catch looping hallucinations (e.g. 'east east east east east east') even past NOISE_MAX_WORDS.
    - Require overlap on a content/answer word (two noise phrases sharing only 'the'/'a' remain unrelated)."""
    if len(texts) < 2:
        return False
    lens = [len(agreement_tokens(t)) for t in texts]
    over_len = max(lens) > NOISE_MAX_WORDS
    if over_len and not (any(_is_looping_hallucination(t) for t in texts) and min(lens) <= NOISE_MAX_WORDS):
        return False
    sets = [_answer_words(t) for t in texts]
    if all(x <= {"yes", "no"} for x in sets):
        return False            # ("Yes" / "No" is a real answer heard two ways: the caller is asked again, not ignored)
    if not all(sets):
        return False
    shared = set.intersection(*sets)
    if shared - _STOPWORDS:
        return False
    # If all tokens in both readings were stopwords and they share one, allow normal comparison
    if shared and all(s <= _STOPWORDS for s in sets):
        return False
    # Phonetically close short phrases (e.g. 'Claude'/'Cloud', 'send it'/'spend it', 'Stop'/'Top')
    # are misheard speech, not unrelated distant noise—unless acoustic SNR is explicitly very low.
    low_snr = acoustic is not None and acoustic.snr_db is not None and acoustic.snr_db < 6.0
    if not low_snr and _phonetically_close(texts):
        return False
    return True


def decide(acoustic: AcousticEvidence, readings: tuple[Reading, ...] = (), *, caller_floor_secs: float = 0.45) -> Hearing:
    """The only boundary admitting caller text, independent of endpoint and duration.

    `caller_floor_secs` is the conversation's own yield threshold (j_core.YIELD_SECS):
    the caller evidence that is enough to stop my voice is the evidence that the caller spoke.
    """
    over = acoustic.over_my_voice(caller_floor_secs)
    evidence = {"acoustic": asdict(acoustic), "recognizers": [asdict(r) for r in readings]}

    def uncertain(reason, clarify=False):
        return Hearing(False, "", "", None, None, {
            **evidence, "reason": reason, "clarify": clarify,
        })

    if acoustic.rejection:
        return uncertain(acoustic.rejection)

    words = [r for r in readings if normalized(r.text)]
    if not words:
        return uncertain("no recognizer produced words for confirmed sound", clarify=True)
    lexical_status = "single_witness"
    lexical_uncertain = False
    if len(words) > 1:
        keys = {agreement_tokens(r.text) for r in words}
        if len(keys) == 1:
            lexical_status = "presentation_equivalent"
        elif len({"".join(key) for key in keys}) == 1:
            # Same ordered characters corroborate speech even with playback
            # present, but word boundaries can change meaning (nowhere/now
            # here). Retain both readings, and mark the wording as uncertain.
            # Never collapse the split/join into a single verified phrase.
            lexical_status = "word_boundary_alternative"
            lexical_uncertain = True
        elif unrelated_short_readings([r.text for r in words], acoustic):
            # Not the caller's words, and not worth a "didn't catch that": noise the recognisers made words of.
            return uncertain("short readings share no word: noise read as words", clarify=False)
        elif over:
            return uncertain("independent readings disagree during overlapping playback", clarify=True)
        elif any(r.verdict not in ("nothing", "unsure", "error", "short_candidate") for r in words):
            # Once clean caller sound has been established, competing text
            # readings are information for the conversation, not a reason to
            # pretend the caller never spoke. Neither alternative is consent.
            lexical_status = "different_readings"
            lexical_uncertain = True
        else:
            return uncertain("no recognizer verified the wording", clarify=True)
    elif over:
        # The gate itself can be mistaken about a real room echo (the pinned
        # long false reading even caused a cut in J). Require a second
        # independent reading whenever our reference overlapped the candidate.
        # This is an evidence requirement, not a duration or a word filter.
        return uncertain("overlapping playback has only one textual witness", clarify=True)
    elif words[0].verdict in ("nothing", "unsure", "error", "short_candidate"):
        return uncertain("the sole recognizer could not verify its reading", clarify=True)

    primary = next((r for r in words if r.verdict not in ("nothing", "unsure", "error", "short_candidate")), words[0])
    other = next((r for r in words if r is not primary), None)
    reason = "caller sound verified; wording has alternatives" if lexical_uncertain else "caller sound verified"
    return Hearing(True, primary.text, other.text if other and lexical_uncertain else "", primary.confidence,
                   other.confidence if other else None, {**evidence, "reason": reason, "clarify": False,
                                                        "lexical_status": lexical_status,
                                                        "lexical_uncertain": lexical_uncertain})
