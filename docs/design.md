# Voice line: design

This document describes how the line works at the commit it is in, and the rules its tests hold. Setup is in the
[README](../README.md). Names in `code style` are the names in the source.

## 1. One mind in two seats

The person calling is talking to the same agent the caller works with at the computer. On each call the line makes a copy (a
fork) of the working session. The copy has the session's whole history and answers the caller; the working session carries on
with the work. Everything the line writes to the copy and into the call record is in the first person ("I heard",
"I said"), and the copy is told never to name another party (no "session", "copy", "agent"), so on the phone there is
one "I".

The caller's words never go into the working session. What crosses from the call to the working session is a marker with no
content of its own, which names lines of the call record. What crosses the other way is the working session's own
record, read by the line and passed to the copy as updates.

There is one other mode, the talker as orchestrator (`orchestra.on`, [orchestrator.md](orchestrator.md)): no working
session and no fork; the talker starts fresh on each call, seeded with how the coding CLIs work and an index of their
sessions on the machine, and runs those sessions with its tools. Everything below is the fork mode unless it says so;
the floor, the hearing, the thread and the call record are the same in both.

The line refuses to start without a configured copy (`session.provider`, `copy.model`) and, in the fork mode, a
working session id (`session.id`): it prints one message naming the missing setting and exits with status 78
(`EX_CONFIG`). So does an unknown or mistyped setting (`voice_line/config.py`, the one reader of the configuration), and
a speech model that does not load at start.

## 2. Parts

| Part | Source | Does |
|---|---|---|
| server | `voice_line/server.py` | HTTP and WebSocket for the page, the call lease, the door loop (every 0.2 s). Decides nothing. |
| core | `voice_line/core.py` | `Core.step(input, at) -> [effects]`. Pure: no I/O, no clock, no model. The floor, the thread, the fixed sentences. |
| line | `voice_line/line.py` | Feeds the core, carries out its effects, runs the copy, writes the call record, posts markers, passes updates. |
| audio shell | `voice_line/audio.py` with `ears.py`, `moonshine.py`, `voice.py`, `echo.py`, `gate.py`, `speech.py`, `frames.py` | Microphone frames to sound inputs (`CallerVoiceOn`, `CallerTurnEnd`, `NearVoice`, ...); `Say` effects to a voice stream. No conversation state. |
| hearing boundary | `voice_line/hearing.py` | Decides whether a sound is the caller's speech (acoustic attribution) before its words are used. |
| WebRTC leg | `voice_line/rtc.py` | A WebRTC peer for the phone and a client of the line's page socket. |
| copy | `voice_line/providers/claude.py` (Claude Code), `voice_line/providers/codex.py` (Codex) | One copy per call. |
| door | `voice_line/door.py` (Claude Code), `voice_line/providers/codex.py` (Codex) | `present()`, `post(text)`, `record()`. |
| follower | `voice_line/record.py` | Reads the working session's record by byte offset, complete lines only, and turns lines into facts. |
| call record | `voice_line/call_record.py` | One plain text file per call. |
| numbers | `voice_line/telemetry.py` | The call's measured timings, network and token use, shown on the page. |
| page state | `voice_line/page_state.py` | The page's readiness steps; the working session's tool calls as lines, secrets masked. |
| working sounds | `voice_line/working_sound.py` | The hearing, tool-call and thinking sounds: their files, when they play (`Conductor`), the leg's player. |

The page is `voice_line/web/page.html`. Over WebRTC (opened under `rtc.path`) the call's audio goes phone to leg; the leg speaks the
line's page protocol over a loopback WebSocket. Opened directly on the line, the page sends audio over the line's socket.

## 3. The door

The door is the one way into the working session.

**Claude Code** (`ClaudeCodeDoor`). Each Claude Code session writes a registry file `~/.claude/sessions/<pid>.json` with
its session id, pid, process start time and the path of its inbox socket. Registry files of crashed or resumed sessions
stay behind, so a file alone proves nothing. The session is *there* only when a registry file for its id names a live pid
whose process start (field 22 of `/proc/<pid>/stat`) matches, and its socket accepts a connection. Only the `*.json`
registry files are read. A marker is posted by writing one stream-json user message into that socket. The record is
`~/.claude/projects/*/<session id>.jsonl`.

