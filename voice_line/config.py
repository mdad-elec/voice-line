"""The one place that reads configuration.

Every setting of the line and the WebRTC leg is declared in SCHEMA below, with its default, unit and meaning. A setting
comes from, in order of precedence:

    1. an environment variable VOICE_LINE_<SECTION>_<KEY> (for example VOICE_LINE_LINE_PORT=8830);
    2. the configuration file: --config PATH, else the file named by VOICE_LINE_CONFIG, else voice-line.toml at the
       root of the checkout (beside pyproject.toml);
    3. the default in SCHEMA.

Unknown sections, keys and VOICE_LINE_* variables are refused with the name given. A value of the wrong type is refused
with its name. The commands load the configuration once at start (`load`); modules read it with `settings()`. Imported
without a command (tests, tools), `settings()` is the defaults plus the VOICE_LINE_* variables: no file is read.

Relative paths in the file are taken relative to the file's folder; `~` is the home folder.

The secrets (the page key, the TURN secret) are never required inline: each is given as a file path or as a command
that prints it."""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import subprocess
import sys
import tomllib
import types

PACKAGE = pathlib.Path(__file__).resolve().parent
ROOT = PACKAGE.parent
ROOT_FILE = ROOT / "voice-line.toml"
ENV_FILE = "VOICE_LINE_CONFIG"
ENV_PREFIX = "VOICE_LINE_"
ENV_IGNORED = frozenset({ENV_FILE, "VOICE_LINE_REAL_STORES"})  # non-setting VOICE_LINE_* variables (config path, test opt-in)
BUILTIN = "builtin:"                # the start of a value naming a sound packaged with the line, e.g. builtin:tool-blip
EX_CONFIG = 78                      # the exit status of a start refused for its configuration (the units do not restart on it)


@dataclasses.dataclass(frozen=True)
class Setting:
    default: object
    kind: str                       # str | int | float | bool | path | list | json | one of "a|b|c"
    unit: str
    help: str
    secret: bool = False            # masked by check-config
    required: bool = False          # (checked where it is used: the line's start; see server.py)


