# Setting the line up

`voice-line setup` walks through everything the line needs, one step at a time, and `voice-line doctor` checks it all
again at any time. Both read and write your own configuration file (`~/.config/voice-line/voice-line.toml`, or the one
`--config` names) and nothing else unless you say yes.

```sh
voice-line setup                      # interactive: each question shows what is set now as its default
voice-line setup --steps name,reach   # only these steps
voice-line setup --yes                # every default, no questions (changes nothing outside the configuration file)
voice-line setup --answers answers.toml
voice-line doctor                     # one line per check: ok, warn or FAIL, and what to do
voice-line doctor --fix               # also adds the settings an older file lacks (backed up first)
```

## Safe to run again

Every step starts from what the file already holds, so running setup a second time with the same answers changes nothing.
Before the first change to an existing file, setup copies it beside itself as `voice-line.toml.bak-<date>-<time>`. Files
it writes (the configuration, the page key, Claude Code's settings) are private (mode 600).

## The steps

| Step | What it does | Changes anything outside the file? |
|---|---|---|
| `name` | Your name, as the talker should address you (`line.caller_name`). Empty: the talker says "the caller". The name stays in your configuration file and goes into the talker's instructions at the start of each call (orchestra and single-session alike). | no |
| `clis` | Finds Claude Code, Codex, OpenCode and Antigravity and their versions; orchestra mode on or off; which CLIs the talker sees (`orchestra.clis`); how each one takes a message (below). For a missing CLI it prints the official install command and runs it only on a yes. | installing a CLI; Claude Code's settings |
| `talker` | The CLI the talker runs on (`session.provider`) and its model (`copy.model`); checks that CLI is signed in. The talker uses that CLI's own sign-in, so the line keeps no model key of its own. | no |
| `models` | Shows this machine's memory and suggests one recogniser or two (two need about 8 GB); downloads the speech models on a yes, each licence shown first (`voice-line fetch-models`). | downloading |
| `reach` | How your phone reaches the line: this machine only, Tailscale, the LAN, or your own HTTPS relay. Makes the page key if there is none, offers to keep it in the system keychain (macOS Keychain, or `secret-tool` on Linux) and read it with `line.key_command`, then prints the address and a QR code to scan. For Tailscale it prints the two `tailscale serve` commands and runs them on a yes. | the keychain; `tailscale serve` |
| `sounds` | The sound set (`sounds.set`: retro, minimal or warm), played first on a yes at the line's levels; then, for each state (hearing, tool, tool end, thinking and the events sent, finished, needs you, held, error), the set's sound, another packaged one, or none. A state is written to the file only when it differs from the set's, so changing the set later still reaches it. | playing sounds |
| `service` | Writes the service files for this system (`voice-line install-service`); on a yes, starts the line and its WebRTC leg and waits up to 60 s for the line to answer. | starting the services |
| `selftest` | On a yes: a throwaway Claude Code session in an empty temporary folder, never saved, on the cheapest model (haiku). One message goes in queued and one steered (`priority: "now"`), and each is confirmed by the CLI taking it in. Your own sessions are never touched. | runs `claude` |

After the steps, any setting that decides how the line works and is still missing from the file is written with its default,
so `voice-line doctor` has nothing to add.

### How each CLI takes a message

- **Claude Code**: through its inbox, into a session open in a terminal. A session that bypasses permission prompts would
  hold an unattested message for approval. The line attests its permission mode the way Claude Code's own sessions do
  (`handoff.attest`, on by default; `docs/cli-commands.md`), so this setting is normally unnecessary. If a session holds a
  message anyway, the talker tells you, and `voice-line doctor` lists the held messages. Claude Code has a setting that makes
  such sessions take every message without asking: `"crossSessionInbound": "accept"` in `~/.claude/settings.json`. Setup
  explains it and writes it only on an explicit yes (never with `--yes`). It merges the key into your existing settings and
  backs the file up first. It never overwrites the file, and it leaves a file it cannot parse alone.
- **Codex**: `codex queue` puts the message into a running session as its next turn; an older Codex without it is typed into
  its terminal (tmux).
- **OpenCode**: through its own server (the v1 API); with v2 the line types into its terminal (tmux).
- **Antigravity**: nothing takes a message from outside; the line types into its terminal when it runs in tmux.

## Scripted mode

An answers file (TOML or JSON, answers at the top level or under `[answers]`) answers the questions; any question it leaves
out takes its default. `--yes` takes every default. In both, every step that changes something outside the configuration
file or runs a program is skipped unless the answers file says yes to it. `--yes` alone never installs, downloads, starts,
or edits Claude Code's settings.

```toml
[answers]
name = "Sam"
orchestra = true
clis = ["claude", "codex"]
provider = "claude"
model = "sonnet"
two_recognisers = true
fetch_models = true          # downloads (licences shown)
reach = "tailscale"          # local | tailscale | lan | relay
relay_url = "https://line.example.org"   # for reach = "relay"
tailscale_serve = false
keychain = false
sound_set = "warm"           # retro | minimal | warm
sound_states = true          # interactive: ask a sound per state (the set covers them all otherwise); a sound.* answer implies it
"sound.held" = "builtin:error-drop"   # also sound.hearing, .tool, .tool_end, .thinking, .sent, .finished, .needs_you, .error; "set" = the set's, "" = none
start_service = false
self_test = false
claude_accept_inbound = false
install = []                 # e.g. ["codex"]
```

## Doctor

`voice-line doctor` is read-only unless `--fix` is given. It checks:

- the configuration file: settings the line does not know (a typo, or one from a newer version), and settings that decide how
  the line works but are missing (`orchestra.on`, `session.provider`, `copy.model`, `line.caller_name`, `handoff.attest`).
  A file written for an older version is still loaded with defaults for what it lacks. `check-config` and the line's own
  log name them, and `doctor --fix` or `setup` adds them after a backup;
- whether orchestra mode is on;
- the working or hand-off session: whether `session.id` or `session.pick` resolves, whether its record is on this machine,
  and whether a fixed `session.id` looks stale (a newer session in the same folder);
- messages that session has held for approval in the last 24 hours;
- the CLIs (the talker's own CLI missing is a failure) and the talker's model;
- the services (launchd or systemd) and whether the page answers;
- the speech models;
- the page key (present, and not readable by others).

It exits with status 1 when a check fails. It never prints a secret.
