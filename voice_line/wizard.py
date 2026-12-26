"""voice-line setup: dynamic, detection-driven setup with interactive arrow-key menus (and scripted --answers / --yes).

    voice-line [--config PATH] setup [--answers FILE] [--yes] [--steps name,clis,...]

Interactive TTY runs detect your environment up front (installed CLIs, talker, RAM, cached speech models, Tailscale/LAN,
keychain) and offer a 1-step Express setup or a streamlined Custom flow using arrow-key selection (↑/↓, Space, Enter),
skipping redundant questions automatically.

Scripted mode (an answers file, or --yes) keeps full deterministic compatibility: unanswered questions take defaults,
and outside-the-config actions (installing CLIs, editing Claude settings, downloading models, `tailscale serve`,
keychain, starting services, self-test) run only on an explicit yes."""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time
import tomllib
from urllib.parse import quote

from . import config
from . import key as keys
from . import qr
from . import service as services
from . import settings_file as F
from .machine import CLIS, LABELS, Machine

STEPS = ("name", "clis", "talker", "models", "reach", "sounds", "service", "selftest")
# The official install command of each CLI, as its own documentation gives it; run only on a yes.
INSTALL = {"claude": "curl -fsSL https://claude.ai/install.sh | bash",
           "codex": "npm install -g @openai/codex",
           "opencode": "curl -fsSL https://opencode.ai/install | bash",
           "agy": None,
           "gemini": "npm install -g @google/gemini-cli"}
INSTALL_DOCS = {"claude": "https://code.claude.com/docs/en/setup", "codex": "https://github.com/openai/codex",
                "opencode": "https://opencode.ai/docs/", "agy": "https://antigravity.google/docs/cli/",
                "gemini": "https://github.com/google-gemini/gemini-cli"}
MODELS = {"claude": "sonnet", "codex": "", "agy": "gemini-4-neon-medium"}
MODEL_CHOICES = {
    "claude": [("sonnet", "Fast & capable (recommended for voice calls)"),
               ("haiku", "Fastest & lowest cost"),
               ("opus", "Deepest reasoning (slower first word)")],
    "codex": [("gpt-6.2-sol", "Fast Codex model"),
              ("gpt-6.3-astra", "Most capable Codex model")],
    "agy": [("gemini-4-neon-medium", "Balanced Gemini Neon (recommended for calls)"),
            ("gemini-4-carbon-medium", "Fast Gemini Carbon"),
            ("gemini-4-hydrogen-medium", "Lightweight & fast Gemini Hydrogen")],
}
SMALL_RAM = 8 * 1024 ** 3          # under this, the line hears with one recogniser (Parakeet, the second, is left out)
SOUND_STATES = {"hearing": ("hearing_sound", "file", "your words have ended and are being read"),
                "tool": ("tool_sound", "file", "a tool call starts"),
                "tool_end": ("tool_sound", "end_file", "long tool calls have all finished"),
                "thinking": ("thinking_sound", "file", "the work goes on with no tool call running"),
                "sent": ("event_sound", "sent", "a message of mine went into a session"),
                "finished": ("event_sound", "finished", "a session finished its turn"),
                "needs_you": ("event_sound", "needs_you", "a message has not gone in and waits for you"),
                "held": ("event_sound", "held", "a session holds a message for approval"),
                "error": ("event_sound", "error", "something did not go through")}
HEALTH_S = 60.0                    # the line loads its models in 7 to 13 s; it is given this long to answer
KEYCHAIN = {"service": "voice-line", "account": "page-key"}


# --------------------------------------------------------------------------------------------- interactive arrow-key TUI
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_CYAN = "\x1b[36m"
_GREEN = "\x1b[32m"
_RESET = "\x1b[0m"


def _read_key(stream=None):
    """Read a single logical keypress from a TTY: 'up'|'down'|'left'|'right'|'enter'|'space'|'esc'|char."""
    stream = stream or sys.stdin
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            return "enter"
        if ch == " ":
            return "space"
        if ch == "\x1b":
            return "esc"
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(code, "")
        return ch
    import termios
    import tty
    fd = stream.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = os.read(fd, 1).decode("utf-8", "replace")
        if ch in ("\r", "\n"):
            return "enter"
        if ch == " ":
            return "space"
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch == "\x1b":
            import select
            if select.select([fd], [], [], 0.04)[0]:
                seq = os.read(fd, 2).decode("utf-8", "replace")
                return {"[A": "up", "[B": "down", "[C": "right", "[D": "left"}.get(seq, "esc")
            return "esc"
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _select_one(question, options, default, *, labels=None, read_key=_read_key, write=None):
    """Interactive arrow-key single selector. Returns chosen value from `options`."""
    write = write or sys.stdout.write
    flush = getattr(sys.stdout, "flush", lambda: None)
    idx = options.index(default) if default in options else 0
    labels = labels or {}
    lines_drawn = 0

    def render():
        nonlocal lines_drawn
        if lines_drawn:
            write(f"\x1b[{lines_drawn}A\x1b[J")
        buf = [f"{_BOLD}? {question}{_RESET} {_DIM}(↑/↓ move · Enter select){_RESET}"]
        for i, opt in enumerate(options):
            text = labels.get(opt, opt or "(none)")
            if i == idx:
                buf.append(f"  {_CYAN}{_BOLD}❯ {text}{_RESET}")
            else:
                buf.append(f"    {text}")
        write("\n".join(buf) + "\n")
        flush()
        lines_drawn = len(buf)

    render()
    while True:
        k = read_key()
        if k in ("up", "k"):
            idx = (idx - 1) % len(options)
            render()
        elif k in ("down", "j"):
            idx = (idx + 1) % len(options)
            render()
        elif k == "enter":
            chosen = options[idx]
            if lines_drawn:
                write(f"\x1b[{lines_drawn}A\x1b[J")
            shown = labels.get(chosen, chosen or "(none)")
            write(f"{_GREEN}✓{_RESET} {question}: {_CYAN}{shown}{_RESET}\n")
            flush()
            return chosen
        elif k == "esc":
            if lines_drawn:
                write(f"\x1b[{lines_drawn}A\x1b[J")
            shown = labels.get(default, default or "(none)")
            write(f"{_GREEN}✓{_RESET} {question}: {_CYAN}{shown}{_RESET}\n")
            flush()
            return default
        elif isinstance(k, str) and k.isdigit() and 1 <= int(k) <= len(options):
            idx = int(k) - 1
            render()


