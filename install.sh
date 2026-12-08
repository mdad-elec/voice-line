#!/bin/sh
# voice-line: install or update in one line, on macOS (Apple silicon) and Linux.
#
#   curl -fsSL https://raw.githubusercontent.com/mdad-elec/voice-line/main/install.sh | sh
#
# First run: installs the voice-line command (with uv, or pipx when uv is missing; uv is installed first when neither
# is there) and starts `voice-line setup`. Later runs: update to the latest main and restart the line's services if
# they are running; your configuration is left as it is. Settings, all optional:
#
#   VOICE_LINE_REF=v0.2.0     a branch, tag or commit instead of main
#   VOICE_LINE_SETUP=no       do not start the wizard after a first install (yes: start it after an update too)
#   VOICE_LINE_SOURCE=...     where to install from (default: the GitHub repository, over HTTPS, else SSH)
#
# Windows: see deploy/windows/README.md.
set -eu

main() {
    repo="mdad-elec/voice-line"
    ref="${VOICE_LINE_REF:-main}"
    setup="${VOICE_LINE_SETUP:-auto}"
    say() { printf '%s\n' "voice-line: $*"; }
    fail() { printf '%s\n' "voice-line: $*" >&2; exit 1; }

    case "$(uname -s)" in
        Darwin) os=macos ;;
        Linux) os=linux ;;
        *) fail "this installer is for macOS and Linux; on Windows see https://github.com/$repo/blob/main/deploy/windows/README.md" ;;
    esac

    # Python 3.12 or later
    py=""
    for c in python3.14 python3.13 python3.12 python3; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
            py=$(command -v "$c"); break
        fi
    done
    [ -n "$py" ] || fail "needs Python 3.12 or later (macOS: brew install python@3.13; Debian/Ubuntu: apt install python3.12)"
    command -v git >/dev/null 2>&1 || fail "needs git"

    # where from: HTTPS when it answers, else SSH (a private repository with your SSH key)
    if [ -n "${VOICE_LINE_SOURCE:-}" ]; then
        src="$VOICE_LINE_SOURCE"
    elif GIT_TERMINAL_PROMPT=0 git ls-remote "https://github.com/$repo.git" HEAD >/dev/null 2>&1; then
        src="git+https://github.com/$repo.git"
    elif git ls-remote "git@github.com:$repo.git" HEAD >/dev/null 2>&1 </dev/null; then
        src="git+ssh://git@github.com/$repo.git"
    else
        fail "cannot reach github.com/$repo over HTTPS or SSH (a private repository needs your SSH key on GitHub)"
    fi

    conf="${XDG_CONFIG_HOME:-$HOME/.config}/voice-line/voice-line.toml"
    if command -v voice-line >/dev/null 2>&1 || [ -e "$conf" ]; then mode=update; else mode=install; fi

    # the installer: uv, else pipx, else uv installed by its own script
    if ! command -v uv >/dev/null 2>&1 && ! command -v pipx >/dev/null 2>&1; then
        say "installing uv (https://docs.astral.sh/uv/), which installs the voice-line command"
        curl -LsSf https://astral.sh/uv/install.sh | sh
        PATH="$HOME/.local/bin:$PATH"; export PATH
    fi

    say "$( [ $mode = install ] && echo installing || echo updating ) from $src@$ref"
    # Linux: PyTorch's small CPU build (the default build is large); macOS: PyPI's wheel is the CPU build already
    if command -v uv >/dev/null 2>&1; then
        if [ $os = linux ]; then
            uv tool install --force --python "$py" --extra-index-url https://download.pytorch.org/whl/cpu \
                --index-strategy unsafe-best-match "voice-line @ $src@$ref"
        else
            uv tool install --force --python "$py" "voice-line @ $src@$ref"
        fi
        bin="$(uv tool dir --bin 2>/dev/null || echo "$HOME/.local/bin")"
    else
        if [ $os = linux ]; then
            pipx install --force --python "$py" --pip-args="--extra-index-url https://download.pytorch.org/whl/cpu" "$src@$ref"
        else
            pipx install --force --python "$py" "$src@$ref"
        fi
        bin="${PIPX_BIN_DIR:-$HOME/.local/bin}"
    fi
    vl="$bin/voice-line"
    [ -x "$vl" ] || vl=$(command -v voice-line) || fail "installed, but no voice-line command in $bin"
    say "$("$vl" --version 2>/dev/null || echo installed) at $vl"
    case ":$PATH:" in *":$bin:"*) ;; *) say "add $bin to your PATH (uv tool update-shell, or pipx ensurepath)" ;; esac

    # An update waits for any active call to end (via GET /api/state) unless VOICE_LINE_RESTART_NOW=yes, then restarts
    # the line's services when they run this install. Services running another copy (a checkout's .venv) are left alone.
    if [ $mode = update ]; then
        if [ "${VOICE_LINE_RESTART_NOW:-no}" != yes ]; then
            "$vl" restart --wait-only || true
        fi
        real_vl=$(cd "$(dirname "$vl")" && pwd -P)/$(basename "$vl")
        if [ $os = macos ]; then
            for s in local.voice-line local.voice-line-rtc; do
                prog=$(launchctl print "gui/$(id -u)/$s" 2>/dev/null | sed -n 's/^[[:space:]]*program = //p' | head -1)
                [ -n "$prog" ] || continue
                if [ "$prog" = "$vl" ] || [ "$prog" = "$real_vl" ]; then
                    launchctl kickstart -k "gui/$(id -u)/$s" && say "restarted $s"
                else
                    say "$s runs $prog, not this install: left as it is (voice-line install-service rewrites it for this one)"
                fi
            done
        else
            for s in voice-line voice-line-rtc; do
                systemctl --user is-active --quiet "$s" 2>/dev/null || continue
                prog=$(systemctl --user show -p ExecStart --value "$s" | sed -n 's/.*path=\([^ ;]*\).*/\1/p' | head -1)
                if [ "$prog" = "$vl" ] || [ "$prog" = "$real_vl" ]; then
                    systemctl --user restart "$s" && say "restarted $s"
                else
                    say "$s runs $prog, not this install: left as it is (voice-line install-service rewrites it for this one)"
                fi
            done
        fi
    fi

    if [ "$setup" = yes ] || { [ "$setup" = auto ] && [ $mode = install ]; }; then
        if [ -r /dev/tty ]; then
            say "starting the setup (voice-line setup): Enter takes the default at every question"
            "$vl" setup </dev/tty
        else
            say "next: voice-line setup"
        fi
    else
        say "done. voice-line doctor checks it all; voice-line setup changes any answer"
    fi
}

main "$@"