**Codex** (`CodexDoor` in `voice_line/providers/codex.py`). Presence means the session's rollout file under `~/.codex/sessions` exists;
Codex exec sessions have no live process to ask. A marker is posted with
`codex queue --thread <session> --message <marker>`; Codex delivers it as a user message at that session's next turn (an
idle session gets it only when resumed). The record is the rollout file.

Presence is level-triggered: it is asked at every poll, and the core is told at every poll.

**The session's name.** Each door also answers `session_name()`: the working session's own name as its CLI records it,
read only. Claude Code: the last `custom-title` row of the session's record (a name given to it), else the last
`ai-title`, else the last `summary`, read by byte offset like the follower. Codex: the last `thread_name` for the
thread in `~/.codex/session_index.jsonl`. The server reads it when a page connects and when a call starts, and shows it
at the top of the page beside `line.label`; with no name, `line.title`, else the CLI's name.

## 4. The copy

### Claude Code

One long-lived process per call (`providers.claude.fork_command`):

```
claude -p --resume <session> --fork-session --model <copy.model>
       --input-format stream-json --output-format stream-json --verbose --include-partial-messages
       --tools Read,Grep,Glob,WebSearch,WebFetch --allowedTools Read,Grep,Glob,WebSearch,WebFetch
       --strict-mcp-config --mcp-config '{"mcpServers": {}}' --setting-sources user
       --system-prompt-snapshot off --append-system-prompt <voice_line/prompts/phone.md>
```

`--fork-session` makes a new session id, so nothing is written into the working session's record.
`--system-prompt-snapshot off` is needed: with the default, a resumed fork sends its parent's recorded system prompt and
the appended phone instructions never reach the model. The caller's words go in as user turns; text comes out as it streams; an
interrupt is the stream-json control message. The process runs with the home directory as its working directory.

### Codex

One process per turn (`CodexForkTalker`): `codex exec fork <session> --json ...` for the first turn (a fork needs a
prompt), then `codex exec resume <copy> --json ...`. Each turn gets `-m <model> --skip-git-repo-check
--ignore-user-config -c sandbox_mode="read-only" -c developer_instructions=<prompt>`. Text arrives whole per message
and is cut into sentences by the line. An interrupt is SIGINT to the turn's process group. A turn whose process dies
before any of its reply was said is run once more with the same words; a second failure puts the copy down.

### What the copy is told

- `voice_line/prompts/phone.md` (or `copy.prompt_file`), appended to the system prompt (Claude Code) or given as developer instructions (Codex, with a note
  that its one tool is a read-only shell).
- With each of the caller's messages, a phone rule (`PHONE_RULE` in `voice_line/line.py`): one short sentence, two at most, never more
  than three; first sentence before any look-up; speak as "I"; end with one flag tag when the caller asks for an act, gives a
  decision, or a design talk has settled.
- The caller's words carry one fixed first line, then the words as heard and nothing else:
  `[voice line · as heard · HH:MM:SSZ · record line <n>]` (`typed` for words typed on the page), with `· continued`
  when the caller started speaking again within 2.0 s of the caller's last words being passed (`CONTINUE_S`), and `· unsure` plus a
  `(second reading: ...)` line when the two recognisers disagree.

### Pick-up

The copy's first turn is a note built by the line (`pickup_note`): the call has started; when the caller was last at the
computer (the caller's last typed message and where the reply the caller saw ended, from the session's record); the lines of the caller's last
call record that say what the caller heard and what not; a list of older call records; and a rule to greet the caller in one or two
sentences, most important first.

