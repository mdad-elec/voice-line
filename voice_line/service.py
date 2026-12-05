"""The two processes as a service of the user's session, on each system (system.HERE.service.kind):

    voice-line [--config PATH] install-service [--print] [--folder DIR]

writes the service files for this install (the `voice-line` command of this environment, the one configuration file) and
prints how to start them. It starts nothing and loads nothing at login. The files:

  systemd          voice-line.service, voice-line-rtc.service (user units, with this install's paths)
  launchd          local.voice-line.plist, local.voice-line-rtc.plist (launchd expands neither %h nor ~; its own PATH has
                   neither Homebrew nor the coding CLIs, so PATH is written in)
  task-scheduler   voice-line.xml, voice-line-rtc.xml (Task Scheduler tasks at logon; output appended to the logs folder).
                   NOT RUN on real Windows by the maintainers: checked by unit tests only.

Every file runs `voice-line --config <file> serve` (the line) or `... rtc` (the WebRTC leg). A start refused for its
configuration exits 78: systemd does not restart it; launchd and Task Scheduler do, after their own wait."""
from __future__ import annotations

import os
import pathlib
import shutil
import sys
from xml.sax.saxutils import escape

from . import system

LABELS = {"serve": "voice-line", "rtc": "voice-line-rtc"}
WHAT = {"serve": "the line: page socket, audio, the copy, the door into the working session",
        "rtc": "the WebRTC leg: the call's audio between the browser and the line"}


def _cli():
    """The voice-line command of this environment (beside the running interpreter)."""
    here = pathlib.Path(sys.executable).parent
    for name in ("voice-line", "voice-line.exe"):
        if (here / name).exists():
            return str(here / name)
    return shutil.which("voice-line") or str(here / "voice-line")


def cli_path(platform=None):
    """Folders the service's PATH needs, in order: the coding CLIs' and node's (found on this PATH now), then the system's."""
    platform = platform or system.HERE
    base = {"launchd": ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"],
            "systemd": ["~/.local/bin", "/usr/local/bin", "/usr/bin", "/bin"]}.get(platform.service.kind, [])
    found = []
    for tool in ("claude", "codex", "node", "opencode", "agy"):
        hit = shutil.which(tool)
        if hit and os.path.dirname(hit) not in found:
            found.append(os.path.dirname(hit))
    out = []
    for d in found + base:
        d = os.path.expanduser(d)
        if d not in out:
            out.append(d)
    return out


def systemd(command, cli, config, path, logs):
    unit = {"serve": "[Unit]\nDescription=Voice line ({})\n", "rtc": "[Unit]\nDescription=Voice line WebRTC leg ({})\n"
            "After=voice-line.service\nWants=voice-line.service\n"}[command].format(WHAT[command].split(": ", 1)[1])
    return (unit + "[Service]\nType=simple\nUMask=0077\n"
            f"ExecStart={cli} --config {config} {command}\n"
            + (f"Environment=PATH={':'.join(path)}\n" if command == "serve" else "")
            + "Restart=on-failure\nRestartSec=5\nRestartPreventExitStatus=78\n[Install]\nWantedBy=default.target\n")


def launchd(command, cli, config, path, logs):
    label = "local." + LABELS[command]
    log = f"{logs}/{'line' if command == 'serve' else 'rtc'}.log"
    args = "".join(f"\t\t<string>{escape(a)}</string>\n" for a in (cli, "--config", config, command))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Voice line: {escape(WHAT[command])}. Written by voice-line install-service. -->
