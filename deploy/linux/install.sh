#!/bin/bash
# Linux: write (not start, not enable) the two systemd user units, the configuration file and the page key. Prints no
# secret. Needs the voice-line command: on PATH (pipx, uv tool), or a .venv in the checkout this script sits in.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cli=$(command -v voice-line || echo "$here/../../.venv/bin/voice-line")
[ -x "$cli" ] || { echo "install: no voice-line command (pipx install . or: python3 -m venv .venv && .venv/bin/pip install .)" >&2; exit 1; }
conf=$HOME/.config/voice-line/voice-line.toml
mkdir -p -m 700 "$(dirname "$conf")"
[ -e "$conf" ] || { "$cli" --config "$conf" init-config && chmod 600 "$conf"; }
"$cli" --config "$conf" make-key || true          # (keeps an existing key)
"$cli" --config "$conf" install-service           # (the units in ~/.config/systemd/user; nothing started)
systemctl --user daemon-reload
echo "next: edit $conf (session.provider, copy.model, and session.id or orchestra.on = true; rtc.mode = \"live\" for real calls),"
echo "      check it: $cli --config $conf check-config"
echo "      then: systemctl --user start voice-line voice-line-rtc"