Claude Code queues notices about the parent's background tasks into a fork's first turn ("failed", "stopped", "didn't
finish before the previous session ended"). They describe the copy's own new process, which has none of them. The line
cannot remove them, so the pick-up note states that such notices are about the copy's own process.

The pick-up turn is not interrupted when the caller's first words arrive during it. It is the copy's first read of the whole
session, and an interrupted read is thrown away and paid again. Nothing it still says after the caller's words arrive is
spoken; it is written as not said and told to the copy once, with the caller's words, which go next.

### Updates from the working session

The follower turns each new line of the working session's record into a fact: text it wrote, a tool step, a tool
result, a message it took in, a turn end. The line passes them to the copy as one update, headed "at the computer,
since the last update, I wrote and did the following", with a rule to speak only if the caller would want to hear it now and
otherwise reply `[silent]`. An update is delivered:

- only between the copy's turns, never while the caller or the voice is speaking, and never ahead of the caller's waiting words;
- after the entries have settled for 1.0 s (`UPDATE_SETTLE_S`), so close entries go together;
- with an input or result longer than 600 characters (`INLINE_CHARS`) given by its line in the record, which the copy
  can read itself;
- with the copy's own sentences on this call placed beside it (heard, cut, not said): since the turn that raised the last
  flag, at most 8; with no flag, the last 4.

The first look at the record starts at its end: the history before the call is the copy's memory, not news.

### What the caller did not hear

When the caller's voice cuts a reply, the copy's turn is interrupted and its next turn (the caller's words or an update) carries a note:
what of the reply the caller heard and what the caller did not. Sentences that never sounded are told the same way. Each note is given
once, with the next turn, and never carried past it. "What the caller heard" is matched on this call only, because the copy's
turn numbers start from 1 again at every call.

If the caller's new words arrive before any answer to the caller's previous words has sounded, the copy's turn is stopped and the next
message carries both: the copy answers once.

### The flag

The copy passes work on with one tag at the end of its reply: `[flag: do]` (an act now), `[flag: decided]` (a decision),
or `[flag: direction]` / `[flag: direction from <n>]` (a settled design talk, from call-record line <n>). No text in square
brackets is ever spoken: a bracket silences the voice until its closing bracket, nested brackets included, and an
unclosed one silences the rest of the reply. A tag is raised when the reply ends, is cut, or the call ends, so an order
given before a cut still counts. Two tags in one reply: the last kind counts and a fault line is written. An unknown kind
writes a fault line and posts nothing.

A raised flag posts a marker:

```
[my phone call <call> · <kind> · read <call record path> lines <from>-<to>]
```

`from` is the line after the previous flag (or the cited line for `direction from <n>`); `to` is the "flag raised" line.

## 5. Markers

| Marker | When | If the door refuses it |
|---|---|---|
| `[my phone call <call> · started · record <path> · from line 1]` | the call's audio connected and the copy is starting | "not delivered" is written in the call record |
| `[my phone call <call> · <kind> · read <path> lines A-B]` | a flag was raised | "not delivered" is written in the call record |
| `[my phone call <call> · ended · record <path> · last line <n>]` | the call ended | kept and posted again at every poll until it goes |

The ended marker always goes, so the working session reads the rest of the call there: a decision the copy did not flag
arrives late, never not at all. After a restart, every call record with no end line gets its end line and its ended
marker.

## 6. The floor and turn-taking

The floor has four states: `open`, `caller`, `mine`, `both`. The caller's voice starting or stopping and the line's voice starting
or stopping move it (`FLOOR` in `voice_line/core.py`). One sentence is in the mouth at a time; the sentences of one reply go to
the mouth as one voice stream, so there is no new synthesis gap between them.

All timings below are defaults; the ones a deployer may need are settings (`[hearing]`, `[gate]`, `[floor]` in
`voice-line.example.toml`), the rest are constants in the code. Windows are 32 ms (Silero's window at 16 kHz).

**The caller's turn starts** when voice activity passes 0.5 (0.8 while the line's voice is playing) for 0.2 s.

**The caller's turn ends** (`voice_line/ears.py`):

- at `hearing.early_end_s` of silence (0.2 s), Smart Turn is asked once (`early_end_every_s` repeats it until 0.5 s); a
  turn it gives `early_end_prob` (0.97) or more ends there (the early end), while the caller's stretch of talk holds at most
  `early_end_max_voice_s` (4 s) of voice. The caller's stretch: turns that follow each other with gaps under 1.5 s
  (`floor.long_turn_quiet_s`), the same stretch the floor's long quiet uses. Under that, nothing changes. A sound over
  the line's voice that the gate has not confirmed as the caller's is never asked early. Smart Turn runs on this machine's CPU (v3.2, int8, in the
  pipecat-ai package); no audio leaves the machine;
- at 0.5 s of silence, Smart Turn is asked; a short sound (under 1.5 s of voice) ends there if Smart Turn gives it 0.95
  or more ("Stop.", "Go on.");
- otherwise 0.6 s of silence ends any turn, short or long. (A second ask at 1.0 s is still in the code but falls after
  the 0.6 s end, so it does not fire.)
- past 20 s, the recording is split at the caller's next 0.25 s pause and the part is marked `more`; the core keeps the parts
  as one group. If the caller's voice does not come back after the part, the part closes the caller's turn. 28 s is the hard cap.

**The line does not start speaking**

- while the caller speaks, or within 0.3 s of the caller's last voice (`QUIET_AFTER_HIM_S`);
- within 1.5 s of the caller's last voice after the caller has talked for 4 s or more (`LONG_TURN_S`, `LONG_TURN_QUIET_S`): the caller may
  only be pausing to think. The 4 s are the caller's stretch of talk (the caller's voice starting again within 1.5 s of the caller's last voice
  continues it), not the last piece of it: a long answer is cut into pieces at each 0.6 s pause;
