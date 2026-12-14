"""Structural enforcement for text forwarded from a call into a coding session.

Coding sessions must receive the user's request directly in first person ("I want...", "I think...", "Fix..."),
never wrapped in a relay prefix ("From mdad (voice):", "From the caller:", "Correction from mdad:") and never
mentioning the caller's configured name as a third-person speaker.

Prompt instructions alone are soft: models routinely fall back to "From <name> (voice): ... <name> thinks ..."
when the system prompt names the caller. This module enforces the invariant structurally at the orchestrator
send boundary (send_message, start_session, fork_session, answer_prompt) so violating text cannot be sent.
"""
from __future__ import annotations

import re

from .. import caller as _caller

# Leading relay / voice attribution prefixes that are never valid in a direct first-person session prompt.
_PREFIX_PATTERNS = (
    # "From mdad (voice): ...", "From mdad (voice, cleaned): ...", "From Sam (voice). ..."
    re.compile(r"^\s*[\[\(]?\s*from\s+[^:\n]{1,45}\(\s*voice\b[^)\n]*\)\s*[\]\)]?\s*[:.,-]?\s*", re.I),
    # "From mdad on the call: ...", "From mdad on the phone, ..."
    re.compile(r"^\s*[\[\(]?\s*from\s+[^:\n]{1,40}\bon\s+the\s+(?:call|phone)\b[^:\n]{0,30}[:.,-]?\s*", re.I),
    # "From the caller: ...", "From caller (voice): ...", "From the user: ...", "From voice: ...", "From phone: ..."
    re.compile(r"^\s*[\[\(]?\s*from\s+(?:the\s+)?(?:caller|user|voice(?:\s+line)?|phone(?:\s+call)?)\b[^:\n]{0,30}[:.,-]?\s*", re.I),
    # "(voice): ...", "[voice] ...", "Voice: ...", "Voice note: ...", "Voice message: ...", "Voice line: ..."
    re.compile(r"^\s*(?:[\[\(]\s*voice\b[^\]\)\n]*[\]\)]|voice(?:\s+(?:note|message|relay|line|call))?)\s*[:,-]\s*", re.I),
    # "Correction from the caller: ...", "Update from mdad (voice): ...", "Message from ...:"
    re.compile(
        r"^\s*(?:correction|update|message|note|follow[- ]?up|relay|feedback|reply|request|instruction)\s+from\s+"
        r"(?:the\s+)?(?:caller|user|[a-z][a-z0-9_.-]{1,30})(?:\s*\([^)\n]*\)|\s+on\s+[^:\n]{1,40})?\s*[:.,-]\s*",
        re.I,
    ),
)

# Third-person caller narration inside the prompt ("The caller wants...", "The caller thinks...").
_THIRD_PERSON_CALLER = re.compile(
    r"(?:^|[.!?\n]\s*)(?:the\s+(?:caller|user))\s+"
    r"(?:says?|said|wants?|wanted|thinks?|thought|asks?|asked|needs?|needed|would\s+like|is\s+(?:asking|saying|happy|trying)|"
    r"told|mentioned|noticed|prefers?|hopes?)\b",
    re.I,
)


def _name_patterns(caller_name: str) -> list[re.Pattern]:
    """Build standalone-word matchers for the configured caller name (and its first token for `From <first>` prefixes).

    Boundary characters exclude `/`, `-`, `_`, `.`, `@` so repository slugs (`mdad-elec/voice-line`),
    file paths (`/Users/mdad/...`), and email addresses are never mistaken for a mention of the caller.
    """
    clean = _caller.clean(caller_name)
    if not clean:
        return []
    pats = [
        # Standalone caller name (or possessive: mdad's / mdad’s) anywhere in the message
        re.compile(rf"(?<![\w/.\-@]){re.escape(clean)}(?:['’]s)?(?![\w/.\-@])", re.I),
        # Explicit leading "From <caller_name>..." even without "(voice)"
        re.compile(rf"^\s*[\[\(]?\s*from\s+{re.escape(clean)}\b", re.I),
    ]
    first = clean.split()[0]
    if first != clean and len(first) >= 2:
        pats.append(re.compile(rf"^\s*[\[\(]?\s*from\s+{re.escape(first)}\b", re.I))
    return pats