<plist version="1.0">
<dict>
\t<key>Label</key>
\t<string>{label}</string>
\t<key>ProgramArguments</key>
\t<array>
{args}\t</array>
\t<key>EnvironmentVariables</key>
\t<dict>
\t\t<key>PATH</key>
\t\t<string>{escape(':'.join(path))}</string>
\t</dict>
\t<key>Umask</key>
\t<integer>63</integer>
\t<key>RunAtLoad</key>
\t<true/>
\t<key>KeepAlive</key>
\t<dict>
\t\t<key>SuccessfulExit</key>
\t\t<false/>
\t</dict>
\t<key>ThrottleInterval</key>
\t<integer>5</integer>
\t<key>ProcessType</key>
\t<string>Interactive</string>
\t<key>StandardOutPath</key>
\t<string>{escape(log)}</string>
\t<key>StandardErrorPath</key>
\t<string>{escape(log)}</string>
</dict>
</plist>
"""


def task_scheduler(command, cli, config, path, logs):
    log = f"{logs}\\{'line' if command == 'serve' else 'rtc'}.log"
    args = f'/d /c "set PYTHONUTF8=1&& "{cli}" --config "{config}" {command} >> "{log}" 2>&1"'    # (UTF-8, not the code page)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<!-- Voice line: {escape(WHAT[command])}. Written by voice-line install-service. Untested on real Windows. -->
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Voice line: {escape(WHAT[command])}</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <Hidden>true</Hidden>
  </Settings>
  <Actions Context="Author"><Exec><Command>cmd.exe</Command><Arguments>{escape(args)}</Arguments></Exec></Actions>
</Task>
"""


RENDER = {"systemd": (systemd, "{}.service"), "launchd": (launchd, "local.{}.plist"),
          "task-scheduler": (task_scheduler, "{}.xml")}


def plan(config, cli=None, platform=None, folder=None, path=None):
    """-> (folder, {file name: text}, the next steps as text) for this system. Nothing is written."""
    platform = platform or system.HERE
    kind = platform.service.kind
    if kind not in RENDER:
        raise RuntimeError(f"no service files for {platform.name}: run `voice-line serve` and `voice-line rtc` yourself")
    render, name = RENDER[kind]
    folder = os.path.expanduser(folder or platform.service.folder)
    logs = os.path.expanduser(platform.service.logs) if platform.service.logs else ""
    cli, path = cli or _cli(), path if path is not None else cli_path(platform)
    files = {name.format(LABELS[c]): render(c, cli, str(config), path, logs) for c in ("serve", "rtc")}
    names = list(files)
    if kind == "systemd":
        steps = ["systemctl --user daemon-reload", "systemctl --user start voice-line voice-line-rtc",
                 "systemctl --user enable voice-line voice-line-rtc     # (at login)"]
    elif kind == "launchd":
        steps = [f"launchctl bootstrap gui/$(id -u) {folder}/{names[0]} {folder}/{names[1]}",
                 "launchctl bootout gui/$(id -u)/local.voice-line; launchctl bootout gui/$(id -u)/local.voice-line-rtc   # stop",
                 f"cp {folder}/local.voice-line*.plist ~/Library/LaunchAgents/     # (at login)", f"logs: {logs}"]
    else:
        steps = [f'schtasks /Create /TN "{LABELS[c]}" /XML "{folder}\\{n}"' for c, n in zip(("serve", "rtc"), names)]
        steps += ['schtasks /Run /TN "voice-line"; schtasks /Run /TN "voice-line-rtc"', f"logs: {logs}"]
    return folder, files, "\n".join(steps)


def install(config, show=False, folder=None, out=print):
    """voice-line install-service: write (or with show, print) the service files; start nothing."""
    where, files, steps = plan(config, folder=folder)
    if show:
        for name, text in files.items():
            out(f"# ---- {where}/{name}\n{text}")
        return 0
    pathlib.Path(where).mkdir(parents=True, exist_ok=True)
    logs = system.HERE.service.logs
    if logs:
        pathlib.Path(os.path.expanduser(logs)).mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        p = pathlib.Path(where) / name
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-16" if name.endswith(".xml") else "utf-8")
        os.replace(tmp, p)
    out(f"written (not started, not loaded at login): {', '.join(files)} in {where}\nnext:\n{steps}")
    return 0