S = Setting
# (section, its one-line title, its settings). The order here is the order of voice-line.example.toml.
SCHEMA = [
    ("line", "The line: its port, its state and the page key", {
        "port": S(8820, "int", "", "Loopback port the line listens on."),
        "state_dir": S("~/.local/state/voice-line", "path", "", "Folder of the voice thread and the call records "
                       "(created with mode 0700)."),
        "key_file": S("~/.config/voice-line/key", "path", "", "File holding the page key (one line). Read on every "
                      "request, never logged. The WebRTC leg uses the same key. Make one with: voice-line make-key."),
        "key_command": S("", "str", "", "A command that prints the page key, run once at start. Used instead of "
                         "key_file when set.", True),
        "path": S("/voice/", "urlpath", "", "The line also answers under this path, and the call page opened from the "
                  "WebRTC leg reaches the line here. Your HTTPS front end forwards it to the line."),
        "label": S("Voice line W", "str", "", "The product label at the top of the call page."),
        "caller_name": S("", "str", "", "Your name as the talker should address you on a call (`voice-line setup` asks "
                         "for it). Empty: the talker says \"the caller\" and uses no name."),
        "title": S("", "str", "", "Shown at the top of the call page, beside the label, when the working session has no "
                   "name of its own. Empty: the CLI's name (Claude Code, Codex)."),
        "no_audio": S(False, "bool", "", "Protocol only: no speech model is loaded, so the line can neither hear nor "
                      "speak (protocol checks and tests)."),
        "heartbeat_s": S(10.0, "float", "s", "A call page that stops answering loses the call within this long."),
    }),
    ("session", "The working session: the coding-agent session the line copies on each call", {
        "provider": S("", "claude|codex|agy", "", "Which CLI the talker (or working session) runs in: claude (Claude Code), "
                      "codex (Codex CLI), or agy (Antigravity). Required.", required=True),
        "id": S("", "str", "", "The working session's id: a fixed id. Required unless session.pick finds it (when both are "
                "set, this fixed id is used).", True, True),
        "pick": S("", "|latest", "", "Claude Code: find the working session instead of naming it, when session.id is "
                  "empty. latest: the session whose record was written to last, among those in session.pick_folder that "
                  "hold session.pick_contains. Looked up when the line starts and again at the start of every call, so a "
                  "program that starts a new session under a new id (a gateway restarting its own) is followed."),
        "pick_folder": S("", "path", "", "session.pick: the folder the session works in (its cwd). Empty: any folder."),
        "pick_contains": S("", "str", "", "session.pick: a text the session's record holds near its start (its first "
                           "512 KB), such as a marker its wrapper puts in the session's first prompt. Empty: any record."),
        "working_dir": S("", "path", "", "Codex only: the folder the copy runs in (the working session's folder). "
                         "Empty: the line's own working folder."),
        "poll_s": S(0.2, "float", "s", "How often the working session's presence and record are read."),
    }),
    ("copy", "The copy: the fork of the working session that answers the caller", {
        "model": S("", "str", "", "The model the copy answers on. A fast model suits a phone call. `claude --help` "
                   "(under --model), `codex debug models`, and `agy models` list the names your CLI accepts. Required.", required=True),
        "prompt_file": S("", "path", "", "The copy's phone instructions. Empty: the packaged "
                         "voice_line/prompts/phone.md."),
        "silent_turn_s": S(180.0, "float", "s", "A turn of the copy whose process puts out nothing at all for this long has "
                           "hung: it is ended as one that died."),
        "turn_end_wait_s": S(5.0, "float", "s", "Codex: the longest the caller's next words wait for the turn before to be told "
                             "ended."),
        "saved_check_s": S(2.0, "float", "s", "Codex: the longest a retry waits to read whether the copy's saved session "
                           "already holds the caller's words; past it, they are sent again."),
        "update_settle_s": S(1.0, "float", "s", "Entries of the working session's record that arrive within this of "
                             "each other go to the copy as one update."),
        "fallback": S([], "list", "", "Orchestrator mode: talkers to switch to, in order, when the talker's provider says its "
                      "usage limit is reached, each \"provider:model\" (provider claude, codex or agy), for example "
                      "[\"codex:gpt-6.2-sol\", \"agy:gemini-4-neon-medium\"]. The switch happens in the call: the next talker takes the call over with "
                      "what was said so far. Empty: no switch, the limit is said on the call."),
        "fallback_hold_s": S(3600.0, "float", "s", "After a usage limit, calls start on the fallback talker for this long, "
                             "then try the first talker again."),
    }),
    ("orchestra", "The talker as orchestrator of the coding-CLI sessions on this machine (docs/orchestrator.md)", {
        "on": S(False, "bool", "", "The talker starts fresh on each call, seeded with how the CLIs work and an index of "
                "their sessions, and runs them with its tools. session.id is then not used; session.provider is the CLI "
                "the talker itself runs on and copy.model its model."),
        "clis": S(["claude", "codex", "opencode", "agy", "gemini"], "list", "", "The CLIs whose sessions the talker sees and runs."),
        "default_cli": S("", "|claude|codex|opencode|agy|gemini", "", "Default coding CLI when spinning up new worker "
                         "sessions (start_session) if the caller does not name one. Empty: uses the last UI selection "
                         "or the first installed CLI in orchestra.clis."),
        "default_model": S("", "str", "", "Default model for new worker sessions (start_session) when the caller does "
                           "not name one. Empty: use the worker CLI's own default model."),
        "default_effort": S("", "str", "", "Default reasoning effort for new worker sessions (start_session) when the "
                            "caller does not name one (e.g. low, medium, high, xhigh, max). Empty: use the worker "
                            "CLI's own default effort."),
        "index_tokens": S(2500, "int", "tokens", "The session index's budget in the talker's seed (counted as characters "
                          "/ 4)."),
        "recent_days": S(7.0, "float", "days", "Sessions active within this many days come first in the index; older "
                         "ones fill what is left of its budget."),
        "read_turns": S(6, "int", "", "Exchanges read_session gives by default."),
        "active_tokens": S(2500, "int", "tokens", "For a session running now or active in the last 30 minutes: how much "
                           "of its current and recent turns, in full (tool calls with short results, background work), "
                           "its digest carries; read_session reads such a session in full by default."),
        "digest_tokens": S(8000, "int", "tokens", "The budget of the seed's digests: what each active or recent session "
                           "did since the previous call, from its own transcript."),
        "digest_hours": S(24.0, "float", "h", "Sessions active within this many hours get a digest (and the digest "
                          "never reaches further back than this)."),
        "watch_s": S(20.0, "float", "s", "During a call, the active sessions are read again this often; what changed "
                     "reaches the talker between turns."),
        "session_tools": S(False, "bool", "", "Under the orb (and as tool sounds): also the tool calls of the sessions "
                           "the talker sent work to on the call. Off: only the call's own tool calls (the talker's)."),
        "show_sessions": S(True, "bool", "", "Open a terminal window for each session the talker runs, showing live what "
                            "it was asked, its tool calls, what it writes and when it waits for an OK (macOS: Terminal, which asks "
                            "once to let the line control it). On by default; off: no windows. The sessions run headless "
                            "either way; the windows only show them, and closing one changes nothing."),
        "watch_folders": S([], "list", "", "Folders where finished work lands outside the sessions (review replies, "
                           "reports): a new or changed .md/.txt/.json/.html file there is told on the call at once, as a result, "
                           "and at the next pick-up. Codex runs started outside the sessions are watched too (when Codex is "
                           "installed): their end, and their answer file."),
        "session_quiet_s": S(900.0, "float", "s", "A turn of a session the talker runs that puts out nothing at all for this "
                             "long has hung and is ended. Long, because one slow command (a build, a test run, a remote check) "
                             "can be silent for minutes; the talker's own bound is copy.silent_turn_s."),
        "windows": S("real", "real|log|off", "", "How a session the talker runs or shows appears on the screen. real: its "
                     "CLI's own interactive screen, resumed, in a Terminal window (inside tmux, so the line can type, press "
                     "keys and read it; the caller types there too); a headless turn that is running hands over to it when "
                     "it ends. log: a read-only window that follows its transcript. off: no windows. real needs tmux; "
                     "without it, log is used."),
        "window_wait_s": S(20.0, "float", "s", "A session's real window must hold the session within this long, else it "
                           "runs without one."),
        "desk_idle_close_min": S(15.0, "float", "min", "Automatically close finished idle managed session Terminal "
                                 "windows after this many minutes without activity (0: keep open until closed manually; "
                                 "dead [Process completed] windows are always reaped automatically)."),
        "adopt_runs": S(True, "bool", "", "Headless runs survive a restart of the line: their output goes to a file "
                        "(not a pipe), a registry lists them, and the restarted line picks each one back up (follows it to "
                        "its end, tells the call, queues messages for its next turn). Off: a restart stops them."),
        "cards": S(True, "bool", "", "A live state card per active session (goal, last verdict and when, what it does "
                   "now, what waits on the caller, the last message it sent him, its last write), rewritten after every "
                   "turn of every session by the watcher, every card line with its time; older verdicts are marked "
                   "superseded. The talker reads them with read_cards."),
        "cards_every_s": S(10.0, "float", "s", "Between calls, the cards are brought up to date this often (during a call, "
                           "every orchestra.watch_s)."),
        "seed": S("cards", "cards|digests", "", "What the talker's pick-up seed carries about the sessions: cards (the "
                  "live state cards, short and current) or digests (the older, longer summaries since the last call)."),
        "verify": S(True, "bool", "", "Verify-before-speak, in code: before each of the caller's turns goes to the talker, "
                    "every session the call has touched whose transcript was written after the talker last read it is "
                    "named in a note (when it changed, when the talker last read it), so it reads again before stating "
                    "that session's state."),
        "memory": S(True, "bool", "", "The talker's working memory for the call: what it read of which session and up to "
                    "when (kept by the line), and notes it keeps itself (remember / recall tools). Cleared at each call."),
        "openclaw_db": S("", "path", "", "The OpenClaw agent database (openclaw-agent.sqlite): search_sessions also "
                         "searches its transcripts (Telegram and other channel conversations, cron runs). Empty: not "
                         "searched."),
        "prompt_file": S("", "path", "", "The talker's instructions in this mode. Empty: the packaged prompts/orchestra.md; a "
                         "bare name (orchestra-v2.md) is one of the packaged prompts; else a path."),
        "bash": S(True, "bool", "", "Let the talker run quick local shell commands itself (--help, git status, tmux ls) "
                  "instead of refusing with Bash disabled."),
        "browser": S(True, "bool", "", "Give the Antigravity talker live desktop Chrome access via Chrome DevTools MCP "
                     "(chrome-devtools-mcp --autoConnect; requires Chrome 144+ with remote debugging enabled)."),
    }),
    ("limits", "Sizes and times the talker's tools and the seed work with (none of them is fixed in the code)", {
        "text_cut": S(600, "int", "chars", "A session's message in an update is cut here (the rest: read_session)."),
        "read_max_chars": S(16000, "int", "chars", "A read_session page (several turns) stops at this many characters. "
                            "0: no limit. One read can ask for more with chars=."),
        "result_cut": S(300, "int", "chars", "A tool result in a read_session page is cut here (one turn whole: "
                        "limits.turn_cut; chars=0 on a read: nothing is cut)."),
        "turn_cut": S(4000, "int", "chars", "A tool result in one whole turn (read_session at=) is cut here."),
        "read_turns_active": S(12, "int", "", "Exchanges read_session gives by default for an active session."),
        "active_s": S(1800.0, "float", "s", "A session written to within this is active (read deep, digest deep)."),
        "stall_s": S(900.0, "float", "s", "A turn quiet this long without an end has stopped unfinished."),
        "digest_lines": S(8, "int", "", "A session's newest consequential lines in its digest."),
        "card_items": S(6, "int", "", "Recent consequential lines on a state card."),
        "index_read_limit": S(400, "int", "", "Per CLI, the newest sessions whose files are read for the index."),
        "search_tail_mb": S(6.0, "float", "MB", "search_sessions reads this much of the end of each transcript. 0: all."),
        "search_excerpt": S(700, "int", "chars", "The length of each search hit's excerpt."),
        "search_per_session": S(2, "int", "", "At most this many hits per session (so one busy session does not hide "
                                "the rest). 0: no limit."),
        "search_max": S(25, "int", "", "The most hits one search returns."),
        "search_since": S("2d", "str", "", "How far back search_sessions looks by default (6h, 2d, 7d…)."),
        "freshness_per_session": S(3, "int", "", "The freshness check's newer findings per session."),
    }),
    ("handoff", "The hand-off: how what the line passes on reaches the working session, and the watch over it "
                "(docs/handoff.md)", {
        "driver": S("", "auto|inbox|headless|command", "", "inbox: the session's own inbox (Claude Code) or `codex queue`. "
                    "headless: the session's own CLI resumes the session itself, one turn per hand-off, in its folder. "
                    "command: handoff.command gets the text on its stdin. auto: command when set, else the inbox while a live "
                    "process holds the session, else headless. Empty: the platform's own (inbox; headless on Windows, where "
                    "the line has no inbox transport)."),
        "command": S("", "str", "", "The command the hand-off text is piped to (driver command), split as this system's "
                     "shell splits it; the session id is in $HANDOFF_SESSION_ID. Its exit status is its word. Give programs "
                     "by full path: a service's PATH is short.", True),
        "program": S("", "str", "", "The CLI the headless driver starts, as a command line. Empty: claude or codex (as "
                     "session.provider) found on PATH."),
        "args": S("", "str", "", "Extra arguments for the headless resume (for example a permission mode). Arguments that "
                  "would resume another session or a copy are refused."),
        "watch_s": S(0.0, "float", "s", "A hand-off with no turn started on it within this long, or whose turn had a tool call "
                     "refused, is told in the call as not gone through (0: no watch)."),
        "attest": S(True, "bool", "", "Claude Code's inbox: the line's messages carry Claude Code's own attestation of a "
                    "permission mode, the class of the session's last recorded mode, so a session that bypasses permission "
                    "prompts takes them instead of holding them for approval in its terminal (docs/cli-commands.md). "
                    "false: sent as they are; such a session holds them, and the line tells the caller so."),
        "hold_s": S(600.0, "float", "s", "Headless: a session another process holds gets the hand-off through that process "
                    "(Claude Code: its inbox) at once; only when that process takes nothing from outside does the hand-off "
                    "wait this long for it to let go (two writers would split its record)."),
    }),
    ("approvals", "Approvals on a call: the caller says yes to something waiting on them on their platform (docs/approvals.md)", {
        "url": S("", "str", "", "The platform's origin (https://host), Empty: approvals are off."),
        "token_file": S("", "path", "", "File holding YOUR OWN bearer for the platform (your own device sign-in, one line). "
                        "Read when needed, sent only to url, never logged. Never put anyone else's here.", True),
        "token_command": S("", "str", "", "A command that prints your own bearer, used instead of token_file when set.", True),
        "thread": S("", "str", "", "The id of one of your own threads on the platform (e.g. your Personal agent chat): each "
                    "call is recorded there as yours, so a spoken yes counts. Empty: approvals are off."),
        "poll_s": S(30.0, "float", "s", "During a call, how often what waits on you is read again (newly waiting items are told "
                    "to the talker). 0: only at pick-up."),
    }),
    ("models", "Speech models: where `voice-line fetch-models` puts them and the line loads them", {
        "hf_home": S("~/.local/share/voice-line/models/hf", "path", "", "The Hugging Face home holding Moonshine and "
                     "Pocket TTS (its hub/ cache). Set as HF_HOME for the line's process."),
        "parakeet_dir": S("~/.local/share/voice-line/models/parakeet-v2", "path", "", "Folder of the Parakeet ONNX "
                          "model (the second recogniser). Missing: the line hears with one recogniser."),
        "offline": S(True, "bool", "", "Never reach the model hub at run time (sets HF_HUB_OFFLINE and "
                     "TRANSFORMERS_OFFLINE). Fetch the models first."),
    }),
    ("speaker", "Speaker verification: answer only enrolled voices (a video or TV in the room is not taken)", {
        "on": S(False, "bool", "", "Check each caller turn against the enrolled voices (voice-line voice enroll) and do not "
                "take a turn that matches none. Until a voice is enrolled every turn is taken and the longer ones are kept "
                "to enrol from."),
        "model": S("~/.local/share/voice-line/models/speaker/voxceleb_resnet34_LM.onnx", "path", "", "The voice-print "
                   "model (WeSpeaker ResNet34-LM, CC-BY-4.0; voice-line fetch-models gets it when speaker.on)."),
        "voices_dir": S("~/.config/voice-line/voices", "path", "", "The enrolled voices, one NAME.npy each."),
        "threshold": S(0.5, "float", "", "A turn is taken when its voice print's cosine similarity with an enrolled voice "
                       "reaches this (same speaker on test speech: 0.83-0.89; different speakers: at most 0.55). Each check "
                       "logs its score, to tune it."),
        "min_s": S(1.0, "float", "s", "Turns shorter than this are taken unchecked (a print of under a second is not "
                   "reliable, and a missed \"stop\" costs more than a stray word)."),
        "collect": S(20, "int", "turns", "Until a voice is enrolled, the newest this many turns of 1.5 s or more are kept "
                     "for enrolment (under the line's state folder, voices-collect/)."),
    }),
    ("speech", "The line's voice", {
        "voice": S("alba", "str", "", "The Pocket TTS voice. alba is CC-BY-4.0; see THIRD_PARTY.md before choosing "
                   "another (some voices are non-commercial)."),
        "threads": S(1, "int", "threads", "CPU threads for the speaking voice. More threads spin more than they help on this "
                     "model: measured 2026-12-05, a reply made at the same speed with 1 thread as with 4, for a fifth of the "
                     "CPU."),
        "max_pause_s": S(0.24, "float", "s", "Longest pause inside one spoken reply."),
        "eos_frames": S(2, "int", "frames", "Frames generated after the voice model's end-of-speech mark."),
        "duck_db": S(0.0, "float", "dB", "Lower the voice by this much while the caller may be speaking (0: never; "
                     "negative values lower it)."),
        "temp": S(0.3, "float", "", "Pocket TTS sampling temperature (0.3 is Pocket's calm default; 0.5-0.65 gives livelier, "
                  "more expressive intonation)."),
        "sampler_decode_steps": S(1, "int", "steps", "Pocket TTS flow-matching decode steps (1 is fastest; 2 adds richer "
                                  "voice texture at slightly higher CPU cost)."),
    }),
    ("hearing_sound", "The hearing sound: one short sound when the caller's words have ended and are being read", {
        "on": S(True, "bool", "", "Play it: once per turn of the caller's, when the caller's voice has ended and the caller's words are being read "
                "(before the line has them), if the line is quiet by then. Never over the line's voice or the caller's."),
        "file": S("builtin:hearing-tick", "path", "", "The sound: a sound file (any format ffmpeg reads, up to 30 s), decoded at "
                  "start on this machine. builtin:<name> is a sound packaged with the line (docs/sounds.md). "
                  "Empty: a generated soft tick. A missing or unreadable file stops the start."),
        "pitch_semitones": S(0.0, "float", "semitones", "Played this much higher (lower when negative), as a tape "
                             "played faster (slower): pitch and speed change together, so lower is also longer."),
        "level_db": S(-17.0, "float", "dBFS", "Its loudness: the sound's peak is set to this (0 is full scale). A level "
                      "at which the line's voice detector would take it for speech stops the start."),
    }),
    ("tool_sound", "The tool-call sound: one sound for each tool call the working session starts", {
        "on": S(True, "bool", "", "Play it: once for each tool call of the working session, when it starts (it does not "
                "repeat while the call runs). Calls that start together never stack: their sounds play one after another, "
                "at most max_queued waiting, the rest skipped. Never over the line's voice or the caller's. On every call: the "
                "WebRTC leg or the page plays it."),
        "file": S("builtin:tool-blip", "path", "", "The sound: a sound file (any format ffmpeg reads, up to 30 s), decoded at "
                  "start on this machine. builtin:<name> is a sound packaged with the line (docs/sounds.md). "
                  "Empty: a generated soft tick. A missing or unreadable file stops the start."),
        "pitch_semitones": S(0.0, "float", "semitones", "Played this much higher (lower when negative), as a tape "
                             "played faster (slower): pitch and speed change together, so lower is also longer."),
        "level_db": S(-17.0, "float", "dBFS", "Its loudness: the sound's peak is set to this (0 is full scale). A level "
                      "at which the line's voice detector would take it for speech stops the start."),
        "max_queued": S(3, "int", "sounds", "Tool calls that start while a sound is playing wait for it, at most this many; "
                        "further ones are skipped. A waiting sound not played within 2 s is dropped."),
        "end_file": S("builtin:tool-end-chirp", "path", "", "A second sound, played once when the tool calls have all finished "
                      "after running at least end_after_s (builtin:<name> as for file). Empty: none."),
        "end_level_db": S(-20.0, "float", "dBFS", "The peak of the end_file sound."),
        "end_after_s": S(4.0, "float", "s", "The end_file sound plays only when the tool calls ran at least this long "
                         "(short calls give their start sound only)."),
    }),
    ("thinking_sound", "The thinking sound: heard while the line works and no tool call is running, changing as it goes on", {
        "on": S(True, "bool", "", "Play it: once when the copy or the working session starts working with no tool call "
                "running (or when no working sound has started for every_s), and again every every_s while that goes on. "
                "Never over the line's voice or the caller's; never together with another working sound."),
        "file": S("builtin:thinking-boop", "path", "", "The sound: a sound file (any format ffmpeg reads, up to 30 s), decoded at "
                  "start on this machine. builtin:<name> is a sound packaged with the line (docs/sounds.md). "
                  "Empty: a generated soft tick. A missing or unreadable file stops the start."),
        "pitch_semitones": S(0.0, "float", "semitones", "Played this much higher (lower when negative), as a tape "
                             "played faster (slower): pitch and speed change together, so lower is also longer."),
        "level_db": S(-20.0, "float", "dBFS", "Its loudness: the sound's peak is set to this (0 is full scale). A level "
                      "at which the line's voice detector would take it for speech stops the start."),
        "every_s": S(5.0, "float", "s", "While the thinking goes on, the sound starts again this long after the last "
                     "tool-call or thinking sound began."),
        "steps": S([{"after_s": 8.0, "file": "builtin:thinking-bubble"}, {"after_s": 20.0, "file": "builtin:thinking-arpeggio"}],
                   "json", "", "The sound evolving over a long piece of work: further sounds, each from a time after the "
                   "work began, for example [{after_s = 8.0, file = \"b.ogg\"}, {after_s = 20.0, file = \"c.ogg\", "
                   "level_db = -20.0}]. Each step has after_s and file (builtin:<name> as for file), and may have level_db "
                   "(default: this section's) and pitch_semitones (default 0). Before the first step: file. At most 8 steps; "
                   "[] for none."),
    }),
    ("sounds", "The sound set: one look for every sound the line makes (docs/sounds.md)", {
        "set": S("retro", "retro|minimal|warm", "", "The packaged set every state's sound comes from: retro (8-bit, the "
                 "original sounds), minimal (pure sine tones, short and quiet) or warm (soft mallet tones). A state's own "
                 "setting (hearing_sound.file, tool_sound.file, ..., event_sound.sent, ...) overrides the set. "
                 "`voice-line sounds` lists and plays them."),
    }),
    ("event_sound", "The event sounds: one short sound when something happens to the work, played once, never over a voice", {
        "on": S(True, "bool", "", "Play them (on a call only; what happens between calls is told at the next pick-up, "
                "without a sound)."),
        "states": S(["sent", "finished", "needs_you", "held", "error"], "list", "", "The events that have a sound: sent "
                    "(a message of mine went into a session), finished (a session finished its turn), needs_you (a "
                    "message has not gone in and waits for you), held (a session holds a message for approval), error "
                    "(a message did not go through, or a session's turn failed)."),
        "sent": S("", "path", "", "The sent sound: a sound file or builtin:<name>. Empty: the set's (sounds.set)."),
        "sent_level_db": S(-22.0, "float", "dBFS", "Its peak."),
        "finished": S("", "path", "", "The finished sound (empty: the set's)."),
        "finished_level_db": S(-20.0, "float", "dBFS", "Its peak."),
        "needs_you": S("", "path", "", "The needs-you sound (empty: the set's)."),
        "needs_you_level_db": S(-18.0, "float", "dBFS", "Its peak."),
        "held": S("", "path", "", "The held sound (empty: the set's)."),
        "held_level_db": S(-19.0, "float", "dBFS", "Its peak."),
        "error": S("", "path", "", "The error sound (empty: the set's)."),
        "error_level_db": S(-18.0, "float", "dBFS", "Its peak."),
    }),
    ("hearing", "Hearing the caller: recognisers, and when the caller's turn starts and ends", {
        "engine": S("parakeet", "parakeet|moonshine|whisper", "", "Speech recogniser mode. parakeet (default) runs Parakeet TDT 0.6B "
                    "alone (no weak second listener, less RAM, less CPU contention); moonshine or whisper adds a second ear "
                    "beside Parakeet (whisper needs the whisper extra, faster-whisper)."),
        "moonshine_size": S("base", "base|tiny", "", "Moonshine model size, with engine = moonshine. fetch-models fetches base only."),
        "moonshine_threads": S(6, "int", "threads", "CPU threads for Moonshine, with engine = moonshine."),
        "whisper_model": S("small.en", "str", "", "Whisper model name, with engine = whisper."),
        "whisper_threads": S(6, "int", "threads", "CPU threads for Whisper, with engine = whisper."),
        "parakeet_threads": S(3, "int", "threads", "CPU threads for the primary recogniser (Parakeet)."),
        "partial_threads": S(2, "int", "threads", "CPU threads for the live-partial Moonshine instance when engine != parakeet. "
                             "With engine = parakeet, live partials reuse Parakeet directly and no Moonshine model is loaded."),
        "partial_every_s": S(0.25, "float", "s", "How often the page gets a reading of the caller's open turn (0: never)."),
        "vocab_file": S("", "path", "", "Small editable vocabulary hints file maintained by the line (one term per line, or "
                        "'heard => canonical' alias fixes). Empty uses vocab.txt beside the configuration file "
                        "(or ~/.config/voice-line/vocab.txt). Hot-reloaded automatically."),
        "vad_on": S(0.5, "float", "probability", "Voice activity that opens the caller's turn."),
        "vad_on_voice": S(0.8, "float", "probability", "The same while the line's voice is playing."),
        "start_s": S(0.2, "float", "s", "Voice needed before the caller's turn opens."),
        "far_margin_db": S(12.0, "float", "dB", "A turn this much quieter than the caller's own voice (the median of the "
                           "turns the line took from the caller, once it has three) is a distant sound: a voice across the "
                           "room, a television, people nearby. It is not read, not shown and not answered. 0 turns it off."),
        "pause_s": S(0.5, "float", "s", "Silence before the end-of-turn model is first asked."),
        "hold_s": S(1.0, "float", "s", "Silence at which the end-of-turn model is asked again."),
        "fast_prob": S(0.95, "float", "probability", "End-of-turn probability at which a short sound ends at the first "
                       "ask."),
        "early_end_s": S(0.2, "float", "s", "Silence at which the end-of-turn model is first asked whether the caller's turn may end "
                         "before pause_s (0: never). It is asked again every early_end_every_s until pause_s. The model runs "
                         "on this machine (Smart Turn v3.2, in the pipecat-ai package); no audio leaves it."),
        "early_end_every_s": S(0.0, "float", "s", "How often the end-of-turn model is asked again between early_end_s and "
                               "pause_s (0: asked once, at early_end_s). Each ask holds the hearing for its run (tens of ms)."),
        "early_end_prob": S(0.97, "float", "probability", "End-of-turn probability at which the caller's turn ends at an early ask. "
                            "Under it, the turn waits for the asks and the silence that end it today (pause_s, max_pause_s). "
                            "Never asked for a sound over the line's voice that the gate has not confirmed as the caller's."),
        "early_end_max_voice_s": S(4.0, "float", "s", "The early end is asked only while the caller's turn holds at most this much "
                                   "voice in the caller's stretch of talk (turns following each other with gaps under "
                                   "floor.long_turn_quiet_s). Inside a longer answer the model is sure at each sentence's end "
                                   "(measured on test audio, 2026-12-03)."),
        "early_read_s": S(0.15, "float", "s", "Silence at which both recognisers start reading the caller's turn so far, before the "
                          "turn has ended (0: only at its end). If the caller goes on, that reading is dropped; if the turn ends with "
                          "no voice after it, it is the turn's reading. What is admitted is judged as before, at the end."),
        "early_read_segment_s": S(0.0, "float", "s", "A long turn: an early reading of at least this much of the caller's turn that "
                                  "reads cleanly is kept when the caller goes on, and only the rest is read at the end; any doubt "
                                  "in a part reads the whole turn again (0: never sliced mid-turn, preserves full context)."),
        "early_read_tail_vad": S(0.3, "float", "probability", "An early reading is used at the end only if no window after it "
                                 "reached this voice activity (a soft word under the turn's voice threshold is read)."),
        "max_pause_s": S(0.6, "float", "s", "Silence that ends the caller's turn whatever the end-of-turn model says."),
        "long_max_pause_s": S(0.6, "float", "s", "The same for a turn with 4 s of voice or more."),
        "soft_turn_s": S(20.0, "float", "s", "Past this, a long turn is split at the caller's next pause."),
        "split_pause_s": S(0.25, "float", "s", "The pause a long turn is split at."),
        "max_turn_s": S(28.0, "float", "s", "A turn is cut here whatever the caller does (Moonshine reads at most 30 s)."),
        "min_logprob": S(-0.6, "float", "log-probability", "Mean token log-probability under which a reading of three "
                         "words or more is unsure."),
        "min_logprob_short": S(-1.2, "float", "log-probability", "The same for a reading of one or two words."),
        "max_low_share": S(0.25, "float", "share", "Share of low-confidence tokens that makes a reading unsure."),
        "max_no_speech": S(0.6, "float", "probability", "Whisper only: no-speech probability over which a segment is "
                           "dropped."),
        "min_word_prob": S(0.35, "float", "probability", "Word probability under which a word counts as low-confidence."),
    }),
    ("gate", "Telling the caller's voice from the line's own echo while the line speaks", {
        "vad": S(0.6, "float", "probability", "Voice activity that counts for the gate."),
        "wins": S(3, "int", "windows", "Windows (32 ms each) of voice before the gate reacts."),
        "confirm_wins": S(10, "int", "windows", "Windows of voice in all before the gate confirms the caller."),
        "release_wins": S(6, "int", "windows", "Windows with no caller before the gate releases."),
        "duck_max_wins": S(28, "int", "windows", "Windows the gate may stay open without confirmation."),
        "lag_wins": S(10, "int", "windows", "Windows the line's own voice may take to reach the microphone."),
        "k_raw_db": S(6.0, "float", "dB", "Level over the echo estimate on the raw microphone that counts as the caller."),
        "k_can_db": S(10.0, "float", "dB", "The same after the echo canceller."),
        "onset_s": S(2.0, "float", "s", "After the line's voice starts, a loud burst this soon is taken as echo."),
        "onset_excess_db": S(26.0, "float", "dB", "Level over the echo estimate a burst at onset needs to count as the "
                             "caller."),
        "clean_db": S(-25.0, "float", "dB", "Echo path at or under this level: the recognisers take the raw microphone."),
        "min_samples": S(12, "int", "windows", "Measurements needed before the echo estimate is trusted."),
        "steady_prior": S(True, "bool", "", "Start each call from the steady echo estimate."),
        "raw_pct": S(90.0, "float", "percentile", "Percentile of the echo estimate used on the raw microphone."),
        "can_pct": S(100.0, "float", "percentile", "Percentile of the echo estimate used after the canceller."),
        "coherent": S(0.65, "float", "coherence", "Microphone sound at least this coherent with the line's own waveform "
                      "is the line's own."),
        "resid_db": S(10.0, "float", "dB", "A window the echo canceller removed more than this of is the line's own "
                      "(0: off)."),
        "continuation_s": S(3.0, "float", "s", "The caller's voice coming back within this of the caller's last voice, while the line's reply "
                            "is in its onset (onset_s), is judged against the echo as measured in the steady part, not with "
                            "onset_excess_db: the second half of the caller's sentence after a pause is the caller's, not a burst of the line's "
                            "own onset. The canceller and waveform tests still apply (0: off)."),
        "near_slow_wins": S(20, "int", "windows", "Windows of near-end signal alone before the voice pauses."),
    }),
    ("floor", "Turn-taking: when the line may start speaking", {
        "quiet_after_caller_s": S(0.3, "float", "s", "Nothing of the line's starts this soon after the caller's last "
                                  "voice. (Formerly floor.quiet_after_him_s, still accepted.)"),
        "long_turn_s": S(4.0, "float", "s", "A turn of the caller's this long may be a pause to think ..."),
        "long_turn_quiet_s": S(1.8, "float", "s", "... so after it the line waits this long after the caller's last voice. (1.8 s "
                               "since 2026-12-05: the reply is now made during this wait and starts when it is up; before, it "
                               "started about 0.3 s after 1.5 s.)"),
        "near_resume_s": S(0.5, "float", "s", "A voice paused for a sound resumes this long after it if no turn of the caller's "
                           "opened."),
        "continue_s": S(2.0, "float", "s", "The caller's voice starting this soon after the caller's words went to the copy goes in as "
                        "their continuation."),
    }),
    ("rtc", "The WebRTC leg: the call's audio between the browser and the line", {
        "mode": S("loopback", "loopback|live", "", "live: accept peers over the network (a real call). loopback: "
                  "peers on 127.0.0.1 only (tests)."),
        "port": S(8821, "int", "", "Loopback port the leg listens on. The leg reaches the line on line.port."),
        "ice_servers": S([], "json", "", 'Extra ICE servers, for example [{urls = ["stun:stun.example.org:3478"]}]. '
                         "Empty: host candidates only, enough on one LAN."),
        "turn_urls": S([], "list", "", "TURN URLs of your own TURN server (coturn with use-auth-secret)."),
        "turn_secret_file": S("", "path", "", "File holding the TURN shared secret, read once."),
        "turn_secret_command": S("", "str", "", "A command that prints the TURN shared secret, run once. Used "
                                 "instead of turn_secret_file when set.", True),
        "turn_ttl_s": S(21600, "int", "s", "Lifetime of each short-lived TURN credential."),
        "path": S("/rtc/", "urlpath", "", "The leg also serves the call page under this path. Your HTTPS front end "
                  "forwards it to the leg."),
        "connect_s": S(20.0, "float", "s", "A peer that has not connected this long after the answer ends the call."),
        "line_start_s": S(15.0, "float", "s", "The longest the leg waits for the line to accept a call."),
    }),
    ("logging", "Measurement lines in the log", {
        "mic_report_s": S(5.0, "float", "s", "One log line on what the microphone delivered, this often during a call."),
    }),
    ("capture", "The one-off echo recording tool (python -m voice_line.capture), not started by the units", {
        "dir": S("~/.local/state/voice-line/capture", "path", "", "Where the one take is kept."),
        "port": S(8830, "int", "", "Loopback port of the recording page."),
    }),
    ("test", "Test hooks. Leave unset in a real install", {
        "door_dir": S("", "path", "", "A folder that stands in for the working session (markers go to a file there)."),
        "talker_command": S("", "str", "", "With door_dir only: a command that stands in for the copy."),
        "rtc_jitter_ms": S(0.0, "float", "ms", "The leg delays its audio by up to this much."),
        "rtc_drop": S(0.0, "float", "share", "The leg drops this share of its audio packets."),
        "rtc_allow_origin": S("", "str", "", "Live mode only: an origin allowed to call the leg from a page served "
                              "elsewhere."),
    }),
]
del S
SECTIONS = {name: keys for name, _, keys in SCHEMA}

