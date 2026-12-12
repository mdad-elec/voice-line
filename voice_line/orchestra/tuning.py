"""[limits] (and the orchestra's sizes) applied to the modules that use them, once at the line's start: no size or time
the talker's tools work with is fixed in the code. Each module keeps its default as a module constant (what the tests and
tools see without a configuration); apply() replaces them with the configured values."""
from __future__ import annotations


def apply(cfg):
    """Set the configured limits on the modules -> {name: value} as set (for the log)."""
    from . import digest as DG
    from . import freshness as F
    from . import index as ix
    from . import orchestrator as O
    from . import search as SR
    from . import stores as S
    from . import transcript as X
    lim = cfg.limits
    read_max = lim.read_max_chars if lim.read_max_chars > 0 else 10 ** 9
    tail = int(lim.search_tail_mb * (1 << 20)) if lim.search_tail_mb > 0 else 10 ** 12
    per = lim.search_per_session if lim.search_per_session > 0 else 10 ** 6
    sets = [(S, "TEXT_CUT", lim.text_cut), (DG, "READ_MAX_CHARS", read_max), (O, "ACTIVE_TURNS", lim.read_turns_active),
            (DG, "ACTIVE_S", lim.active_s), (DG, "STALL_S", lim.stall_s), (X, "RUNNING_FRESH_S", lim.stall_s),
            (DG, "PER_SESSION", lim.digest_lines), (ix, "READ_LIMIT", lim.index_read_limit), (SR, "READ_TAIL", tail),
            (SR, "EXCERPT", lim.search_excerpt), (SR, "PER_SESSION", per), (SR, "MAX_HITS", lim.search_max),
            (SR, "SINCE", lim.search_since), (F, "PER_SESSION", lim.freshness_per_session),
            (O, "DESK_WAIT_S", cfg.orchestra.window_wait_s), (DG, "RESULT_CUT", lim.result_cut),
            (DG, "TURN_CUT", lim.turn_cut)]
    out = {}
    for mod, name, value in sets:
        setattr(mod, name, value)
        out[f"{mod.__name__.rsplit('.', 1)[-1]}.{name}"] = value
    from . import cards
    cards.ITEMS = lim.card_items
    return out