def validate_outgoing(text: str, caller_name: str = "") -> str | None:
    """Return a clear error message if `text` contains a relay/voice prefix, third-person caller narration,
    or the caller's configured name; return None when the message is clean first-person direct input."""
    body = str(text or "")
    if not body.strip():
        return None
    for pat in _PREFIX_PATTERNS:
        if pat.search(body):
            return (
                'Refused to send: do not include any "From ...", "(voice)", or relay prefix. '
                'Write the message directly in first person ("I want...", "I think...", "Please...") '
                'as if the user typed it, with no prefix and no caller name, then send again.'
            )
    if _THIRD_PERSON_CALLER.search(body):
        return (
            'Refused to send: do not write in third person ("the caller wants/thinks..."). '
            'Rewrite directly in first person ("I want...", "I think...") with no prefix or caller name, then send again.'
        )
    for pat in _name_patterns(caller_name):
        if pat.search(body):
            return (
                'Refused to send: do not mention the caller\'s name or write in third person in session messages. '
                'Rewrite strictly in first person ("I", "me", "my") with no "From ..." prefix and no name, then send again.'
            )
    return None


def assert_outgoing(text: str, caller_name: str = "") -> str:
    """Structurally enforce first-person, prefix-free, name-free outgoing messages (raises LookupError on violation)."""
    err = validate_outgoing(text, caller_name)
    if err is not None:
        raise LookupError(err)
    return text


# Leading slash commands that belong to `run_command` (or `set_model`/`set_effort`), never plain `send_message`.
_SLASH_CMD_IN_SEND = re.compile(
    r"^\s*/(goal|compact|compress|plan|review|code-review|security-review|simplify|rename|rewind|clear|context|model|effort|boost|grill-me)\b",
    re.I,
)

# Quoted spans ("...", '...', «...») are ignored when checking for faked goal-loop prose so discussing
# a bug report that quotes "go on a goal loop" is not falsely rejected.
_QUOTED = re.compile(r'"[^"\n]*"|\'[^\'\n]*\'|«[^»\n]*»')

# Unquoted imperative goal-loop faking inside send_message text instead of calling run_command(command="goal").
_FAKED_GOAL_LOOP = re.compile(
    r"\b(?:(?:run|work|go|stay|continue|operate)(?:\s+(?:it|this|that|yourself)){0,2}\s+(?:on|in)\s+(?:a\s+)?goal\s+(?:loop|mode)"
    r"|(?:enter|activate|enable|start)\s+(?:a\s+)?goal\s+(?:loop|mode)"
    r"|put\s+(?:yourself|this\s+session)\s+(?:on|in)\s+(?:a\s+)?goal\s+(?:loop|mode))\b",
    re.I,
)


def validate_send_not_faking_control(text: str) -> str | None:
    """Reject `send_message` text that tries to fake a slash command or goal loop in plain prose instead of
    invoking `run_command` (or `set_model`/`set_effort`/`set_permission`)."""
    body = str(text or "")
    if not body.strip():
        return None
    m = _SLASH_CMD_IN_SEND.match(body)
    if m:
        cmd = m.group(1).lower()
        return (
            f'Refused to send "/{cmd}" via send_message: use run_command(session=..., command="{cmd}", args=...) '
            f"(or set_model/set_effort) so the CLI executes the real control instead of receiving plain text."
        )
    unquoted = _QUOTED.sub(" ", body)
    if _FAKED_GOAL_LOOP.search(unquoted):
        return (
            'Refused to fake a goal loop in plain send_message text: use run_command(session=..., command="goal", '
            'args="<objective>") so the session enters real goal mode (or reports plainly if its CLI does not support it).'
        )
    return None


def assert_send_not_faking_control(text: str) -> str:
    err = validate_send_not_faking_control(text)
    if err is not None:
        raise LookupError(err)
    return text