# Settings whose default decides how the line works: a file without them is told so when it is loaded (a line started on new
# code with an old file once ran with orchestra mode silently off). settings_file.py adds them (setup, doctor --fix).
DECISIVE = [("session", "provider"), ("copy", "model"), ("orchestra", "on"), ("line", "caller_name"),
            ("handoff", "attest")]


def lacking(values):
    """-> ["section.key"]: the DECISIVE settings a file's values do not hold."""
    return [f"{s}.{k}" for s, k in DECISIVE if k not in ((values or {}).get(s) or {})]


class ConfigError(Exception):
    """A configuration that cannot be used: one message naming the file, section and key."""


def env_name(section, key):
    return f"{ENV_PREFIX}{section.upper()}_{key.upper()}"


def _typed(where, setting, value, base):
    kind = setting.kind
    if kind == "bool":
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("1", "true", "yes", "on"):
                return True
            if low in ("0", "false", "no", "off", ""):
                return False
        if isinstance(value, bool):
            return value
        raise ConfigError(f"{where}: expected true or false, got {value!r}")
    if kind == "int":
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                pass
        elif isinstance(value, int) and not isinstance(value, bool):
            return value
        raise ConfigError(f"{where}: expected a whole number, got {value!r}")
    if kind == "float":
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                pass
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        raise ConfigError(f"{where}: expected a number, got {value!r}")
    if kind == "list":
        if isinstance(value, str):
            value = [x.strip() for x in value.split(",") if x.strip()]
        if isinstance(value, list) and all(isinstance(x, str) for x in value):
            return list(value)
        raise ConfigError(f"{where}: expected a list of strings, got {value!r}")
    if kind == "json":
        if isinstance(value, str):
            try:
                value = json.loads(value) if value.strip() else []
            except ValueError:
                raise ConfigError(f"{where}: expected a JSON list, got {value!r}") from None
        if isinstance(value, list) and all(isinstance(x, dict) for x in value):
            return value
        raise ConfigError(f"{where}: expected a list of tables, got {value!r}")
    if not isinstance(value, str):
        raise ConfigError(f"{where}: expected a string, got {value!r}")
    if "|" in kind:
        value = value.strip()
        if value and value not in kind.split("|"):
            raise ConfigError(f"{where}: expected one of {kind.replace('|', ', ')}, got {value!r}")
        return value
    if kind == "path":
        return _path(value, base)
    if kind == "urlpath":
        parts = [x for x in value.strip().split("/") if x]
        if not value.strip().startswith("/") or any(not all(c.isalnum() or c in "-_.~" for c in x) for x in parts):
            raise ConfigError(f"{where}: expected a path like /voice/, got {value!r}")
        return "/" + "".join(x + "/" for x in parts)
    return value