def _select_many(question, options, default, *, labels=None, read_key=_read_key, write=None):
    """Interactive arrow-key multi-selector with Space toggle & 'a' toggle-all."""
    write = write or sys.stdout.write
    flush = getattr(sys.stdout, "flush", lambda: None)
    selected = set(x for x in default if x in options)
    idx = 0
    labels = labels or {}
    lines_drawn = 0

    def render():
        nonlocal lines_drawn
        if lines_drawn:
            write(f"\x1b[{lines_drawn}A\x1b[J")
        buf = [f"{_BOLD}? {question}{_RESET} {_DIM}(↑/↓ move · Space toggle · a all · Enter confirm){_RESET}"]
        for i, opt in enumerate(options):
            mark = f"{_GREEN}●{_RESET}" if opt in selected else f"{_DIM}○{_RESET}"
            text = labels.get(opt, opt)
            pointer = f"{_CYAN}{_BOLD}❯{_RESET}" if i == idx else " "
            buf.append(f"  {pointer} {mark} {text}")
        write("\n".join(buf) + "\n")
        flush()
        lines_drawn = len(buf)

    render()
    while True:
        k = read_key()
        if k in ("up", "k"):
            idx = (idx - 1) % len(options)
            render()
        elif k in ("down", "j"):
            idx = (idx + 1) % len(options)
            render()
        elif k == "space":
            opt = options[idx]
            if opt in selected:
                selected.remove(opt)
            else:
                selected.add(opt)
            render()
        elif k == "a":
            if len(selected) == len(options):
                selected.clear()
            else:
                selected.update(options)
            render()
        elif k == "enter":
            chosen = [o for o in options if o in selected]
            if lines_drawn:
                write(f"\x1b[{lines_drawn}A\x1b[J")
            shown = ", ".join(chosen) if chosen else "none"
            write(f"{_GREEN}✓{_RESET} {question}: {_CYAN}{shown}{_RESET}\n")
            flush()
            return chosen
        elif k == "esc":
            chosen = [o for o in options if o in default]
            if lines_drawn:
                write(f"\x1b[{lines_drawn}A\x1b[J")
            shown = ", ".join(chosen) if chosen else "none"
            write(f"{_GREEN}✓{_RESET} {question}: {_CYAN}{shown}{_RESET}\n")
            flush()
            return chosen


def _confirm_tui(question, default=False, *, read_key=_read_key, write=None):
    """Interactive inline Yes/No toggle with ←/→, y/n, or Enter."""
    val = bool(default)
    write = write or sys.stdout.write
    flush = getattr(sys.stdout, "flush", lambda: None)

    def render(first=False):
        if not first:
            write("\r\x1b[2K")
        yes_s = f"{_CYAN}{_BOLD}[Yes]{_RESET}" if val else f"{_DIM}Yes{_RESET}"
        no_s = f"{_CYAN}{_BOLD}[No]{_RESET}" if not val else f"{_DIM}No{_RESET}"
        write(f"{_BOLD}? {question}{_RESET}  {yes_s} / {no_s}  {_DIM}(←/→ or y/n · Enter){_RESET}")
        flush()

    render(first=True)
    while True:
        k = read_key()
        if k in ("left", "right", "up", "down", "space"):
            val = not val
            render()
        elif isinstance(k, str) and k.lower() == "y":
            val = True
            break
        elif isinstance(k, str) and k.lower() == "n":
            val = False
            break
        elif k == "enter":
            break
        elif k == "esc":
            val = bool(default)
            break
    write(f"\r\x1b[2K{_GREEN}✓{_RESET} {question}: {_CYAN}{'Yes' if val else 'No'}{_RESET}\n")
    flush()
    return val


