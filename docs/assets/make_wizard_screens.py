"""Draw the `voice-line setup` screens in the README (docs/assets/setup-*.svg) from a real run of the wizard.

The wizard runs on a stand-in machine (made-up host, addresses and versions; nothing installed, started or downloaded)
in a throwaway home, and the answers are typed by this script, so the screens show exactly what the wizard prints and
nothing of the machine that drew them. Needs rich (pip install rich).

    python docs/assets/make_wizard_screens.py
"""
from __future__ import annotations

import os
import pathlib
import re
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from rich.console import Console  # noqa: E402
from rich.terminal_theme import MONOKAI  # noqa: E402
from rich.text import Text  # noqa: E402

from voice_line import wizard  # noqa: E402

HOST = "studio.tail1234.ts.net"
KEY = "k3y-shown-here-is-made-up"


class StandIn:
    """What the wizard asks of the machine, answered with made-up values; every command it would run is only noted."""

    def __init__(self, home):
        self.home = pathlib.Path(home)
        self.platform = "darwin"
        self.installed = {"claude": "2.1.337", "codex": "0.98.0"}

    def which(self, name):
        return f"/usr/local/bin/{name}" if name in self.installed else None

    def version(self, cli):
        return self.installed.get(cli)

    def run(self, argv, timeout=60, shell=False, input=None):
        return 0, "signed in"

    def live_sessions(self):
        return set()

    def ram_bytes(self):
        return 16 * 1024 ** 3

    def lan_ip(self):
        return "192.168.1.20"

    def tailscale_name(self):
        return HOST

    def http_ok(self, url, timeout=3.0):
        return True

    def service_state(self):
        return None

    def play(self, path):
        return True


# Typed answers: a name for the name question and Enter (the default) everywhere else; every question that would change
# the machine defaults to no, so nothing is installed, started or downloaded.
NAME = "Sam"


def run(home):
    """One whole run of the wizard on the stand-in machine; its transcript, as the terminal shows it."""
    lines = []

    def out(*parts):
        lines.append(" ".join(str(p) for p in parts))

    asked = []

    def inp(prompt):
        asked.append(prompt)
        if len(asked) > 200:
            raise RuntimeError(f"the wizard keeps asking: {prompt!r}")
        typed = NAME if not asked[:-1] and "name" in prompt.lower() else ""
        lines.append(prompt + typed)
        return typed

    answers = wizard.Answers(interactive=True, inp=inp, out=out)
    conf = home / ".config" / "voice-line"
    w = wizard.Wizard(conf / "voice-line.toml", answers, machine=StandIn(home), out=out,
                      fetch=lambda *a, **k: 0, self_test=lambda *a, **k: (True, ["sent: confirmed", "steered: confirmed"]),
                      service_folder=conf / "launchd")
    w.run(None)
    text = "\n".join(lines).replace(str(home), "~")
    return re.sub(r"k=[\w-]{20,}", f"k={KEY}", text)


def split(text):
    """The transcript in three screens: up to the models, how a phone reaches the line, and the rest."""
    a, b = text.index("\n== reach"), text.index("\n== sounds")
    return text[:a], text[a + 1:b], text[b + 1:]


def draw(name, title, text, first):
    console = Console(record=True, width=100, file=open(os.devnull, "w"), force_terminal=True, color_system="truecolor")
    console.print(Text.from_ansi(("$ voice-line setup\n" if first else "...\n") + text.rstrip()))
    (HERE / name).write_text(console.export_svg(title=title, theme=MONOKAI))
    print("wrote", HERE / name)


def main():
    with tempfile.TemporaryDirectory() as d:
        os.environ["HOME"] = d              # (the wizard writes the page key and service files under the home)
        start, reach, finish = split(run(pathlib.Path(d)))
    draw("setup-start.svg", "voice-line setup: your name, the CLIs, the talker, the models", start, True)
    draw("setup-reach.svg", "voice-line setup: reaching the line from a phone", reach, False)
    draw("setup-finish.svg", "voice-line setup: sounds, the service, the self-test", finish, False)


if __name__ == "__main__":
    main()
