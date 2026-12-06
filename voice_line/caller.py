"""The caller's name (line.caller_name): how the talker addresses the person on the call. It lives in the user's own
configuration only (`voice-line setup` asks for it). Empty, the prompts say "the caller", as they always have.

    with_name(prompt_text, name) -> the prompt with one opening paragraph naming the caller (unchanged when no name)"""
from __future__ import annotations

import re

MAX = 60                    # a name longer than this is cut: it is a name, not instructions


def clean(name):
    """One line of plain text: whitespace collapsed, control characters and markup characters dropped, at most MAX."""
    s = re.sub(r"[\x00-\x1f\x7f`<>{}\[\]*_#|\\]", " ", str(name or ""))
    return " ".join(s.split())[:MAX].strip()


def note(name):
    n = clean(name)
    if not n:
        return ""
    return (f"The caller is {n}. I address them as {n}, by name where a person on the phone would. Wherever these "
            f"instructions say \"the caller\", that is {n}.")


def with_name(text, name):
    n = note(name)
    return f"{n}\n\n{text}" if n else text
