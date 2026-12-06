"""voice-line setup: the line set up step by step, interactive or from an answers file, and safe to run again.

    voice-line [--config PATH] setup [--answers FILE] [--yes] [--steps name,clis,...]

Steps (docs/setup.md), each reading what is already set as its default, so a second run with the same answers changes
nothing:

  name      how the talker addresses you (line.caller_name; it stays in your configuration file only)
  clis      the coding CLIs found here and their versions; which to attach (orchestra.clis, orchestra.on); the official
            install command of a missing one, run only on a yes; each CLI's delivery: Claude Code's inbox (and its
            crossSessionInbound setting, written to ~/.claude/settings.json only on an explicit yes, merged, backed up
            first), Codex's queue, OpenCode's server, Antigravity typed
  talker    the CLI the talker runs on and its model (session.provider, copy.model); the CLI's own sign-in is checked
  models    the speech models for this machine's memory, fetched with their licences shown (voice-line fetch-models)
  reach     how a phone reaches the line (this machine, Tailscale, the LAN, your own HTTPS relay), the page key (made if
            missing, kept in the system keychain on a yes), and the address with a QR code
  sounds    a sound per state, each previewed on a yes
  service   the service files written; started and its health checked on a yes
  selftest  a throwaway Claude Code session in an empty folder: a message queued and one steered, both confirmed

Scripted mode (an answers file, or --yes): an unanswered question takes its default, and every step that changes something
outside the configuration file or runs a program (installing, Claude Code's settings, downloading, `tailscale serve`,
the keychain, starting the service, the self-test) is skipped unless the answers say yes. The configuration file is backed
up once before the first change (settings_file.py); everything is written private (0600)."""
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
# The official install command of each CLI, as its own documentation gives it (checked 2026-12-06); run only on a yes.
INSTALL = {"claude": "curl -fsSL https://claude.ai/install.sh | bash",
           "codex": "npm install -g @openai/codex",
           "opencode": "curl -fsSL https://opencode.ai/install | bash",
           "agy": None}
INSTALL_DOCS = {"claude": "https://code.claude.com/docs/en/setup", "codex": "https://github.com/openai/codex",
                "opencode": "https://opencode.ai/docs/", "agy": "https://antigravity.google/docs/cli/"}
MODELS = {"claude": "sonnet", "codex": ""}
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


