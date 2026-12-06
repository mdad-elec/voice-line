"""The packaged sound sets (docs/sounds.md): for each set, the packaged sound (voice_line/sounds/<name>.ogg, `builtin:<name>`
in settings) of every state the line has a sound for. `sounds.set` picks one; a state's own setting still overrides it.
tools/sounds/make_state_sounds.py makes every file named here.

States: hearing, tool, tool_end, thinking (and thinking_1, thinking_2: the long-think steps) are the working sounds; sent,
finished, needs_you, held and error are the event sounds (a message went into a session; a session finished its turn; a
message is waiting for you to act; a session holds a message for approval; something failed)."""
from __future__ import annotations

WORKING = ("hearing", "tool", "tool_end", "thinking", "thinking_1", "thinking_2")
EVENTS = ("sent", "finished", "needs_you", "held", "error")
STATES = WORKING + EVENTS
DEFAULT = "retro"

SETS = {
    # the first six are the line's original defaults (unchanged names, so builtin:tool-blip and the rest still work)
    "retro": {"hearing": "hearing-tick", "tool": "tool-blip", "tool_end": "tool-end-chirp", "thinking": "thinking-boop",
              "thinking_1": "thinking-bubble", "thinking_2": "thinking-arpeggio", "sent": "sent-blip",
              "finished": "finished-fanfare", "needs_you": "needs-you-call", "held": "held-hum", "error": "error-drop"},
    "minimal": {s: "minimal-" + s.replace("_", "-") for s in STATES},
    "warm": {s: "warm-" + s.replace("_", "-") for s in STATES},
}
ABOUT = {
    "retro": "8-bit: rounded triangle, square and pulse waves on a pentatonic scale (the original defaults)",
    "minimal": "pure sine tones, short and quiet: the least there is to hear",
    "warm": "soft mallet tones (a sine with a quickly fading upper partial), lower and rounder",
}


def name(set_name, state):
    """-> the packaged sound of `state` in `set_name`. KeyError on an unknown set or state."""
    return SETS[set_name][state]


def every():
    """-> every packaged sound name, each once."""
    return sorted({n for s in SETS.values() for n in s.values()})