- within 0.3 s of near-end voice (`NEAR_QUIET_S`), or while the newest processed microphone window is older than 0.15 s.

**The caller's voice over the line's voice.**

- Near-end voice (the microphone after the echo canceller) that the sound gate agrees is the caller's, for 6 windows (192 ms),
  pauses the voice in place. The near-end signal alone pauses it after 20 windows (640 ms, `gate.near_slow_wins`).
- A pause is provisional. The caller's voice ending or the caller's words arriving turn it into a cut. The hearing saying the sound was
  not the caller's, or no turn of the caller's opening within 0.5 s (`NEAR_RESUME_S`), resumes the same sentence from where it stopped.
- The caller's admitted words over the line's voice cut it, except a bare reaction ("yes", "okay", "go ahead" and a few more,
  `is_confirmation`), which lets the voice carry on when it was still playing.
- The gate's confirmation alone never stops the voice. By default the voice is not lowered under a possible sound of the caller's
  (`speech.duck_db = 0`).
- A cut whose sound proves not to be the caller's is undone: the cut sentence is said again, with no "I didn't catch that".

**Telling the caller's voice from the line's own echo.**

- A window the echo canceller removed more than 10 dB of is never the caller's (`gate.resid_db`).
- Microphone sound coherent with the line's own waveform (0.65 or more over the last 128 ms) is the line's own.
- A reading made over the line's voice that is a run of the line's own words of the last 12 s is noise, not a sentence
  of the caller's.
- A sound over the line's voice whose readings are empty or the line's own words gets no "I didn't catch that".

## 7. Hearing

Two recognisers read each turn in parallel: Moonshine base and Parakeet TDT 0.6B v2.

**The early reading** (`voice_line/early_read.py`). They do not wait for the turn's end: at `hearing.early_read_s` of
silence (0.15 s) they start on the caller's turn so far, one reading at a time. If the caller goes on, that reading is dropped; if the
turn ends with no voice after it (nothing in the tail reached `early_read_tail_vad`), it is the turn's reading, so the caller's
words are ready at the end or soon after. In a long turn, a reading of at least `early_read_segment_s` that both
recognisers read cleanly is kept as a closed part when the caller goes on, and only the rest is read later; the parts' words are
joined in order. Any doubt (a part unsure, an error, one recogniser with words and the other without) reads the whole
turn again, as before. The turn's end, the acoustic evidence, the echo guards and the boundary below are unchanged and
judged at the same moment; the copy (the talker) is never started before the turn has ended. Moonshine also gives the live
partial reading shown on the page (every 0.25 s, in its own instance). The hearing boundary admits a turn as the caller's only
with acoustic evidence; then the two readings are compared. Case, punctuation and fillers are ignored. Readings under 8
words must match exactly; longer ones may differ in at most 1 word in 20. When they differ and the reading is marked
uncertain, the caller's words go to the copy labelled `unsure` with the second reading. Nothing of the caller's own words is said back to
the caller.

## 8. The voice thread and the call record

**The voice thread** (`<line.state_dir>/thread.jsonl`) is the line's only durable state. The core rebuilds itself from it at
start. Lines are only added. Kinds:

