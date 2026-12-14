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
            f"instructions say \"the caller\", that is {n}. Use {n} ONLY when speaking aloud on the call — never "
            f"write {n}, third person, or a \"From {n}\" / \"(voice)\" prefix in messages sent to coding sessions "
            f"(send_message, start_session, fork_session, answer_prompt); write those strictly in first person "
            f"(\"I\", \"me\", \"my\") as if they typed the message directly.")


def with_name(text, name):
    n = note(name)
    return f"{n}\n\n{text}" if n else text
