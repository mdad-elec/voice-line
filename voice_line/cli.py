"""The voice-line command.

    voice-line [--config PATH] serve           the line (page socket, audio, the copy, the door)
    voice-line [--config PATH] rtc             the WebRTC leg
    voice-line [--config PATH] fetch-models    download the speech models to where the line loads them
    voice-line [--config PATH] check-config    print the effective configuration, secrets masked; exit 78 if unusable
    voice-line [--config PATH] init-config     write the annotated example configuration (default: the user's file)
    voice-line [--config PATH] make-key        write a new page key to line.key_file
    voice-line [--config PATH] capture render|serve   the one-off echo recording tool
    voice-line [--config PATH] install-service [--print]   write this system's service files (systemd, launchd, Task
                                                            Scheduler) for this install; starts nothing
    voice-line [--config PATH] enable [--no-start]         write service files, request macOS permissions up front, and start services
    voice-line [--config PATH] vocab list|add|remove|path  manage the small editable vocabulary hints file (vocab.txt)
    voice-line [--config PATH] setup [--answers FILE] [--yes] [--steps a,b]   set the line up step by step (docs/setup.md)
    voice-line [--config PATH] doctor [--fix]   what is wrong and what to do; --fix adds missing settings and prompts macOS permissions
    voice-line [--config PATH] sounds [--play] [--set NAME] [--state a,b]   the sound sets, listed or played (docs/sounds.md)
    voice-line [--config PATH] restart [--no-wait] [--wait-only]   restart services once any active call ends

The configuration is read once, here, before any module that uses it is imported (config.py)."""
from __future__ import annotations

import argparse
import os
import pathlib
import sys

from . import __version__, config


def _parser():
    p = argparse.ArgumentParser(prog="voice-line", description="Call your coding agents: one voice for all your coding-CLI "
                                "sessions (orchestra.on = true), or a voice line to one session (orchestra.on = false).")
    p.add_argument("--config", metavar="PATH", help="the configuration file (default: $VOICE_LINE_CONFIG, else "
                                                    "voice-line.toml at the root of a checkout, else "
                                                    "~/.config/voice-line/voice-line.toml)")
    p.add_argument("--version", action="version", version=f"voice-line {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.add_parser("serve", help="run the line")
    sub.add_parser("rtc", help="run the WebRTC leg")
    f = sub.add_parser("fetch-models", help="download the speech models (shows their licences first)")
    f.add_argument("--yes", action="store_true", help="download without asking after the licences are shown")
    sub.add_parser("check-config", help="print the effective configuration with secrets masked")
    i = sub.add_parser("init-config", help="write the annotated example configuration to --config PATH, else "
                                           "~/.config/voice-line/voice-line.toml")
    i.add_argument("--force", action="store_true", help="replace an existing file")
    k = sub.add_parser("make-key", help="write a new page key (URL-safe) to line.key_file")
    k.add_argument("--force", action="store_true", help="replace an existing key file")
    c = sub.add_parser("capture", help="the one-off echo recording tool")
    c.add_argument("what", choices=("render", "serve"))
    s = sub.add_parser("install-service", help="write this system's service files for the line and the leg (starts nothing)")
    s.add_argument("--print", dest="show", action="store_true", help="print the files instead of writing them")
    s.add_argument("--folder", metavar="DIR", help="write them here instead of the system's place")
    en = sub.add_parser("enable", help="write service files, request macOS permissions up front, and enable/start the services")
    en.add_argument("--folder", metavar="DIR", help="write service files here instead of the system's place")
    en.add_argument("--no-start", action="store_true", help="write files and check permissions without starting services")
    en.add_argument("--no-permissions", action="store_true", help="skip upfront macOS permission prompts")
    vb = sub.add_parser("vocab", help="manage the small editable vocabulary hints file (vocab.txt, hot-reloaded)")
    vb.add_argument("action", choices=["list", "add", "remove", "path"])
    vb.add_argument("term", nargs="?", help="canonical term to add or remove")
    vb.add_argument("--alias", action="append", default=[], metavar="HEARD",
                    help="spoken mishearing to auto-rewrite to TERM (repeatable)")
    w = sub.add_parser("setup", help="set the line up step by step: your name, the CLIs, the talker, the models, how a "
                                     "phone reaches it, sounds, the service, a self-test (docs/setup.md)")
    w.add_argument("--answers", metavar="FILE", help="answers file (TOML or JSON): no questions asked")
    w.add_argument("--yes", action="store_true", help="take every default without asking (never installs, downloads, "
                                                      "starts or changes anything outside the configuration file)")
    w.add_argument("--steps", metavar="LIST", help="only these steps, comma-separated: name, clis, talker, models, "
                                                   "reach, sounds, service, selftest")
    so = sub.add_parser("sounds", help="the sound sets and the sound of each state; --play plays them (docs/sounds.md)")
    so.add_argument("--play", action="store_true", help="play them on this machine, at the line's levels")
    so.add_argument("--set", dest="set_name", metavar="NAME", help="this set instead of sounds.set")
    so.add_argument("--state", metavar="LIST", help="only these states, comma-separated")
    v = sub.add_parser("voice", help="speaker verification: enrol, list, remove or test voices (speaker.on)")
    v.add_argument("action", choices=["enroll", "list", "remove", "test"])
    v.add_argument("name", nargs="?", help="the voice's name (enroll, remove)")
    v.add_argument("--wav", nargs="*", default=None, help="enroll/test from these WAV files instead of the kept call turns")
    d = sub.add_parser("doctor", help="check the line: configuration, sessions, held messages, CLIs, services, models, key")
    d.add_argument("--fix", action="store_true", help="add the settings an older configuration file lacks (backed up first)")
    r = sub.add_parser("restart", help="restart the line and WebRTC services, waiting for any active call to finish first")
    r.add_argument("--no-wait", action="store_true", help="restart immediately without waiting for an active call to end")
    r.add_argument("--wait-only", action="store_true", help="wait until no call is active and exit without restarting")
    r.add_argument("--poll", type=float, default=2.0, metavar="SECS", help="seconds between active-call checks (default: 2)")
    r.add_argument("--timeout", type=float, default=0.0, metavar="SECS", help="give up after SECS if a call is still active (0: wait indefinitely)")
    return p


def check(cfg):
    """-> the message that refuses a start of the line with this configuration, or None."""
    from .server import NO_SESSION, NO_TALKER, PROVIDERS
    if cfg.test.door_dir and cfg.test.talker_command:
        return None
    if cfg.session.provider not in PROVIDERS or not cfg.copy.model.strip():
        return NO_TALKER
    if not cfg.session.id.strip() and not cfg.session.pick and not cfg.orchestra.on:   # (orchestra: none is named)
        return NO_SESSION.format(cli="Codex" if cfg.session.provider == "codex" else "Claude Code")
    return None


def init_config(path=None, force=False):
    """Write the annotated example configuration (every setting, its default and meaning) where the line will find it."""
    target = pathlib.Path(path).expanduser() if path else config.user_file()
    if target.exists() and not force:
        print(f"{target} exists; edit it, or pass --force to replace it", file=sys.stderr)
        return 1
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)     # (it may come to hold secret commands)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(config.example())
    print(f"wrote {target}: fill in session.provider and copy.model (and session.id or session.pick, or set orchestra.on = true)")
    return 0