| Kind | Meaning |
|---|---|
| `caller` | an utterance of the caller's (`he` in older thread files, read the same way): text, second reading when they disagree, `uncertain`, `typed`, `more` |
| `noise` | a sound not attributed to the caller (echo, no caller) |
| `end` | the one ending of an utterance: `typed` (the copy took it in) or `said_back` (the caller's sound, no words made out) |
| `post` | the caller's words as passed to the copy, exactly |
| `got` | what became of a post: `received`, `read`, `failed` |
| `hold` | utterances kept while the working session is away or no copy is running |
| `me` | a sentence of the line that finished playing |
| `cut`, `unsaid` | the sentence in the air when the voice stopped; sentences that never started |
| `event` | call start and end, presence, a notice owed at the next call, pauses and resumes |

Lines that carry the caller's words, posts and their outcome, endings, holds, presence changes and owed notices are synced to
disk (`fsync`) as they are written. A torn
last line (a power cut mid-write) is cut off and kept in a file beside the thread; a damaged line followed by whole lines
stops the start.

**The call record** (`<line.state_dir>/calls/call-<UTC time>-<call>.txt`) is one plain text file per call, one event per line:

```
12:00:01.250Z  call: started (call c1234abcd)
12:00:01.300Z  pick-up: begun
12:00:06.900Z  I said: Hello, the build you started has finished.
12:00:09.400Z  I heard: Good. Merge it.
12:00:10.800Z  I said: I'll merge it and tell you when it's in.
12:00:10.900Z  flag raised: do
```

(The lines above are a made-up example of the format.) Other labels: `I also heard` (the second reading), `I was cut
before saying`, `I did not say`, `my tool`, `update from the computer`, `superseded`, `my turn ended`, `marker`,
`fault`, `timing`. Line numbers are the addresses markers point at.

**One writer per record.** The thread is written only by `line.Line` from the core's `Append` effects. The call record
is written only by the line. The working session's record is written only by its CLI; the line only reads it.

## 9. Rules the tests hold

- **Every utterance gets exactly one ending**, written once: `typed` when the copy took it in, `said_back` when it was
  the caller's sound with no words made out. Words held while the working session is away stay pending until they are taken in.
  Sound the gate attributes to the line's own voice or to no caller is `noise`, not an utterance.
- **What goes to the copy** is one fixed first line, then the caller's words as heard, then the phone rule.
- **The line speaks only** the copy's sentences and the four fixed sentences in `core.LINES`, each with its one
  trigger. A test checks that no sentence of the removed status mode remains anywhere in the tree.
- **The call's words are their own thread.** Hanging up ends the voice only; the working session goes on.
- **Presence is level-triggered** (next section).

`tools/mutate.py` breaks each rule in a copy of the code and checks that its tests fail.

## 10. Holding the caller's words while away

At every poll the line tells the core two levels: whether the working session is there (the door) and whether a copy is
running (the line). When either is false and the caller speaks:

- the caller's words are held in the thread (durable across a restart of the line);
- the caller hears "I'm not at my desk. I've kept that and it goes in the moment I'm back." once per absence, and "Kept." for
  later words in the same absence, including on a later call;
- nothing is re-sent while the absence lasts.

When the working session is there and a copy is running again, the held words go to the copy, in order, as one message
stamped with the current call. Once the copy has taken them in the caller hears "I'm back. What you said while I was away has
gone in.", at once if a call is open, otherwise at the start of the next call.

A copy that is down is not the working session away, but the caller is told the same way. No copy is restarted within a call:
words kept while the copy is down go in with the next call's copy.

## 11. Failure paths

| What happens | What the line does |
|---|---|
| The copy cannot start | A fault line in the call record; no copy for this call; the caller's words are held. |
| Passing the caller's words fails (the copy is not running) | The post is marked failed, the copy counts as down, the caller's words are held. |
| The copy's process dies during a turn, with nothing of the reply said | The caller's words of that turn, and words waiting for a turn, are held (`Lost`) and go to the next copy. Codex runs the turn once more first. |
| The copy's process dies after part of a reply was said | The rest is not replayed; the caller's words are not held again. |
| The caller's new words arrive while an update or pick-up turn is running | An update turn is interrupted; the pick-up turn is allowed to end. Their remaining text is written as not said. The caller's words go next. |
| A sentence fails to play | Written as a `piece_failed` event; the next sentence goes on. |
| The call ends with text still coming | Remaining sentences are written as not said; a flag already seen still posts its marker. |
| The door refuses a marker | Written in the call record; the ended marker is retried at every poll until it goes. |
| The page stops answering | The call ends at the next 10 s heartbeat. |
| The page socket drops | The call ends. |
| A WebRTC peer does not connect within 20 s | The leg ends, and with it the line's call. No call record, marker or copy is made for a call whose audio never connected. |
| The line restarts mid-call | At start the open call is ended ("the line restarted") and every call record without an end gets its end line and ended marker. |
| A second page tries to call | Refused while a call is open. |

## 12. The page beside the conversation

**Readiness.** The line tells the page whether it is ready (`page_state.readiness`): before a call, once the speech models
are loaded; in a call, once its sound has connected, the copy has started and the copy's pick-up has produced its first
sentence (or ended). The working session's presence is shown, not waited for. A failed step (the copy did not start, the
pick-up's process died) is shown as failed with its reason. A call that was ready once stays ready to its end. Until the
page is ready it shows the steps and neither the orb nor the conversation.

**My text ahead of my voice.** The view (`Core.screen`) carries my sentences from the moment the copy writes them: the
ones still in the mouth (`ahead`, `playing`) after the thread's entries, each with the id `p<piece>` it keeps when it
becomes `said` (a `me` entry), `cut` (a `cut` entry, or the rest of a reply cut with it: kept in memory for the view only,
`Core.gone`) or `unsaid` (an `unsaid` entry). A cut that proved not the caller's (`false_cut_resumed`) is not shown. The page draws
an ahead sentence gray, word by word, and lights the words up to the share of its sound that has gone out: the WebRTC leg
reports per sentence the seconds played and made (`reading`, about every 0.1 s, over the data channel); the page socket
call reads its own audio clock. The voice model has no word timing, so the sweep is proportional to the sound, not
aligned to words.

**Tool lines.** Every line of the working session's record the follower reads, in a call or not, also feeds two things:
whether the session is in a turn (any line but a turn end says it is, for at most 15 minutes without a new line), and,
for each tool call, a page line (`page_state.tool_lines`): the kind and the command, masked, cut to 120 characters. The
line keeps the last six and sends them when they change.

**The working sounds** (`working_sound`): three states, each with its own sounds (`Plan`, from `[hearing_sound]`,
`[tool_sound]`, `[thinking_sound]`). Hearing: the caller's voice has ended and the caller's words are being read (the reader busy or a
reading waiting, the caller's turn closed): one sound per reading. Tool: each step of the working session (`Line.tool_starts`,
counted in `_watch`) is one sound, at its start; optionally an end sound when the tool calls running
(`Line.tools_running`: started by a step, ended by its result, all ended by a turn end, given up 15 minutes after the
record's last line) have all finished after `end_after_s`. Thinking: the copy or the working session working with no tool
call running (`Line.thinking`): at once (unless a tool or thinking sound began less than `every_s` ago) and again every
`every_s`; the sound is the last of `steps` whose `after_s` has passed since the work (thinking or tool calls, without a
break) began. One `Conductor` per call decides, purely, from (now, quiet, hearing, tool starts, tools running, thinking):
one sound at a time, never stacked or cut by another (a due sound waits for the one playing, and `GAP_S`); tool sounds
of calls that start together wait in a queue of at most `max_queued` (further ones are skipped), and a hearing, tool or
end sound not played within `STALE_S` (2 s) is dropped; when several are due: hearing, tool, tool end, thinking; no tool
or thinking sound while the caller's words are being read; a play is one-shot and goes to its end. A play starts only when the
floor is quiet (`allowed`: the floor open, nothing of the line's voice sounding or waiting, the caller's turn not open, and no
voice of the caller's in the last `floor.quiet_after_caller_s`); a play sounding when that ends is stopped (15 ms fade). The line
checks at every input, at every voiced window of the caller's and every poll, and sends `{"type": "working_sound", "do": "play" |
"stop", "slot": <name>, "pid"}`. On a WebRTC call the leg plays it in frames with no voice; on a socket call the line
sends the page each sound once (`PID0` + its index) and the page plays it into the voice's output. Neither is placed in
the echo reference: every sound must be one the voice detector does not take for speech, checked at the line's start.
The defaults are six packaged sounds (`voice_line/sounds/`, named `builtin:<name>` in settings; `docs/sounds.md`), the
live mapping: hearing tick, tool blip, tool end chirp, thinking boop, and the bubble and the arpeggio as the thinking steps.

**Pausing in place on the page.** On a socket call the page itself does what the leg does on `pause_voice`: the voice
fades out in 15 ms, the chunks not yet sounded (and those still arriving) are kept, `cut_at` tells the line from when
nothing sounded; `resume_voice` schedules them again from the same sample (each chunk's `sched` names where its start
would have been); a cut drops them.

## 13. Measured, not acted on

Some code only measures, to decide later changes: how each sentence played on the page's clock (seconds of sound, time
to make it, gaps inside it), and how much sooner an answer could start from the first recogniser alone and how often its
words would have differed (`voice_line/first_reading.py`). These go to the log without the caller's words and change nothing.