def _path(value, base):
    if not value:
        return ""
    if value.startswith(BUILTIN):       # a sound packaged with the line, not a place on disk (working_sound.packaged)
        return value
    p = pathlib.Path(value).expanduser()
    return str(p if p.is_absolute() else (base / p))


class Config(types.SimpleNamespace):
    """The effective configuration: config.<section>.<key>. `source` is the file read (None: defaults only); `deprecated`:
    one note per old setting name used (shown by check-config)."""


# Old setting names still accepted: (section, old key) -> new key. Using an old one adds a note to Config.deprecated;
# setting both the old and the new one is an error naming both.
ALIASES = {("floor", "quiet_after_him_s"): "quiet_after_caller_s"}


def _aliases(values, env, where):
    """-> (values, env) with every old name moved to its new one, and the notes."""
    notes, values = [], {sec: dict(keys) if isinstance(keys, dict) else keys for sec, keys in (values or {}).items()}
    env = dict(env)
    for (section, old), new in ALIASES.items():
        keys = values.get(section)
        if isinstance(keys, dict) and old in keys:
            if new in keys:
                raise ConfigError(f"{where}: both {section}.{old} (its old name) and {section}.{new} are set; keep "
                                  f"{section}.{new} only")
            keys[new] = keys.pop(old)
            notes.append(f"{where}: {section}.{old} is the old name of {section}.{new}; rename it")
        old_env, new_env = env_name(section, old), env_name(section, new)
        if old_env in env:
            if new_env in env:
                raise ConfigError(f"both {old_env} (its old name) and {new_env} are set; keep {new_env} only")
            env[new_env] = env.pop(old_env)
            notes.append(f"{old_env} is the old name of {new_env}; rename it")
    return values, env, notes