def main(argv=None):
    a = _parser().parse_args(argv)
    if not a.command:
        _parser().print_help()
        return 2
    if a.command == "init-config":
        return init_config(a.config, force=a.force)
    if a.command == "setup":            # (reads the file itself: an older or broken one is what it is there to mend)
        from . import wizard
        return wizard.main(a.config, answers_file=a.answers, yes=a.yes, steps=a.steps)
    if a.command == "doctor":
        from . import doctor
        return doctor.run(a.config, fix=a.fix)
    cfg = config.load(a.config)
    if a.command == "sounds":
        from . import sounds_cmd
        return sounds_cmd.main(cfg, play=a.play, set_name=a.set_name, states=a.state)
    if a.command == "serve":
        config.apply_model_environment(cfg)
        import asyncio
        from . import server
        asyncio.run(server.main())
    elif a.command == "rtc":
        from . import rtc
        rtc.main()
    elif a.command == "fetch-models":
        from . import fetch_models
        return fetch_models.main(cfg, yes=a.yes)
    elif a.command == "voice":
        from . import voice_cmd
        return voice_cmd.main(cfg, a.action, a.name, a.wav)
    elif a.command == "check-config":
        print(f"# configuration file: {cfg.source or 'none (defaults and VOICE_LINE_* variables only)'}")
        print(config.render(cfg))
        for note in getattr(cfg, "deprecated", []):
            print(f"deprecated: {note}", file=sys.stderr)
        for name in getattr(cfg, "lacking", []):
            print(f"not in your file: {name} (its default is used; `voice-line doctor --fix` or `voice-line setup` adds "
                  "it)", file=sys.stderr)
        why = check(cfg)
        if why:
            print(why, file=sys.stderr)
            return config.EX_CONFIG
    elif a.command == "make-key":
        from . import key
        return key.make(cfg.line.key_file, force=a.force)
    elif a.command == "install-service":
        if cfg.source is None:
            print("install-service needs the configuration file the service will read: --config PATH", file=sys.stderr)
            return config.EX_CONFIG
        from . import service
        return service.install(pathlib.Path(cfg.source).resolve(), show=a.show, folder=a.folder)
    elif a.command == "enable":
        if cfg.source is None:
            print("enable needs the configuration file the service will read: --config PATH", file=sys.stderr)
            return config.EX_CONFIG
        from . import service
        return service.enable(cfg, folder=a.folder, start=not a.no_start, check_permissions=not a.no_permissions)
    elif a.command == "vocab":
        from . import vocab
        return vocab.cli_main(cfg, a.action, a.term, a.alias)
    elif a.command == "restart":
        from . import service
        return service.restart(cfg, wait=not a.no_wait, wait_only=a.wait_only, poll_s=a.poll, timeout_s=a.timeout)
    elif a.command == "capture":
        config.apply_model_environment(cfg)
        from . import capture
        capture.main(a.what)
    return 0
