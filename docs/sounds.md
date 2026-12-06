# The state sounds

The line tells what it is doing with short sounds, and is silent when nothing is happening. Working sounds say what is
going on now (your words being read, a tool call, thinking); event sounds say that something happened to the work (a
message went in, a session finished, a message waits for you or is held, something failed). Three complete sets come
packaged with the line (`voice_line/sounds/`); `sounds.set` picks one, and a sound you set for a state replaces the set's.
No sound plays over the line's voice or yours (`docs/design.md`, "The working sounds").

```sh
voice-line sounds                            # every set and the sound of each state; * marks yours
voice-line sounds --play                     # hear your set, state by state, at the line's levels
voice-line sounds --play --set warm --state held,error
```

## The sets

| Set | Character |
|---|---|
| `retro` (the default) | 8-bit: rounded triangle, square and pulse waves on a pentatonic scale. Its six working sounds are the line's original sounds (the table below). |
| `minimal` | Pure sine tones (only the fundamental), short and quiet: the least there is to hear. |
| `warm` | Soft mallet tones (a sine with a quickly fading partial four times above it), lower and rounder. |

```toml
[sounds]
set = "warm"
```

Each set has a sound for every state. `voice-line sounds` lists them by their `builtin:` names
(`voice_line/sound_sets.py` holds the table). A state's own setting (`hearing_sound.file`, `tool_sound.file`,
`tool_sound.end_file`, `thinking_sound.file`, `thinking_sound.steps`, `event_sound.<event>`), once it is in your file or a
variable, wins over the set; leave it out to follow the set.

## The event sounds

One short sound when something happens to the work, played once and on a call only. What happens between calls is told
at the next pick-up, without a sound. An event sound waits for a quiet moment, as every sound does, and is dropped if none
comes within 10 s. At most three wait.

| Event | When the line plays it | Level (`event_sound.<event>_level_db`) |
|---|---|---|
| `sent` | a message went into a session: the hand-off was taken in, or the talker's `send_message` went through (orchestra) | -22 dBFS |
| `finished` | a session the talker runs finished its turn (orchestra) | -20 dBFS |
| `needs_you` | a message has not gone in and waits for you: the hand-off reports it is waiting, or a message kept from before could not go in yet (orchestra) | -18 dBFS |
| `held` | a Claude Code session holds a message for approval in its terminal (hand-off and orchestra) | -19 dBFS |
| `error` | a hand-off did not go through, or a session's turn failed (orchestra) | -18 dBFS |

```toml
[event_sound]
states = ["held", "error", "needs_you"]   # only these have a sound
error = "builtin:error-drop"              # this sound whatever the set
error_level_db = -16.0
#on = false                               # none at all
```

`needs_you` covers only messages that did not go in: the line has no way yet to see a session that stopped to ask you a
question, so it plays no sound for that.

## The retro working sounds

| State | Setting | Packaged sound (`builtin:` name) | What it is | Level |
|---|---|---|---|---|
| Your words are being read | `hearing_sound.file` | `hearing-tick` | one mellow, rounded square-wave tick at 880 Hz, like a soft menu select (0.10 s); once per turn of yours | -17 dBFS |
| A tool call starts | `tool_sound.file` | `tool-blip` | a soft two-note triangle blip up a fourth, 784 then 1047 Hz, like a menu cursor (0.20 s); one per call | -17 dBFS |
| Tool calls that ran 4 s or more have all finished | `tool_sound.end_file` | `tool-end-chirp` | a muted three-note pentatonic chirp up, 659, 784 and 1047 Hz (0.22 s) | -20 dBFS |
| Thinking, no tool running | `thinking_sound.file` | `thinking-boop` | a quiet round triangle boop on 440 Hz with a tiny fall (0.24 s); again every 5 s | -20 dBFS |
| Thinking for 8 s or more | `thinking_sound.steps` (first) | `thinking-bubble` | an 8-bit bubble, a rounded note gliding up from 380 to 760 Hz, and a small second one (0.30 s) | -20 dBFS |
| Thinking for 20 s or more | `thinking_sound.steps` (second) | `thinking-arpeggio` | a soft four-note pulse-wave arpeggio going down, 698, 523, 440 and 349 Hz (0.36 s) | -20 dBFS |

The levels are the settings' `level_db` defaults: a sound's peak is set to its level when it is played, whatever the
file's own level.

## Where they come from

Every sound of every set is made from scratch, with no recording, sample or existing melody: band-limited triangle,
square, pulse and sine waves built by additive synthesis, with the notes taken from a plain major-pentatonic scale. They are the project's own work,
under the project's licence (Apache-2.0), like the code; they are not third-party.

They are kept clear of the voice range on purpose: fundamentals between 330 and 1100 Hz, the partials rolled off and the
sound low-passed near 2 kHz (warm, not shrill), a soft onset, a smooth end. That is also what keeps the line's own voice
detector from taking them for speech when they reach the microphone, which the line checks for every sound at its start
(a sound it would take for speech stops the start, with a message naming the setting).

`tools/sounds/make_state_sounds.py` makes the files: the synthesis is deterministic (the only random source, a small jitter of
each partial's phase, is seeded per sound), so it gives the same waveforms every time.

```
pip install scipy                                  # the generator needs numpy and scipy, and ffmpeg with libopus on PATH
python tools/sounds/make_state_sounds.py           # rewrites voice_line/sounds/*.ogg
python tools/sounds/make_state_sounds.py --out DIR # or writes them to DIR
```

Every sound of every set is checked in the tests against the line's voice detector at its level (with room to spare),
as the line checks the sounds in use at its start.

## Using your own

Any sound file ffmpeg reads (up to 30 s) replaces a packaged one: set the setting from the table to its path, in
`voice-line.toml` or as the variable `VOICE_LINE_<SECTION>_<KEY>`.

```toml
[tool_sound]
file = "/path/to/my-blip.ogg"      # relative paths are taken from the config file's folder
level_db = -20.0                   # its peak, in dBFS

[thinking_sound]
steps = [{after_s = 8.0, file = "builtin:thinking-bubble"}, {after_s = 30.0, file = "my-long-think.ogg"}]
```

- A setting you do not set follows the set, so replacing `tool_sound.file` leaves every other state as the set has it.
- An event sound is set the same way: `event_sound.held = "my-held.ogg"`; empty follows the set.
- `builtin:<name>` names a packaged sound anywhere a file is set, so a step list can mix yours with theirs.
- Off: `hearing_sound.on = false` (and `tool_sound.on`, `thinking_sound.on`, `event_sound.on`; one event: leave it out of
  `event_sound.states`). No end sound: `tool_sound.end_file = ""`. No
  evolving think: `thinking_sound.steps = []`.
- An empty `file = ""` is the generated tick (a soft burst of noise, no pitch), the sound the line made before it had
  these.
- `pitch_semitones` plays a sound higher or lower, as a tape played faster or slower does: lower is also longer.
- A missing file, a file that cannot be read, or a level at which the voice detector takes the sound for speech stops the
  start with one message naming the setting. `voice-line check-config` shows the effective values.