class Answers:
    """The questions: asked at the terminal (arrow-key TUI on a real TTY, or plain text fallback), or taken from an
    answers mapping (scripted). In scripted mode an unanswered question takes its default, and a yes/no question about
    changing anything outside the configuration is a no."""

    def __init__(self, answers=None, interactive=False, yes=False, inp=input, out=print, use_tui=None,
                 read_key=None, tui_write=None):
        self.answers = dict(answers or {})
        self.interactive, self.yes_all, self.inp, self.out = interactive, yes, inp, out
        self._read_key = read_key or _read_key
        self._tui_write = tui_write
        if use_tui is None:
            self.use_tui = bool(interactive and inp is input and sys.stdin.isatty() and sys.stdout.isatty())
        else:
            self.use_tui = bool(use_tui)

    def _get(self, key, question, default):
        if key in self.answers:
            return self.answers[key]
        if not self.interactive:
            return default
        shown = default if not isinstance(default, list) else ", ".join(default)
        got = self.inp(f"{question}" + (f" [{shown}]" if shown not in ("", None) else "") + ": ").strip()
        return got if got else default

    def text(self, key, question, default=""):
        v = self._get(key, question, default)
        return str(v).strip() if v is not None else ""

    def choose(self, key, question, options, default, hint=None, labels=None):
        """hint: shown in place of the options when they are too many to list in the question."""
        if key in self.answers:
            v = str(self.answers[key]).strip()
            return v if v in options else default
        if not self.interactive:
            return default
        if self.use_tui and options:
            return _select_one(question, list(options), default, labels=labels,
                               read_key=self._read_key, write=self._tui_write)
        while True:
            v = str(self._get(key, f"{question} ({hint or '/'.join(options)})", default)).strip()
            if v in options or not self.interactive:
                return v if v in options else default
            self.out(f"  one of: {', '.join(options)}")

    def many(self, key, question, options, default, labels=None):
        if key in self.answers:
            v = self.answers[key]
            items = v if isinstance(v, list) else [x.strip() for x in str(v).split(",") if x.strip()]
            return [x for x in items if x in options]
        if not self.interactive:
            return [x for x in default if x in options]
        if self.use_tui and options:
            return _select_many(question, list(options), list(default), labels=labels,
                                read_key=self._read_key, write=self._tui_write)
        v = self._get(key, f"{question} ({', '.join(options)}; comma-separated)", list(default))
        items = v if isinstance(v, list) else [x.strip() for x in str(v).split(",") if x.strip()]
        return [x for x in items if x in options]

    def yes(self, key, question, default=False, outside=False):
        """outside: the answer changes something outside the configuration file or runs a program: in scripted mode only
        an explicit yes in the answers does it (--yes never does)."""
        if key in self.answers:
            v = self.answers[key]
            return v if isinstance(v, bool) else str(v).strip().lower() in ("y", "yes", "true", "1")
        if not self.interactive:                    # (--yes and an answers file: the default; never a yes to the outside)
            return False if outside else default
        if self.use_tui:
            return _confirm_tui(question, default=default, read_key=self._read_key, write=self._tui_write)
        got = self.inp(f"{question} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        return default if not got else got in ("y", "yes")


class Wizard:
    def __init__(self, path, answers, machine=None, out=print, fetch=None, self_test=None, service_folder=None,
                 sleep=time.sleep):
        self.path = pathlib.Path(path)
        self.a = answers
        self.m = machine or Machine()
        self.say = out
        self.fetch = fetch
        self.self_test = self_test
        self.service_folder = service_folder
        self.sleep = sleep
        self.file = F.SettingsFile(self.path)
        self._env = None

    # --------------------------------------------------------------------------------------------------- auto-detection
    def detect(self, refresh=False):
        """Probe the machine once and cache detected CLIs, talker, RAM, models, network, and keychain."""
        if self._env is not None and not refresh:
            return self._env
        found = {c: self.m.version(c) for c in CLIS}
        have = [c for c in CLIS if found[c]]
        talkers = [c for c in ("claude", "codex", "agy") if found.get(c)]
        ram = self.m.ram_bytes()
        ram_gb = (ram / 1024 ** 3) if ram else None
        small_ram = ram is not None and ram < SMALL_RAM
        ts = self.m.tailscale_name()
        keychain = "security" if self.m.which("security") else ("secret-tool" if self.m.which("secret-tool") else None)
        models_ready = self._models_cached()
        git_name = ""
        if self.a.use_tui and not self.file.get("line", "caller_name", ""):
            rc, g_out = self.m.run(["git", "config", "--get", "user.name"], timeout=5)
            if rc == 0 and g_out.strip():
                git_name = g_out.strip().split()[0]
        self._env = {
            "found": found,
            "have": have,
            "missing": [c for c in CLIS if not found[c]],
            "talkers": talkers,
            "ram": ram,
            "ram_gb": ram_gb,
            "small_ram": small_ram,
            "tailscale": ts,
            "keychain": keychain,
            "models_ready": models_ready,
            "git_name": git_name,
        }
        return self._env

    def _models_cached(self):
        try:
            from . import fetch_models as M
            cfg = self.cfg()
            hub = pathlib.Path(cfg.models.hf_home).expanduser() / "hub"
            return all((hub / f"models--{repo.replace('/', '--')}").is_dir() for repo, _, _ in (M.MOONSHINE, M.POCKET))
        except Exception:  # noqa: BLE001
            return False

    # -------------------------------------------------------------------------------------------------------- the file
    def cfg(self):
        return config.build(self.file.values(), env={}, source=self.path)

    def set(self, section, key, value):
        if self.file.set(section, key, value):
            self.say(f"  set {section}.{key}")

    def save(self):
        b = self.file.save()
        if b:
            self.say(f"  (your earlier configuration is kept as {b.name})")

    def _print_detected(self, env):
        clis_s = ", ".join(f"{LABELS[c]} {env['found'][c]}" for c in env["have"]) or "none found"
        talker = self.file.get("session", "provider", "") or (env["talkers"][0] if env["talkers"] else "claude")
        model = self.file.get("copy", "model", "") or MODELS.get(talker, "") or "(unset)"
        reach = f"Tailscale ({env['tailscale']})" if env["tailscale"] else "local (this machine)"
        ram_s = f"{env['ram_gb']:.0f} GB ({'1 recogniser' if env['small_ram'] else '2 recognisers'})" if env["ram_gb"] else "unknown"
        models_s = "already cached" if env["models_ready"] else "will need download (~1 GB)"
        self.say("\nDetected on this machine:")
        self.say(f"  CLIs:       {clis_s}")
        self.say(f"  Talker:     {LABELS.get(talker, talker)} · model {model}")
        self.say(f"  Memory:     {ram_s} · speech models: {models_s}")
        self.say(f"  Phone path: {reach}")

    def _run_express(self, env):
        """Fast path: apply all smart detected defaults and ask only the 2–4 questions that genuinely need input."""
        from . import caller
        from . import sound_sets as SS
        default_name = self.file.get("line", "caller_name", "") or env["git_name"]
        name = self.a.text("name", "Your name (how the talker addresses you; Enter for default)", default_name)
        self.set("line", "caller_name", caller.clean(name))

        have = env["have"]
        self.set("orchestra", "on", True)
        if have:
            self.set("orchestra", "clis", have)
            for c in have:
                fn = getattr(self, f"_deliver_{c}", None)
                if fn and c != "claude":
                    fn()
        talker = self.file.get("session", "provider", "") or (env["talkers"][0] if env["talkers"] else "claude")
        model = self.file.get("copy", "model", "") or MODELS.get(talker, "sonnet")
        self.set("session", "provider", talker)
        if model:
            self.set("copy", "model", model)

        if env["small_ram"]:
            self.set("models", "parakeet_dir", "")
        elif self.file.get("models", "parakeet_dir", None) == "":
            self.set("models", "parakeet_dir", config.SECTIONS["models"]["parakeet_dir"].default)

        if not env["models_ready"]:
            if self.a.yes("fetch_models", "Download the local speech models now (~1 GB)?", True, outside=True):
                self.save()
                fetch = self.fetch or (lambda cfg, yes: __import__("voice_line.fetch_models", fromlist=["main"]).main(cfg, yes=yes))
                rc = fetch(self.cfg(), False)
                self.say("  models fetched" if rc == 0 else f"  fetch-models: exit {rc}")

        # Reachability + key + QR
        how = "tailscale" if env["tailscale"] else "local"
        key = self._key()
        cfg = self.cfg()
        rtc = cfg.rtc.path.rstrip("/")
        k = quote(key)
        if how == "tailscale":
            self.set("rtc", "mode", "live")
            cmds = [f"tailscale serve --bg --https=8443 --set-path {rtc} http://127.0.0.1:{cfg.rtc.port}{rtc}",
                    f"tailscale serve --bg --https=8443 --set-path {cfg.line.path.rstrip('/')} "
                    f"http://127.0.0.1:{cfg.line.port}{cfg.line.path.rstrip('/')}"]
            if self.a.yes("tailscale_serve", "Configure Tailscale Serve for phone access now?", True, outside=True):
                for c in cmds:
                    rc, _ = self.m.run(c.split(), timeout=30)
                    self.say(f"  tailscale serve: exit {rc}")
            url = f"https://{env['tailscale']}:8443{rtc}/?k={k}"
        else:
            url = f"http://127.0.0.1:{cfg.line.port}/?k={k}"
        if not self.file.has("sounds", "set"):
            self.set("sounds", "set", SS.DEFAULT)
        self.say(f"\n  open on your phone: {url}\n  (it holds your page key: keep it to yourself)")
        self.say(qr.terminal(url))
        self.save()
        self.step_service()
        if self.m.which("claude"):
            self.step_selftest()

    def run(self, steps=None):
        explicit = steps is not None
        steps = list(steps or STEPS)
        bad = [s for s in steps if s not in STEPS]
        if bad:
            self.say(f"no such step: {', '.join(bad)} (the steps: {', '.join(STEPS)})")
            return 2
        self.say(f"voice-line setup: {self.path}" + ("" if self.file.existed else " (new)"))
        lacking = F.missing(self.file.values()) if self.file.existed else []
        if lacking:
            self.say("  your file lacks: " + ", ".join(f"{s}.{k}" for s, k in lacking) + " (asked below)")

        # Dynamic Express vs Custom path on interactive TTY full setup
        if not explicit and self.a.use_tui:
            env = self.detect()
            self._print_detected(env)
            mode = self.a.choose(
                "setup_mode",
                "How would you like to set up voice-line?",
                ["express", "custom"],
                "express",
                labels={
                    "express": "Express setup (use detected defaults — 2–4 questions)",
                    "custom": "Custom setup (choose CLIs, model, reachability, sounds)",
                },
            )
            if mode == "express":
                self._run_express(env)
                rest = F.missing(self.file.values())
                for s, k in rest:
                    self.set(s, k, config.SECTIONS[s][k].default)
                self.save()
                self.say("\ndone. `voice-line doctor` checks it all again at any time.")
                return 0

        for s in steps:
            self.say(f"\n== {s}")
            getattr(self, f"step_{s}")()
            self.save()
        rest = F.missing(self.file.values())          # (no step asked about these: written with their defaults, so the
        for s, k in rest:                             #  file says how the line works and doctor has nothing to add)
            self.set(s, k, config.SECTIONS[s][k].default)
        self.save()
        self.say("\ndone. `voice-line doctor` checks it all again at any time.")
        return 0

    # ------------------------------------------------------------------------------------------------------------ steps
    def step_name(self):
        default = self.file.get("line", "caller_name", "")
        if not default and self.a.use_tui:
            default = self.detect()["git_name"]
        name = self.a.text("name", "Your name, as the talker should address you (empty: \"the caller\")", default)
        from . import caller
        self.set("line", "caller_name", caller.clean(name))

    def step_clis(self):
        found = {c: self.m.version(c) for c in CLIS}
        for c, v in found.items():
            self.say(f"  {LABELS[c]} {v}" if v else f"  {LABELS[c]}: not installed")
        missing = [c for c in CLIS if not found[c]]
        installable = [c for c in missing if INSTALL.get(c)]
        for c in missing:
            cmd = INSTALL.get(c)
            self.say(f"  to install {LABELS[c]}: {cmd}   ({INSTALL_DOCS[c]})" if cmd else
                     f"  to install {LABELS[c]}: see {INSTALL_DOCS[c]}")
        # In TUI mode skip the install prompt when CLIs are already installed unless the user has none
        ask_install = bool(installable) and (not self.a.use_tui or not any(found.values()))
        chosen = (self.a.many("install", "Install any of these now", installable, [],
                              labels={c: f"{LABELS[c]} ({INSTALL[c]})" for c in installable})
                  if ask_install else [])
        for c in chosen:
            if self.a.interactive and not self.a.yes(f"install.{c}", f"Run `{INSTALL[c]}`?", False, outside=True):
                continue
            rc, out = self.m.run(INSTALL[c], timeout=900, shell=True)
            self.say(f"  {INSTALL[c]}: exit {rc}" + (f" ({out.strip().splitlines()[-1][:120]})" if out.strip() else ""))
            found[c] = self.m.version(c)
        have = [c for c in CLIS if found[c]]
        orch = self.a.yes("orchestra", "One voice for all your sessions (orchestra mode)?",
                          bool(self.file.get("orchestra", "on", True)))
        self.set("orchestra", "on", bool(orch))
        current = self.file.get("orchestra", "clis", None)
        default = [c for c in (current or have) if c in have] or have
        if self.a.use_tui and len(have) <= 1:
            clis = default
            if clis:
                self.say(f"  attached: {LABELS[clis[0]]} (only installed CLI)")
        else:
            clis = self.a.many("clis", "The CLIs whose sessions the talker sees and runs", have, default,
                               labels={c: f"{LABELS[c]} {found[c]}" for c in have}) or default
        if clis:
            self.set("orchestra", "clis", clis)
        for c in clis:
            fn = getattr(self, f"_deliver_{c}", None)
            if fn:
                fn()

    def _deliver_claude(self):
        settings = self.m.home / ".claude" / "settings.json"
        try:
            now = json.loads(settings.read_text()) if settings.exists() else {}
        except ValueError:
            now = None
        value = (now or {}).get("crossSessionInbound")
        self.say("  Claude Code: messages go into a session open in a terminal through its inbox. A session that bypasses "
                 "permission prompts would hold them for approval; the line attests its permission mode the way Claude "
                 "Code's own sessions do, so it does not (docs/cli-commands.md). If one holds a message anyway, the "
                 "talker tells you. The setting that makes such sessions take every message without asking is "
                 f"\"crossSessionInbound\": \"accept\" in {settings} (now: {value or 'not set'}).")
        if value == "accept" or now is None:
            if now is None:
                self.say(f"  {settings} is not valid JSON: left alone")
            return
        if self.a.yes("claude_accept_inbound", "Set crossSessionInbound = accept in your Claude Code settings (a backup "
                                                "is made first)?", False, outside=True):
            if settings.exists():
                b = F.backup(settings)
                self.say(f"  backed up {settings.name} as {b.name}")
            merged = dict(now)
            merged["crossSessionInbound"] = "accept"
            F.write_private(settings, json.dumps(merged, indent=2) + "\n")
            self.say(f"  set crossSessionInbound = accept in {settings}")

    def _deliver_codex(self):
        rc, _ = self.m.run([self.m.which("codex") or "codex", "queue", "--help"], timeout=20)
        self.say("  Codex: `codex queue` is there: messages go into a running session as its next turn" if rc == 0 else
                 "  Codex: this Codex has no `codex queue`: messages to a running session are typed into its terminal "
                 "(tmux) instead; update Codex for the queue")

    def _deliver_opencode(self):
        v = self.m.version("opencode") or ""
        major = int(v.split(".")[0]) if v[:1].isdigit() else 0
        self.say("  OpenCode: the line reaches a running OpenCode through its own server (v1 API)" if major < 2 else
                 f"  OpenCode {v}: the line speaks the v1 server API; with v2 it types into the terminal (tmux) instead")

    def _deliver_agy(self):
        self.say("  Antigravity: nothing takes a message from outside; the line types into its terminal when it runs in "
                 "tmux" + ("" if self.m.which("tmux") else " (tmux is not installed)"))

    def _deliver_gemini(self):
        self.say("  Gemini CLI: one process per turn (`gemini -p -o stream-json --resume`); open terminal sessions are "
                 "typed into when running in tmux" + ("" if self.m.which("tmux") else " (tmux is not installed)"))

    def step_talker(self):
        have = [c for c in ("claude", "codex", "agy") if self.m.which(c)]
        cur = self.file.get("session", "provider", "") or (have[0] if have else "claude")
        if self.a.use_tui and len(have) == 1 and "provider" not in self.a.answers:
            provider = have[0]
            self.say(f"  talker CLI: {LABELS[provider]} (auto-detected)")
        else:
            provider = self.a.choose("provider", "The CLI the talker runs on", ["claude", "codex", "agy"], cur,
                                     labels={"claude": "Claude Code (streaming, fastest)", "codex": "Codex CLI",
                                             "agy": "Antigravity CLI (Gemini / Claude models)"})
        self.set("session", "provider", provider)
        cur_model = self.file.get("copy", "model", "") or MODELS[provider]
        if self.a.use_tui and provider in MODEL_CHOICES and "model" not in self.a.answers:
            opts = [m for m, _ in MODEL_CHOICES[provider]] + ["custom"]
            lbls = {m: f"{m} — {desc}" for m, desc in MODEL_CHOICES[provider]}
            lbls["custom"] = "Enter another model name..."
            if cur_model and cur_model not in opts:
                opts.insert(0, cur_model)
                lbls[cur_model] = f"{cur_model} (current)"
            pick = self.a.choose("model", "The talker's model", opts, cur_model if cur_model in opts else opts[0], labels=lbls)
            model = self.a.text("model_custom", "Model name", cur_model) if pick == "custom" else pick
        else:
            model = self.a.text("model", "The talker's model (a fast one suits a call)", cur_model)
        if model:
            self.set("copy", "model", model)
        else:
            self.say("  copy.model is empty: the line will not start until it is set (`codex debug models` / `agy models` list names)")
        cli = self.m.which(provider)
        if not cli:
            self.say(f"  {provider} is not installed: the talker cannot run (the clis step shows how to install it)")
            return
        if provider == "claude":
            argv = [cli, "auth", "status"]
            login_hint = "claude auth login"
        elif provider == "agy":
            argv = [cli, "login", "--status"]
            login_hint = "agy login"
        else:
            argv = [cli, "login", "status"]
            login_hint = "codex login"
        rc, out = self.m.run(argv, timeout=20)
        self.say(f"  {LABELS[provider]} sign-in: " + ("ok" if rc == 0 else f"not signed in ({' '.join(argv[1:])}: exit {rc}); "
                                                      f"run `{login_hint}`"))
        self.say("  The talker uses that CLI's own sign-in; the line keeps no model key of its own.")

    def step_models(self):
        ram = self.m.ram_bytes()
        gb = ram / 1024 ** 3 if ram else None
        small = ram is not None and ram < SMALL_RAM
        self.say(f"  memory: {gb:.0f} GB" if gb else "  memory: unknown")
        default_two = not small and bool(self.file.get("models", "parakeet_dir", "x") != "")
        if self.a.use_tui and ram is not None and "two_recognisers" not in self.a.answers:
            two = default_two
            self.say("  recognisers: Moonshine + Parakeet (auto-selected for your RAM)" if two else
                     "  recognisers: Moonshine only (under 8 GB RAM)")
        else:
            two = self.a.yes("two_recognisers", "Hear with two recognisers (Moonshine and Parakeet; needs about 8 GB)?",
                             default_two)
        if not two:
            self.set("models", "parakeet_dir", "")
        elif self.file.get("models", "parakeet_dir", None) == "":
            self.set("models", "parakeet_dir", config.SECTIONS["models"]["parakeet_dir"].default)
        if self.a.use_tui and self._models_cached() and "fetch_models" not in self.a.answers:
            self.say("  speech models already downloaded")
            return
        if self.a.yes("fetch_models", "Download the speech models now (about 1 GB; each licence is shown first)?", False,
                      outside=True):
            self.save()
            fetch = self.fetch or (lambda cfg, yes: __import__("voice_line.fetch_models", fromlist=["main"]).main(cfg, yes=yes))
            rc = fetch(self.cfg(), not self.a.interactive)
            self.say("  models fetched" if rc == 0 else f"  fetch-models: exit {rc}")

    def _key(self):
        """The page key: line.key_file (made when missing). -> the key."""
        kf = self.file.get("line", "key_file", None)
        if not kf:
            kf = str(self.m.home / ".config" / "voice-line" / "key")
            self.set("line", "key_file", kf)
        path = pathlib.Path(kf).expanduser()
        if not path.exists() or not path.read_text().strip():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            F.write_private(path, keys.new() + "\n")
            self.say(f"  made a page key in {path}")
        return path.read_text().strip()

    def _keychain(self, key):
        """The key into the system keychain, given on stdin (never on a command line). -> the command that prints it."""
        s, a = KEYCHAIN["service"], KEYCHAIN["account"]
        if self.m.which("security"):                # (macOS: its keychain tool; asked of the machine, so tests need no Mac)
            rc, _ = self.m.run(["security", "-i"], input=f"add-generic-password -U -s {s} -a {a} -w {key}\n", timeout=20)
            cmd = f"security find-generic-password -s {s} -a {a} -w"
        elif self.m.which("secret-tool"):
            rc, _ = self.m.run(["secret-tool", "store", "--label=voice-line page key", "service", s, "account", a],
                               input=key, timeout=20)
            cmd = f"secret-tool lookup service {s} account {a}"
        else:
            self.say("  no system keychain found (security, secret-tool): the key stays in its file")
            return None
        if rc != 0:
            self.say(f"  the keychain refused the key (exit {rc}): it stays in its file")
            return None
        return cmd

    def step_reach(self):
        ts = self.m.tailscale_name()
        options = ["local", "tailscale", "lan", "relay"]
        default = "tailscale" if ts else "local"
        labels = {
            "tailscale": f"Tailscale ({ts} — private HTTPS, recommended)" if ts else "Tailscale (not running right now)",
            "local": "This machine only (localhost)",
            "lan": "Local network (LAN IP)",
            "relay": "Your own HTTPS reverse proxy / relay",
        }
        how = self.a.choose("reach", "How your phone reaches the line: this machine only, Tailscale, the LAN, or your "
                                     "own HTTPS relay", options, default, labels=labels)
        key = self._key()
        has_kc = bool(self.m.which("security") or self.m.which("secret-tool"))
        if (not self.a.use_tui or has_kc) and self.a.yes("keychain", "Keep the page key in the system keychain (line.key_command reads it)?", False,
                                                         outside=True):
            cmd = self._keychain(key)
            if cmd:
                self.set("line", "key_command", cmd)
                self.say("  the key is in the keychain; its file can be deleted once the line has started with it")
        cfg = self.cfg()
        rtc = cfg.rtc.path.rstrip("/")
        k = quote(key)
        if how == "local":
            url = f"http://127.0.0.1:{cfg.line.port}/?k={k}"
        elif how == "tailscale":
            if not ts:
                self.say("  Tailscale is not running here (tailscale status): start it, then run this step again")
                return
            self.set("rtc", "mode", "live")
            cmds = [f"tailscale serve --bg --https=8443 --set-path {rtc} http://127.0.0.1:{cfg.rtc.port}{rtc}",
                    f"tailscale serve --bg --https=8443 --set-path {cfg.line.path.rstrip('/')} "
                    f"http://127.0.0.1:{cfg.line.port}{cfg.line.path.rstrip('/')}"]
            self.say("  Tailscale serves the line on your tailnet only:\n    " + "\n    ".join(cmds))
            if self.a.yes("tailscale_serve", "Run these now?", False, outside=True):
                for c in cmds:
                    rc, out = self.m.run(c.split(), timeout=30)
                    self.say(f"  {c.split()[0]} serve: exit {rc}")
            url = f"https://{ts}:8443{rtc}/?k={k}"
        elif how == "lan":
            ip = self.m.lan_ip() or "<this machine's address>"
            self.set("rtc", "mode", "live")
            self.say("  a phone browser opens the microphone only on HTTPS (or on this machine itself): over plain HTTP on "
                     "the LAN, use Tailscale or a relay with a certificate instead")
            url = f"http://{ip}:{cfg.rtc.port}{rtc}/?k={k}"
        else:
            base = self.a.text("relay_url", "Your relay's HTTPS address (it forwards line.path and rtc.path here)",
                               "https://line.example.org").rstrip("/")
            self.set("rtc", "mode", "live")
            url = f"{base}{rtc}/?k={k}"
        self.say(f"  open on your phone: {url}\n  (it holds your page key: keep it to yourself)")
        self.say(qr.terminal(url))

    def step_sounds(self):
        from . import sound_sets as SS
        from . import sounds_cmd
        if not self.a.use_tui:
            for n, about in SS.ABOUT.items():
                self.say(f"  {n}: {about}")
        name = self.a.choose("sound_set", "The sound set", list(SS.SETS), self.file.get("sounds", "set", SS.DEFAULT),
                             labels={n: f"{n} — {SS.ABOUT.get(n, '')}" for n in SS.SETS})
        self.set("sounds", "set", name)
        if self.a.yes("preview", "Hear the set's sounds first?", False, outside=True):
            self.save()
            sounds_cmd.preview(self.cfg(), name, None, self.m, out=self.say, sleep=self.sleep)
        by_hand = any(self.file.has(section, key) for section, key, _ in SOUND_STATES.values())
        named = any(str(k).startswith("sound.") for k in self.a.answers)
        if not named and not self.a.yes("sound_states", "Pick a different sound for single states?", by_hand):
            return
        options = [f"builtin:{n}" for n in SS.every()] + ["", "set"]
        hint = "set, empty for none, or a builtin:<name> from `voice-line sounds`"
        for state, (section, key, when) in SOUND_STATES.items():
            ours = config.BUILTIN + SS.name(name, state)
            cur = self.file.get(section, key, "set") if self.file.has(section, key) else "set"
            v = self.a.choose(f"sound.{state}", f"The sound when {when} (the set's: {ours})", options, cur, hint=hint)
            if v == "set" or (v == ours and not self.file.has(section, key)):
                continue
            if section == "event_sound" and v == "":
                states = [x for x in self.file.get("event_sound", "states", list(SS.EVENTS)) if x != state]
                self.set("event_sound", "states", states)
                continue
            self.set(section, key, v)

    def step_service(self):
        self.save()
        try:
            folder, files, steps = services.plan(self.path.resolve(), folder=self.service_folder)
        except RuntimeError as e:
            self.say(f"  {e}")
            return
        folder = pathlib.Path(os.path.expanduser(str(folder)))
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            F.write_private(folder / name, text) if not name.endswith(".xml") else \
                (folder / name).write_text(text, encoding="utf-16")
        self.say(f"  written: {', '.join(files)} in {folder}")
        if not self.a.yes("start_service", "Start the line and its WebRTC leg now (and at login where the system allows)?",
                          False, outside=True):
            self.say("  not started. To start them:\n    " + steps.replace("\n", "\n    "))
            return
        kind = self.m.platform.service.kind
        names = list(files)
        if kind == "launchd":
            from . import permissions as P
            for chk in P.check_macos(self.cfg(), machine=self.m, prompt=True):
                self.say(f"  {chk.status}: {chk.text}")
            uid = os.getuid()
            for name, label in zip(names, ("local.voice-line", "local.voice-line-rtc")):
                if self.m.run(["launchctl", "print", f"gui/{uid}/{label}"], timeout=10)[0] == 0:
                    self.m.run(["launchctl", "bootout", f"gui/{uid}/{label}"], timeout=20)
                rc, out = self.m.run(["launchctl", "bootstrap", f"gui/{uid}", str(folder / name)], timeout=20)
                self.say(f"  launchctl bootstrap {label}: exit {rc}")
        elif kind == "systemd":
            for argv in (["systemctl", "--user", "daemon-reload"],
                         ["systemctl", "--user", "enable", "--now", "voice-line", "voice-line-rtc"]):
                rc, _ = self.m.run(argv, timeout=30)
                self.say(f"  {' '.join(argv)}: exit {rc}")
        else:
            self.say("  start them as shown:\n    " + steps.replace("\n", "\n    "))
            return
        cfg = self.cfg()
        key = self._key()
        url = f"http://127.0.0.1:{cfg.line.port}/api/state?k={quote(key)}"
        waited = 0.0
        while waited < HEALTH_S:
            if self.m.http_ok(url):
                self.say(f"  the line answers on port {cfg.line.port}")
                return
            self.sleep(2.0)
            waited += 2.0
        self.say(f"  the line did not answer within {HEALTH_S:g} s: see its log ({self.m.platform.service.logs or 'journalctl --user -u voice-line'})")

    def step_selftest(self):
        if not self.m.which("claude"):
            self.say("  the self-test needs Claude Code (claude) installed")
            return
        if not self.a.yes("self_test", "Run the self-test: a throwaway Claude Code session in an empty folder, on the "
                                       "model you pick (default the cheapest); one message queued and one steered, both confirmed?", False,
                          outside=True):
            self.say("  skipped")
            return
        run = self.self_test or (lambda cli, model: __import__("voice_line.selftest", fromlist=["run"]).run(cli, model))
        model = self.a.text("self_test_model", "The model for the self-test (Enter: the cheapest, haiku)", "haiku") or "haiku"
        ok, lines = run(self.m.which("claude"), model)
        for ln in lines:
            self.say(f"  {ln}")
        self.say("  self-test passed" if ok else "  self-test FAILED")


def answers_from(path):
    """An answers file: TOML or JSON, its answers at the top level or under [answers]."""
    text = pathlib.Path(path).read_text()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        data = json.loads(text)
    return data.get("answers", data)


def main(cfg_path, answers_file=None, yes=False, steps=None):
    answers = answers_from(answers_file) if answers_file else {}
    interactive = not answers_file and not yes and sys.stdin.isatty()
    target = pathlib.Path(cfg_path) if cfg_path else (config.find() or config.user_file())
    w = Wizard(target, Answers(answers, interactive=interactive, yes=yes))
    return w.run([s.strip() for s in steps.split(",")] if steps else None)
