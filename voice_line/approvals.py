"""Approvals answered on a call: the caller says yes to something that waits on them on their platform, and the line answers it.

A platform that keeps approvals (DSS is the first) lists what waits on a person and takes their answer on one route. The line
is one more client of the caller there, holding the caller's OWN bearer (their own device sign-in, read from a file or a command
they name in [approvals]); it never holds anyone else's. Nothing here is a path of its own on the platform: the routes are the
ones any client of the caller uses.

    GET  /api/me/waiting                    what waits on the caller now (its `decisions`)
    GET  /api/decisions/:id                 one of them: its `read_back` (the whole call, in the platform's own words) and version
    POST /api/voice/calls                   {thread, through: "line", line}: the call is recorded as the caller's, on their thread
    POST /api/voice/calls/:id/close         the call ended
    POST /api/decisions/:id/answer          {word: "yes", expected_version, asked_via: {channel: "voice", call, session_id,
                                             read_back, words}}

The rules (the platform's design, slice 16b, L1-L6; each held by a test in tests/test_approvals.py):

- the talker only NAMES a waiting item ([approve: <id>], never spoken); the read-back the caller hears is the platform's own text,
  spoken by the line verbatim (`question`), never the model's;
- the answer is armed only once the read-back played to its end; a cut, a call end or any words of the caller's disarm it;
- only the caller's next utterance whose voice began after the read-back ended answers it, as heard (never typed, never a reading
  the two ears disagreed on, never a continuation of earlier words), and only a plain yes (`plain_yes`, the platform's closed set;
  the platform judges again);
- whatever the platform answers is told to the talker as a call note; the caller's words always reach the talker too;
- the bearer goes only to the platform's origin and never into a log, a call record or a note.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request

LINE_NAME = "voice-line"
QUESTION = "So: {read_back}. Shall I go ahead?"
TAG = re.compile(r"^\s*approve\s*:\s*([0-9a-fA-F-]{8,64})\s*$")
# The platform's closed set of plain yeses (DSS `decision_answers::words_refusal`): with nothing else said. Mirrored so the line
# sends nothing that cannot count; the platform is the judge.
PLAIN_YES = frozenset({
    "yes", "yes please", "yes go ahead", "yes do it", "yes approve", "yes approved", "yes i approve", "yes confirm", "approve",
    "approved", "i approve", "go ahead", "do it", "confirm", "confirmed", "yes confirmed",
})
AS_HEARD = re.compile(r"^\[voice line · as heard · \d\d:\d\d:\d\dZ\]$")
RULE = ("(approvals: things waiting on the caller's answer on their platform are listed to me as «[waiting <id>] <what>». When "
        "the caller tells me to approve one, I write [approve: <id>] in my reply and say nothing of what it is myself: the line "
        "reads it back in the platform's own words and takes the caller's answer. I never say it is approved until a call note "
        "tells me what the platform recorded. A no, a change or a question is answered on the card at the computer.)")


def plain_yes(words):
    """The words are one of the closed set of plain yeses and nothing else (case and punctuation aside)."""
    plain = "".join(c if c.isalnum() or c.isspace() else " " for c in (words or "")).lower()
    return " ".join(plain.split()) in PLAIN_YES


def question(read_back):
    return QUESTION.format(read_back=read_back)


class PlatformError(Exception):
    """A request the platform refused or did not answer: its status (0 when it did not answer) and its own words."""

    def __init__(self, status, said):
        super().__init__(f"{status}: {said}" if status else said)
        self.status, self.said = status, said


class Platform:
    """The caller's platform, reached with the caller's own bearer. `token` is a callable that returns it (read at each request,
    so a renewed sign-in is used at once); it is sent in the Authorization header to `url`'s origin only and kept nowhere."""

    def __init__(self, url, token, opener=None, timeout=8.0):
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout
        self.opener = opener or urllib.request.urlopen

    def _call(self, method, path, body=None):
        bearer = (self.token() or "").strip()
        if not bearer:
            raise PlatformError(0, "no sign-in: the line holds no bearer of yours for the platform")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json",
                                              **({"Content-Type": "application/json"} if data is not None else {})})
        try:
            with self.opener(req, timeout=self.timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as x:
            try:
                said = json.loads(x.read() or b"{}")
            except ValueError:
                said = {}
            return x.code, said if isinstance(said, dict) else {}
        except (urllib.error.URLError, OSError, ValueError) as x:
            raise PlatformError(0, f"the platform did not answer ({type(x).__name__})") from None

    def _ok(self, method, path, body=None):
        status, said = self._call(method, path, body)
        if status != 200:
            raise PlatformError(status, str(said.get("error") or "refused"))
        return said

    def waiting(self):
        return [d for d in self._ok("GET", "/api/me/waiting").get("decisions") or [] if d.get("decision")]

    def decision(self, decision):
        return self._ok("GET", f"/api/decisions/{decision}")

    def start_call(self, thread):
        return self._ok("POST", "/api/voice/calls", {"thread": thread, "through": "line", "line": LINE_NAME})["call_id"]

    def close_call(self, call):
        self._ok("POST", f"/api/voice/calls/{call}/close", {})

    def answer(self, decision, version, call, thread, read_back, words):
        return self._call("POST", f"/api/decisions/{decision}/answer", {
            "word": "yes", "expected_version": version,
            "asked_via": {"channel": "voice", "call": call, "session_id": thread, "read_back": read_back, "words": words}})


def told(status, said):
    """What the platform's answer to a spoken yes means, as a call note for the talker (never a value it did not send)."""
    if status == 200 and said.get("already"):
        return f"(call note: the platform says it was already answered: {said.get('said') or 'nothing more to do'}.)"
    if status == 200:
        word = said.get("status") or "recorded"
        count = said.get("count") or (said.get("decision") or {}).get("count")
        return f"(call note: the platform recorded the caller's spoken yes: {word}" + (f", {count}" if count else "") + ".)"
    if status == 409:
        return ("(call note: it changed since I read it back, so nothing was approved; if the caller still wants it, I read it "
                "back again.)")
    return f"(call note: the platform did not take the caller's yes, so nothing was approved: {said.get('error') or status}.)"


class Approvals:
    """The line's side of approvals on a call. Every method runs on the line's thread except the watch, which only puts lines into
    `on_update` (a thread-safe hand-over the line already has)."""

    def __init__(self, platform, thread, log=None, clock=time.time, poll_s=30.0):
        self.platform, self.thread, self.log, self.clock, self.poll_s = platform, thread, log or (lambda *a: None), clock, poll_s
        self.call = None                # the platform's call id for the call now on, once recorded
        self.call_why = ""              # why the call could not be recorded (said in the note when a yes is refused)
        self.pending = None             # {decision, version, read_back, spoken, ref}: read back, not yet heard whole
        self.armed = None               # the same, once heard whole: {"at": when it ended, "fresh": the caller's voice since}
        self.seq = 0
        self.seen = set()
        self._stop = None

    # ----- the call
    def call_started(self, on_update=None):
        """Record the call as the caller's on their thread; list what waits; watch for more while the call is on."""
        self.pending = self.armed = None
        try:
            self.call, self.call_why = self.platform.start_call(self.thread), ""
        except PlatformError as x:
            self.call, self.call_why = None, x.said
            self.log(f"approvals: the call is not recorded on the platform ({x.status})")
        items = self._waiting()
        if on_update is not None and self.poll_s > 0:
            self._stop = threading.Event()
            threading.Thread(target=self._watch, args=(on_update, self._stop), daemon=True).start()
        return self.note(items)

    def call_ended(self):
        self.pending = self.armed = None
        if self._stop is not None:
            self._stop.set()
            self._stop = None
        call, self.call = self.call, None
        if call:
            try:
                self.platform.close_call(call)
            except PlatformError as x:
                self.log(f"approvals: the call's end was not recorded ({x.status}); it lapses on the platform")

    def _waiting(self):
        try:
            items = self.platform.waiting()
        except PlatformError as x:
            self.log(f"approvals: what waits could not be read ({x.status})")
            return []
        self.seen |= {d["decision"] for d in items}
        return items

    def note(self, items):
        lines = [f"[waiting {d['decision']}] {d.get('summary') or d.get('kind') or 'an approval'}" for d in items]
        return "\n".join([RULE] + (["(waiting on the caller now:)"] + lines if lines else ["(nothing waits on the caller now.)"]))

    def _watch(self, on_update, stop):
        while not stop.wait(self.poll_s):
            try:
                items = self.platform.waiting()
            except PlatformError:
                continue
            for d in items:
                if d["decision"] not in self.seen:
                    self.seen.add(d["decision"])
                    on_update(f"newly waiting on the caller: [waiting {d['decision']}] {d.get('summary') or 'an approval'}")

    # ----- the read-back
    def read_back(self, tag):
        """The talker named an item ([approve: <id>]): -> ("say", text, ref) to speak verbatim, or ("note", text) to tell it why
        not. Read from the platform now: the read-back and the version it was read from."""
        m = TAG.match(tag or "")
        if not m:
            return ("note", "(call note: [approve: …] names one waiting item by its id; nothing was read back.)")
        decision = m.group(1)
        self.pending = self.armed = None
        if self.call is None:
            return ("note", "(call note: this call is not recorded on the platform, so a spoken yes cannot count "
                            f"({self.call_why or 'no call'}); the caller approves it on the card.)")
        try:
            d = self.platform.decision(decision)
        except PlatformError as x:
            return ("note", f"(call note: I could not read that item on the platform ({x.said}); nothing was read back.)")
        rb, version = d.get("read_back"), d.get("version")
        if d.get("status") != "awaiting_approval" or not isinstance(version, int):
            return ("note", f"(call note: that item is not waiting any more (it is {d.get('status') or 'unknown'}); nothing was read back.)")
        if not rb:
            return ("note", "(call note: the platform gives no read-back for that item, so it is answered on the card.)")
        self.seq += 1
        ref = f"a{self.seq}"
        self.pending = {"decision": decision, "version": version, "read_back": rb, "spoken": question(rb), "ref": ref}
        return ("say", self.pending["spoken"], ref)

    def played(self, ref, at):
        """My read-back `ref` played to its end at `at`: the caller's next words may answer it."""
        if self.pending is not None and self.pending["ref"] == ref:
            self.armed, self.pending = {**self.pending, "at": at, "fresh": False}, None

    def not_heard(self, ref=None, text=None):
        """My read-back was cut or never said: nothing is armed."""
        p = self.pending
        if p is not None and (ref == p["ref"] or (text is not None and text == p["spoken"])):
            self.pending = None

    def voice_on(self, at):
        if self.armed is not None and at >= self.armed["at"]:
            self.armed["fresh"] = True

    def heard(self, text, words):
        """The caller's words as the line passes them to the talker (`text`: the post with its label; `words`: the plain words).
        -> a call note for the talker when they answered (or failed to answer) a read-back, else None. Always disarms."""
        a, self.armed = self.armed, None     # (a read-back not yet played stays: words before it never answer it)
        if a is None:
            return None
        head = (text or "").split("\n", 1)[0].strip()
        if not AS_HEARD.match(head) or "(second reading: " in (text or "") or not a["fresh"]:
            return ("(call note: those words were not heard cleanly as an answer to my read-back, so nothing was approved; if "
                    "the caller wants it, I read it back again.)")
        if not plain_yes(words):
            return "(call note: what the caller said after my read-back was not a plain yes, so nothing was approved.)"
        if self.call is None:
            return "(call note: the call is not recorded on the platform, so nothing was approved; the caller approves it on the card.)"
        try:
            status, said = self.platform.answer(a["decision"], a["version"], self.call, self.thread, a["spoken"], words)
        except PlatformError as x:
            return f"(call note: the platform did not answer, so nothing was approved ({x.said}).)"
        self.log(f"approvals: answered {a['decision'][:8]} ({status})")
        return told(status, said)


def from_settings(section, log=None):
    """[approvals] -> Approvals, or None when it is off (no url, no thread, or no way to read the caller's bearer)."""
    from . import config
    if not (section.url.strip() and section.thread.strip() and (section.token_file or section.token_command.strip())):
        return None

    held = {"at": -1e9, "value": ""}

    def token():                    # (read again every few minutes, so a renewed sign-in is used; a command is not run per request)
        if time.monotonic() - held["at"] > 300:
            held["value"], held["at"] = config.secret(section.token_file, section.token_command), time.monotonic()
        return held["value"]
    return Approvals(Platform(section.url.strip(), token), section.thread.strip(), log=log, poll_s=section.poll_s)