def build(values=None, *, env=None, source=None):
    """-> Config from a mapping like the file's ({section: {key: value}}) and the VOICE_LINE_* variables of `env`.
    Raises ConfigError on an unknown section, key or variable, or a value of the wrong type."""
    env = os.environ if env is None else env
    base = pathlib.Path(source).resolve().parent if source else pathlib.Path.cwd()
    where = f"{source}" if source else "the configuration"
    values, env, notes = _aliases(values or {}, env, where)
    for section, keys in values.items():
        if section not in SECTIONS:
            raise ConfigError(f"{where}: unknown section [{section}]")
        if not isinstance(keys, dict):
            raise ConfigError(f"{where}: [{section}] must be a table")
        for key in keys:
            if key not in SECTIONS[section]:
                raise ConfigError(f"{where}: unknown setting {section}.{key}")
    known = {env_name(s, k): (s, k) for s, keys in SECTIONS.items() for k in keys}
    for name in env:
        if name.startswith(ENV_PREFIX) and name not in ENV_IGNORED and name not in known:
            raise ConfigError(f"unknown environment variable {name} (the settings and their variables are listed in "
                              "voice-line.example.toml)")
    out, given, env_given = {}, set(), set()
    for section, keys in SECTIONS.items():
        sec = {}
        for key, setting in keys.items():
            if env_name(section, key) in env:
                value, at, b = env[env_name(section, key)], env_name(section, key), pathlib.Path.cwd()
                given.add((section, key))
                env_given.add((section, key))
            elif key in values.get(section, {}):
                value, at, b = values[section][key], f"{where}: {section}.{key}", base
                given.add((section, key))
            else:
                value, at, b = setting.default, f"default {section}.{key}", PACKAGE
                if setting.kind == "path":
                    value = _path(value, pathlib.Path.cwd()) if value else ""
                    sec[key] = value
                    continue
            sec[key] = _typed(at, setting, value, b)
        out[section] = types.SimpleNamespace(**sec)
    # given: the (section, key) set in the file or a variable (a sound set fills only the sounds not given)
    return Config(**out, source=str(source) if source else None, deprecated=notes, lacking=[], given=given, env_given=env_given)