class Answers:
    """The questions: asked at the terminal, or taken from an answers mapping (scripted). In scripted mode an unanswered
    question takes its default, and a yes/no question about changing anything outside the configuration is a no."""

    def __init__(self, answers=None, interactive=False, yes=False, inp=input, out=print):
        self.answers = dict(answers or {})
        self.interactive, self.yes_all, self.inp, self.out = interactive, yes, inp, out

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

    def choose(self, key, question, options, default, hint=None):
        """hint: shown in place of the options when they are too many to list in the question."""
        while True:
            v = str(self._get(key, f"{question} ({hint or '/'.join(options)})", default)).strip()
            if v in options or not self.interactive:
                return v if v in options else default
            self.out(f"  one of: {', '.join(options)}")

    def many(self, key, question, options, default):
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

    def run(self, steps=None):
        steps = list(steps or STEPS)
        bad = [s for s in steps if s not in STEPS]
        if bad:
            self.say(f"no such step: {', '.join(bad)} (the steps: {', '.join(STEPS)})")
            return 2
        self.say(f"voice-line setup: {self.path}" + ("" if self.file.existed else " (new)"))
        lacking = F.missing(self.file.values()) if self.file.existed else []
        if lacking:
            self.say("  your file lacks: " + ", ".join(f"{s}.{k}" for s, k in lacking) + " (asked below)")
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
        name = self.a.text("name", "Your name, as the talker should address you (empty: \"the caller\")",
                           self.file.get("line", "caller_name", ""))
        from . import caller
        self.set("line", "caller_name", caller.clean(name))

    def step_clis(self):
        found = {c: self.m.version(c) for c in CLIS}
        for c, v in found.items():
            self.say(f"  {LABELS[c]} {v}" if v else f"  {LABELS[c]}: not installed")
        missing = [c for c in CLIS if not found[c]]
        for c in missing:
            cmd = INSTALL[c]
            self.say(f"  to install {LABELS[c]}: {cmd}   ({INSTALL_DOCS[c]})" if cmd else
                     f"  to install {LABELS[c]}: see {INSTALL_DOCS[c]}")
        chosen = self.a.many("install", "Install any of these now", [c for c in missing if INSTALL[c]], [])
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
        clis = self.a.many("clis", "The CLIs whose sessions the talker sees and runs", have, default) or default
        if clis:
            self.set("orchestra", "clis", clis)
        for c in clis:
            getattr(self, f"_deliver_{c}")()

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

    def step_talker(self):
        have = [c for c in ("claude", "codex") if self.m.which(c)] or ["claude", "codex"]
        cur = self.file.get("session", "provider", "") or have[0]
        provider = self.a.choose("provider", "The CLI the talker runs on", ["claude", "codex"], cur)
        self.set("session", "provider", provider)
        model = self.a.text("model", "The talker's model (a fast one suits a call)",
                            self.file.get("copy", "model", "") or MODELS[provider])
        if model:
            self.set("copy", "model", model)
        else:
            self.say("  copy.model is empty: the line will not start until it is set (`codex debug models` lists names)")
        cli = self.m.which(provider)
        if not cli:
            self.say(f"  {provider} is not installed: the talker cannot run (the clis step shows how to install it)")
            return
        argv = [cli, "auth", "status"] if provider == "claude" else [cli, "login", "status"]
        rc, out = self.m.run(argv, timeout=20)
        self.say(f"  {LABELS[provider]} sign-in: " + ("ok" if rc == 0 else f"not signed in ({' '.join(argv[1:])}: exit {rc}); "
                                                      f"run `{provider} {'auth login' if provider == 'claude' else 'login'}`"))
        self.say("  The talker uses that CLI's own sign-in; the line keeps no model key of its own.")

    def step_models(self):
        ram = self.m.ram_bytes()
        gb = ram / 1024 ** 3 if ram else None
        small = ram is not None and ram < SMALL_RAM
        self.say(f"  memory: {gb:.0f} GB" if gb else "  memory: unknown")
        two = self.a.yes("two_recognisers", "Hear with two recognisers (Moonshine and Parakeet; needs about 8 GB)?",
                         not small and bool(self.file.get("models", "parakeet_dir", "x") != ""))
        if not two:
            self.set("models", "parakeet_dir", "")
        elif self.file.get("models", "parakeet_dir", None) == "":
            self.set("models", "parakeet_dir", config.SECTIONS["models"]["parakeet_dir"].default)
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
        how = self.a.choose("reach", "How your phone reaches the line: this machine only, Tailscale, the LAN, or your "
                                     "own HTTPS relay", options, default)
        key = self._key()
        if self.a.yes("keychain", "Keep the page key in the system keychain (line.key_command reads it)?", False,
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
        for n, about in SS.ABOUT.items():
            self.say(f"  {n}: {about}")
        name = self.a.choose("sound_set", "The sound set", list(SS.SETS), self.file.get("sounds", "set", SS.DEFAULT))
        self.set("sounds", "set", name)
        if self.a.yes("preview", "Hear the set's sounds first?", False, outside=True):
            self.save()
            sounds_cmd.preview(self.cfg(), name, None, self.m, out=self.say, sleep=self.sleep)
        # A sound per state is asked only on a yes (or when the answers name one): the set covers every state, so most
        # people pick a set and are done. A state is set by hand only when it differs from the set's sound (so a later
        # change of set still reaches it).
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
                                       "cheapest model; one message queued and one steered, both confirmed?", False,
                          outside=True):
            self.say("  skipped")
            return
        run = self.self_test or (lambda cli, model: __import__("voice_line.selftest", fromlist=["run"]).run(cli, model))
        ok, lines = run(self.m.which("claude"), "haiku")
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
