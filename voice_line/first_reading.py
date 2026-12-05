"""Answering from the first recogniser alone, MEASURED beside the current way, never switched on.

The current way: both recognisers read his turn (in parallel) and the hearing boundary (hearing.decide) judges the two
readings together before my answer starts. The way measured: the answer starts from the reading that finished FIRST on
that turn, judged alone by the same boundary. On the same turn, from the same two readings and their own finishing times:

  saved_s   seconds the answer would have started sooner (the second reading's finish minus the first's)
  changed   the words I acted on would have differed: a different admission (one admits, the other does not), or
            different words (hearing.agreement_tokens, the boundary's own comparison, so punctuation, case and fillers
            are not a change); changed_beyond_spelling: the same, with a digit and its word (5, five) and ok/okay taken as
            one spelling

(detail, to report) "first" is the reading that finished first on that turn, whichever recogniser it was; both recognisers
ran at once, as they do on the line, so a reading alone could have been a little faster still (no contention).
"""
from __future__ import annotations

from . import hearing as K

_NUM = dict(zip("0 1 2 3 4 5 6 7 8 9 10 11 12".split(), "zero one two three four five six seven eight nine ten eleven twelve".split()))


def _spelled(text):
    """The boundary's tokens with a digit and its word, and ok/okay, taken as one spelling (the measure's second count)."""
    return tuple("okay" if t == "ok" else _NUM.get(t, t) for t in K.agreement_tokens(text))


def shadow(acoustic, readings, done_s, caller_floor_secs):
    """-> the turn's measurement (a dict). readings and done_s in the same order; an errored reading never finishes first."""
    if not readings:
        return None
    order = sorted(range(len(readings)), key=lambda i: (readings[i].verdict == "error", done_s[i]))
    first = order[0]
    both = K.decide(acoustic, tuple(readings), caller_floor_secs=caller_floor_secs)
    alone = K.decide(acoustic, (readings[first],), caller_floor_secs=caller_floor_secs)
    now = both.text if both.accepted else ""
    solo = alone.text if alone.accepted else ""
    changed = both.accepted != alone.accepted or (both.accepted and K.agreement_tokens(now) != K.agreement_tokens(solo))
    respelled_only = changed and both.accepted == alone.accepted and _spelled(now) == _spelled(solo)
    return {"first": readings[first].recognizer, "first_s": round(done_s[first], 3), "both_s": round(max(done_s), 3),
            "saved_s": round(max(done_s) - done_s[first], 3), "accepted_now": both.accepted, "accepted_alone": alone.accepted,
            "changed": bool(changed), "changed_beyond_spelling": bool(changed and not respelled_only), "over_my_voice": acoustic.over_my_voice(caller_floor_secs),
            "per_recogniser_s": {r.recognizer: round(t, 3) for r, t in zip(readings, done_s)},
            "words_now": now, "words_alone": solo}


def public(m):
    """The measurement without his words (what the line's log keeps)."""
    return {k: v for k, v in (m or {}).items() if not k.startswith("words_")}


def summary(ms):
    """Many turns -> the numbers to report."""
    ms = [m for m in ms if m]
    if not ms:
        return {"turns": 0}
    saved = sorted(m["saved_s"] for m in ms)
    firsts = {}
    for m in ms:
        firsts[m["first"]] = firsts.get(m["first"], 0) + 1
    return {"turns": len(ms), "saved_s_mean": round(sum(saved) / len(saved), 3), "saved_s_median": saved[len(saved) // 2],
            "saved_s_max": saved[-1], "changed": sum(m["changed"] for m in ms),
            "changed_beyond_spelling": sum(m.get("changed_beyond_spelling", m["changed"]) for m in ms),
            "changed_admission": sum(m["accepted_now"] != m["accepted_alone"] for m in ms), "first_by": firsts}