def user_file():
    """The configuration file of an installed line (pip, pipx, uv): ~/.config/voice-line/voice-line.toml on every system."""
    return pathlib.Path.home() / ".config" / "voice-line" / "voice-line.toml"


def find(path=None, env=None):
    """-> the configuration file to read, or None: PATH, else $VOICE_LINE_CONFIG, else voice-line.toml at the root of a
    checkout, else the user's file (user_file)."""
    env = os.environ if env is None else env
    if path:
        return pathlib.Path(path)
    if env.get(ENV_FILE):
        return pathlib.Path(env[ENV_FILE])
    if ROOT_FILE.exists():
        return ROOT_FILE
    user = user_file()
    return user if user.exists() else None


def read(path=None, env=None):
    """-> Config from the file `find` names (or the defaults) and the environment. Raises ConfigError."""
    env = os.environ if env is None else env
    f = find(path, env)
    values = {}
    if f is not None:
        try:
            values = tomllib.loads(f.read_text())
        except OSError as e:
            raise ConfigError(f"cannot read the configuration file {f}: {e.strerror}") from None
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{f}: not valid TOML: {e}") from None
    cfg = build(values, env=env, source=f)
    cfg.lacking = lacking(values) if f is not None else []
    return cfg


_CURRENT = {"config": None}


