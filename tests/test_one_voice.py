"""One voice: the talker never presents the sessions it speaks for as someone else.

The caller hears one voice. Everything the talker reads as its own instructions (the two prompts, and the rules and notes
the line adds to its turns) states that rule, frames the work as the talker's own, and gives no spoken example that names a
session, agent, orchestrator, talker or copy as another party. The only hand-over wording allowed in an example is "sent
to the working session". Sentences that state the prohibition itself ("never …", "no …") may quote the forbidden phrases.
"""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import line as L  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402

PROMPTS = ROOT / "voice_line" / "prompts"
PARTY = re.compile(r"\b(sessions?|agents?|orchestrators?|talkers?|copy|copies)\b", re.I)
ALLOWED = ("sent to the working session",)
# framing outside quotes: a session/agent as the one who says, recommends, thinks or asks; asking it on the caller's behalf
FRAMING = re.compile(r"\b(the|a|this|that|one|my) (session|agent|orchestrator)\b[^.;:()]{0,40}?\b(says|said|recommends|"
                     r"suggests|thinks|wants|asks (him|her|them|the caller))\b|\bask(ing)? the (session|agent)\b|"
                     r"\bit recommends\b", re.I)
QUOTE = re.compile(r"\"([^\"\n]+)\"|“([^”\n]+)”")


def texts():
    out = {p.name: p.read_text() for p in sorted(PROMPTS.glob("*.md"))}
    for name in ("TURN_RULE", "UPDATE_HEAD", "UPDATE_RULE", "PICKUP"):
        out[f"orchestra.talker.{name}"] = getattr(T, name)
    for name in ("PHONE_RULE", "UPDATE_HEAD", "UPDATE_RULE", "PICKUP_RULE"):
        out[f"line.{name}"] = getattr(L, name)
    return out


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\"(`-])|\n\s*[-#]", text) if s.strip()]


def prohibition(sentence):
    return bool(re.search(r"\bnever\b|\bno \"|\bnot\b.*\bas someone else\b", sentence, re.I))


class One_voice(unittest.TestCase):
    def test_each_prompt_states_the_one_voice_rule(self):
        self.assertRegex((PROMPTS / "orchestra.md").read_text(), r"(?i)## One voice\n\nTo the caller there is only me")
        self.assertIn("I never name another party", (PROMPTS / "phone.md").read_text())
        self.assertIn("I speak as one voice", T.TURN_RULE)
        self.assertIn("never name another party", L.PHONE_RULE)

    def test_no_spoken_example_names_another_party(self):
        for name, text in texts().items():
            for s in sentences(text):
                if prohibition(s):
                    continue
                for m in QUOTE.finditer(s):
                    q = m.group(1) or m.group(2)
                    if any(a in q.lower() for a in ALLOWED):
                        continue
                    self.assertIsNone(PARTY.search(q), f"{name}: the example «{q}» names another party")

    def test_no_third_person_framing_of_the_work(self):
        for name, text in texts().items():
            for s in sentences(text):
                if prohibition(s):
                    continue
                bare = QUOTE.sub("", s)
                m = FRAMING.search(bare)
                self.assertIsNone(m, f"{name}: «{m and m.group(0)}» frames the work as someone else's")

    def test_the_framing_check_catches_the_old_wording(self):
        for old in ("I say only what the caller would want: the answer to something the caller asked a session, or a "
                    "session finished, failed, stopped, or asks the caller something.",
                    "Tell the caller what the session recommends.", "I'll ask the session."):
            self.assertTrue(FRAMING.search(old), old)


if __name__ == "__main__":
    unittest.main()
