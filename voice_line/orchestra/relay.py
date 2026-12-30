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


# Emergency stops / explicit negations at the start of a message must NEVER be blocked by the critical-action gate.
_EMERGENCY_STOP_LEAD = re.compile(
    r"^\s*(?:stop|halt|abort|cancel|hold\s+(?:on|everything|off)|do\s+not|don['’]t|dont)\b",
    re.I,
)
_PRECEDING_NEG_OR_META = re.compile(
    r"\b(?:do\s+not|don['’]t|dont|never|stop|halt|hold|cancel|abort|avoid|prevent|without|not\s+to|refuse\s+to|"
    r"no\s+longer|block|forbid|skip|whether|if\s+any|did\s+it|already|was\s+sent|were\s+sent|check\s+if|"
    r"verify\s+if|test\s+for|tests?\s+for|requirement|rule|gate|before|after|like|about|bug|why\s+did|"
    r"draft|stage|prepare|write\s+a\s+test|fix\s+the)\b",
    re.I,
)

_CRITICAL_RULES: tuple[tuple[str, str, re.Pattern], ...] = (
    (
        "external_send",
        "sending external emails, messages, or submissions",
        re.compile(
            r"\b(?:"
            r"(?:send|dispatch|fire\s+off|shoot|deliver|blast|mail)\s+(?:out\s+)?(?:them\s+|her\s+|him\s+)?"
            r"(?:the\s+|those\s+|these\s+|all\s+|my\s+|our\s+|any\s+|a\s+|an\s+|staged\s+|draft(?:ed)?\s+|"
            r"personalized\s+|referee\s+|outreach\s+|follow[- ]?up\s+|three\s+|\d+\s+)*"
            r"(?:emails?|e-mails?|gmails?|mails?|messages?|dms?|direct\s+messages?|"
            r"linkedin\s+(?:messages?|dms?|invites?|notes?)|whatsapp\s+messages?|telegram\s+messages?|"
            r"slack\s+messages?|sms|texts?|outreach(?:\s+(?:emails?|messages?|notes?|drafts?))?|"
            r"referee\s+requests?|letters?|invitations?|invites?)"
            r"|(?<!\bmy )(?<!\bthe )(?<!\byour )(?<!\bour )(?<!\bhis )(?<!\bher )(?<!\btheir )(?<!\bwork )(?<!\binstitutional )(?<!\ban )(?<!\bthis )(?<!\bthat )"
            r"(?:email|e-mail)\s+(?:both\s+)?(?:(?:dr\.?|mr\.?|ms\.?|mrs\.?|prof\.?)\s+(?-i:[A-Z][a-z]+)|(?-i:[A-Z][a-z]{2,})|[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}|her|him|them)"
            r"|(?:dm|message)\s+(?:her|him|them|(?-i:[A-Z][a-z]+))\s+on\s+(?:linkedin|whatsapp|telegram|slack|x|twitter)"
            r"|reach\s+out\s+to\s+[^\n!?]{2,50}\b(?:by|via|on)\s+(?:email|e-mail|gmail|linkedin|whatsapp|telegram|slack)"
            r"|(?:reply\s+to|forward)\s+(?:the\s+|that\s+|this\s+|his\s+|her\s+|their\s+)?(?:email|e-mail)"
            r"|(?:submit|post|publish)\s+(?:the\s+|my\s+|this\s+|that\s+|those\s+|all\s+|our\s+)?"
            r"(?:[a-z0-9_-]+\s+){0,2}(?:application|applications|form|forms|portal\s+submission|tweet|release|package)"
            r")\b",
            re.I,
        ),
    ),
    (
        "live_money",
        "executing a live financial or trading action",
        re.compile(
            r"\b(?:"
            r"(?:place|submit|execute|send|fire|enter)\s+(?:a\s+|an\s+|the\s+|my\s+)?live\s+(?:order|orders|trade|trades|bet|bets|position|positions)"
            r"|(?:transfer|wire|withdraw)\s+(?:real\s+|live\s+)?(?:money|funds|cash|usdc|usd|btc|eth|\$\d+)"
            r")\b",
            re.I,
        ),
    ),
    (
        "destructive",
        "a destructive delete, database wipe, or git force-push/hard-reset",
        re.compile(
            r"(?:"
            r"\brm\s+-[a-z]*r[a-z]*f\b|\brm\s+-[a-z]*f[a-z]*r\b"
            r"|\bgit\s+push\s+(?:[^\n;&|]*\s)?(?:--force(?:-with-lease)?|-f)\b"
            r"|\bforce[- ]push\b"
            r"|\bgit\s+reset\s+--hard\b"
            r"|\b(?:drop\s+(?:table|database|schema)|truncate\s+table)\b"
            r"|\b(?:permanently\s+)?(?:delete|wipe|purge|destroy)\s+(?:all\s+|the\s+|every\s+|my\s+|our\s+)+"
            r"(?:[a-z0-9_-]+\s+){0,3}(?:files?|folders?|directories|directory|repo|repository|branch|branches|database|db|records?|emails?|messages?|account)\b"
            r")",
            re.I,
        ),
    ),
    (
        "live_deploy",
        "deploying or restarting a live production service",
        re.compile(
            r"\b(?:"
            r"(?:deploy|push|release|roll\s*out)\s+(?:(?:this|that|it|the|our|my)\s+)?(?:[a-z0-9_-]+\s+){0,2}to\s+(?:prod|production|live)"
            r"|(?:deploy|restart|stop|kill)\s+(?:the\s+)?live\s+(?:bot|taker|canary|canaries|trader|server|service|prod|production)"
            r")\b",
            re.I,
        ),
    ),
)


def critical_action(text: str) -> tuple[str, str] | None:
    """Detect imperative critical/irreversible outbound or destructive instructions in outgoing session text.
    Returns `(kind, label)` if a second approval gate is required, else `None`.
    Never flags emergency stops, negated instructions ('do not send'), drafting, or read-only/meta discussion."""
    body = str(text or "").strip()
    if not body or _EMERGENCY_STOP_LEAD.match(body):
        return None
    unquoted = _QUOTED.sub(" ", body)
    for kind, label, pat in _CRITICAL_RULES:
        for m in pat.finditer(unquoted):
            # Inspect the same sentence/clause preceding the match (up to 64 chars back) for negation or meta-talk
            clause_start = max(
                0,
                unquoted.rfind("\n", 0, m.start()) + 1,
                unquoted.rfind(".", 0, m.start()) + 1,
                unquoted.rfind("!", 0, m.start()) + 1,
                unquoted.rfind("?", 0, m.start()) + 1,
                m.start() - 64,
            )
            prefix = unquoted[clause_start:m.start()]
            if _PRECEDING_NEG_OR_META.search(prefix):
                continue
            return kind, label
    return None