def load(path=None, env=None):
    """Read the configuration once, at a command's start, and make it the one `settings()` returns. On a configuration
    that cannot be used: one message on stderr and exit status 78."""
    try:
        cfg = read(path, env)
    except ConfigError as e:
        print(e, file=sys.stderr, flush=True)
        raise SystemExit(EX_CONFIG) from None
    _CURRENT["config"] = cfg
    return cfg


def use(cfg):
    """Make `cfg` the configuration `settings()` returns (tests)."""
    _CURRENT["config"] = cfg
    return cfg


def settings():
    """The effective configuration. Before `load` (imports from tests and tools): the defaults and VOICE_LINE_* only."""
    if _CURRENT["config"] is None:
        _CURRENT["config"] = build({})
    return _CURRENT["config"]


def apply_model_environment(cfg):
    """Point the model libraries at the configured models (before they are imported)."""
    if cfg.models.hf_home:
        os.environ["HF_HOME"] = cfg.models.hf_home
    if cfg.models.offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"


# Variables of the programs the line drives, never settings of its own: read here so that no other module reads the
# environment (tests/test_config.py).
FOREIGN = ("CODEX_HOME",)


def foreign(name):
    """-> the value of another program's own variable (one of FOREIGN), or None."""
    if name not in FOREIGN:
        raise KeyError(f"{name} is not a variable of another program the line follows")
    return os.environ.get(name)


def child_environment(**extra):
    """-> this process's environment with `extra` added, for a child the line starts (the hand-off's command)."""
    return {**os.environ, **extra}


def secret(file_path, command):
    """-> a secret from its command (run once, stdout) or its file (first line), or "" when neither is set."""
    if command:
        r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=20)
        return r.stdout.strip()
    if file_path:
        return pathlib.Path(file_path).read_text().strip()
    return ""


def effective(cfg):
    """-> {section: {key: value}} with secrets masked, for check-config."""
    out = {}
    for section, keys in SECTIONS.items():
        sec = {}
        for key, setting in keys.items():
            v = getattr(getattr(cfg, section), key)
            sec[key] = ("<set>" if v else "<not set>") if setting.secret else v
        out[section] = sec
    return out


def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return "[" + ", ".join(json.dumps(x) for x in v) + "]"
    if isinstance(v, list):
        return "[" + ", ".join("{" + ", ".join(f"{k} = {_toml_value(x)}" for k, x in t.items()) + "}" for t in v) + "]"
    raise TypeError(v)


def render(cfg=None, masked=True):
    """-> the effective configuration as TOML text (check-config)."""
    cfg = cfg or settings()
    data = effective(cfg) if masked else {s: vars(getattr(cfg, s)) for s in SECTIONS}
    lines = []
    for section, _, keys in SCHEMA:
        lines.append(f"[{section}]")
        for key in keys:
            lines.append(f"{key} = {_toml_value(data[section][key])}")
        lines.append("")
    return "\n".join(lines)


def example():
    """-> the text of voice-line.example.toml (tests/test_config.py checks the committed file equals it)."""
    out = ["# The voice line's configuration: every setting of the line (voice-line serve) and the WebRTC leg",
           "# (voice-line rtc). Copy this file to voice-line.toml at the root of the checkout (or anywhere, and name it",
           "# with --config PATH or VOICE_LINE_CONFIG) and fill in the three required settings: session.provider,",
           "# session.id and copy.model. Every other line shows the default; leave it commented out to keep it.",
           "# Any setting can be overridden by an environment variable VOICE_LINE_<SECTION>_<KEY>.",
           "# `voice-line check-config` prints the effective configuration with secrets masked.",
           "# Relative paths are taken relative to this file's folder; ~ is your home folder.", ""]
    for section, title, keys in SCHEMA:
        out += [f"# ---- {title}", f"[{section}]"]
        for key, s in keys.items():
            unit = f" Unit: {s.unit}." if s.unit else ""
            out += _wrap(f"{s.help}{unit} Variable: {env_name(section, key)}.")
            line = f"{key} = {_toml_value(s.default)}"
            out.append(line if s.required else "#" + line)
        out.append("")
    return "\n".join(out)


def _wrap(text, width=118):
    words, lines, cur = text.split(), [], "#"
    for w in words:
        if len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = "#"
        cur += " " + w
    lines.append(cur)
    return lines
