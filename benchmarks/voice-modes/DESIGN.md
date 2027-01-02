# Voice-mode benchmark: three calls against Antigravity's duplex mode and ChatGPT Voice

**Status: design only, 27 Dec 2026, written against commit `9f89504`. Nothing here has been run and no harness code for
it exists yet.** The outcomes named below are expectations with their basis, not results.

The two earlier comparisons set this line against voice *frameworks* (LiveKit Agents, Pipecat): the audio path with a
stand-in brain ([`../README.md`](../README.md)) and the goal level with a real session
([`../goal/README.md`](../goal/README.md)). This one sets it against two voice *products* a developer can turn on today
to talk to coding agents: Antigravity's voice mode with `/voice duplex on`, and ChatGPT Voice in the ChatGPT desktop
app. Claude Code joins later.

It is three calls, not a suite. Each is one situation a person with coding agents is really in, played by a scripted
caller, scored from ground truth.

- [1. Intent](#1-intent)
- [2. What the tasks rest on](#2-what-the-tasks-rest-on)
- [3. Approaches considered](#3-approaches-considered)
- [4. The stacks](#4-the-stacks)
- [5. The shared fixture and the rules of a call](#5-the-shared-fixture-and-the-rules-of-a-call)
- [6. Task 1: the morning call](#6-task-1-the-morning-call)
- [7. Task 2: change of plan, on speakers](#7-task-2-change-of-plan-on-speakers)
- [8. Task 3: walk away, call back](#8-task-3-walk-away-call-back)
- [9. Evaluation criteria](#9-evaluation-criteria)
- [10. Automation: the caller, the virtual microphone, the captures](#10-automation-the-caller-the-virtual-microphone-the-captures)
- [11. Fairness rules and limits](#11-fairness-rules-and-limits)
- [12. What is reused and what is new](#12-what-is-reused-and-what-is-new)
- [13. Later steps and open decisions](#13-later-steps-and-open-decisions)
- [Sources](#sources)

## 1. Intent

**Why.** The line's claim is not "a nicer voice". It is that one call can run all the coding work on a machine, hands
free, from anywhere, and tell the truth about it. The framework comparisons cannot show that against the products people
will actually weigh it against. Three calls that a reader recognises from their own week can.

**Goals**

- Three tasks, each a single realistic call (or a call and a call-back) of about five minutes.
- Every pass or fail decided by ground truth: files, git, time-stamped probes, session records and the recorded audio.
- Each task aimed at a difference the products document themselves, so a result can be explained, not only observed.
- The same caller audio, cues, fixture and scorer for every stack.
- A design a builder can turn into scenarios, adapters and a scorer without coming back with questions.

**Non-goals**

- Not a general voice-assistant benchmark: no trivia, no voice quality scores, no naturalness ratings.
- Not a rerun of the audio-path comparison. Pure turn-taking numbers come out of these calls as by-products only.
- Not a comparison of models. Each product runs the brain it ships with; rows name it.
- No live run, no rig installation and no harness code in this step.

**Anti-goals** (what would make it a failure even if this line "wins")

- A task that only this line can attempt. Each task has a control variant on the rival's home ground (sections 6 to 8).
- "Cannot reach it" and "did it badly" mixed in one number. Reach is reported on its own (section 9).
- Thresholds tuned after seeing results. They are frozen before the first scored run (section 11).
- Hiding where this line is behind. That section is mandatory in the write-up, as in the two earlier comparisons.

## 2. What the tasks rest on

### 2.1 What this line is built to do

Read from the code and its design notes at `9f89504`. Each row is tested by the task named.

| Built to do | Where | Task |
|---|---|---|
| One voice for every Claude Code, Codex, OpenCode and Antigravity session on the machine: list, read, start, send, steer, stop, settings | [`docs/orchestrator.md`](../../docs/orchestrator.md) §2-3, `voice_line/orchestra/orchestrator.py` | 1 |
| At pick-up, unasked: what finished, failed, waits on the caller, runs now, since the last call heard | orchestrator.md §5 (digests, "New since the last call you heard"), `orchestra/digest.py`, `prompts/orchestra-v2.md` | 1, 3 |
| Keeps talking when its own voice comes back into the microphone; pauses and cuts when the caller talks over it | [`docs/design.md`](../../docs/design.md) §6, `echo.py`, `gate.py` | 2 |
| Waits through a pause in the middle of a sentence | design.md §6, `ears.py` | 2 |
| Cuts into or stops a turn it runs itself (`send_message when=steer`, `stop_session`) | orchestrator.md §2-3 | 2 |
| Says what work is doing when asked; reports a finished result between turns, never over a voice; state sounds while it waits | design.md §4 and §12, orchestrator.md §6 | 2 |
| A prompt waiting on the caller comes first, and is answered only on the caller's own word | orchestrator.md §5 (`orchestra/waiting.py`), `orchestra-v2.md` | 3 |
| Before relaying one session's answer, looks at what the other sessions wrote since (state cards, fresh check, freshness) | orchestrator.md §5 and §5b, `orchestra/freshness.py` | 1, 3 |
| Work goes on after a hang-up; the next call says what became of it | orchestrator.md §7 and §5 | 3 |
| Speech recognition, turn-taking and the voice run on this machine | README, "Privacy" | side column |

### 2.2 What the two products document

From each vendor's own documentation, read 27 Dec 2026 (links under [Sources](#sources)). "Not stated" means the page is
silent, not that the product cannot do it. A probe call per stack confirms each row before any scored run (section 13).

| | Antigravity voice, `/voice duplex on` | ChatGPT Voice (desktop app) |
|---|---|---|
| Start | CLI 1.5.0+: `/voice live` or F6; app: "Start Voice mode" | "Start voice chat" in a task, or "Start new voice chat"; a hotkey can be set |
| Talking over it | Off by default (the microphone is muted while it speaks); `/voice duplex on` allows it | "Natural turn-taking", interruption allowed |
| Its own voice in the microphone | "Use headphones, so that the agent doesn't hear itself." | Not stated |
| What the voice reaches | "Only the conversation that you started voice mode in"; one at a time; not a subagent's conversation | The current task; it can start other tasks, check them and send follow-ups, on a connected host |
| Other vendors' sessions | Not stated | Not stated |
| Steer and stop | Stop, steer and "What are you doing?" on the running task | Follow-ups and "change direction"; stopping a running task by voice is not stated |
| Speaking unasked | "Speaks only when it has an answer or needs your input"; progress about every 30 s; "turn off when voice mode ends" | "Brings progress, blockers, and results back" into the voice chat |
| Approvals by voice | Yes, read aloud; **not** for destructive actions (`rm`, `sudo`, force-push): click Allow on screen | Follows the task's permissions; answering by voice is not stated in the docs |
| After voice ends | Tasks keep running; a catch-up on return is not stated | An earlier voice chat can be reopened; a catch-up is not stated |
| Away from the desk | Not in remote CLI sessions, not in Antigravity Mobile; `agy mic-serve` over SSH | iOS, after pairing the phone with a desktop host |
| Where audio goes | "Streams your microphone's audio to Google servers" | Not stated (the voice model is hosted) |
| Limits named | CLI print mode; unavailable at the usage limit | One voice chat at a time across the app |

One reviewer's hour with ChatGPT Voice adds two things the docs do not: confirming which folder the work was in was
awkward, and during the agent's waits he asked "Hey, you still there?".

### 2.3 What follows from the two

Where this line should be ahead, on the documents alone:

- reaching work that is not in the conversation the voice was started in, and work in another vendor's CLI (task 1);
- being usable on a loudspeaker with talk-over on, where Antigravity's own advice is headphones (task 2);
- carrying an approval for a destructive step by voice, where Antigravity requires a click by design (task 3);
- telling the caller unasked what happened while away, which neither product documents (tasks 1 and 3).

Where it will be behind, and the write-up must say so:

- **The answer gap.** This line's floor is 1.90 s with a stand-in brain, 2.7 s on Claude Code and 7.6 to 8.6 s on a
  Codex talker (`../README.md`). Both rivals speak from a speech-to-speech model. Until Claude Code is back, the line
  runs on its slowest talkers.
- **First sound.** About 12 s from a cold start, and 12 to 13 s on a call-back in the goal pilot.
- **Pauses of 1.6 to 2.2 s.** It started talking in 3 of 15 (`../README.md`). Task 2 pauses for 1.8 s, the value the
  goal benchmark already uses, and is not moved to a kinder one.
- **Untrue statements before the result**, a late hand-off and a missed unprompted update were this line's weak spots
  in the goal pilot (`../goal/README.md`). That was the single-session mode on Codex's smallest model; orchestra mode
  has not been measured at all.
- **A session a terminal holds.** This line refuses to stop a Codex or Antigravity session that is open in a terminal
  (orchestrator.md §3). Task 2 does not hide this: it goes into the reach table as this line's own gap (section 9).

Unknown until measured: how ChatGPT's desktop app copes with a loudspeaker, whether either product speaks unasked on a
return, and how ChatGPT Voice does on a fleet made only of its own Codex tasks. **On an all-Codex machine ChatGPT Voice
may match this line or beat it.** The benchmark is built to show that if it is so.

## 3. Approaches considered

**What to measure**

| Approach | Trade-off | Verdict |
|---|---|---|
| A. Run the goal benchmark's 28 cases on the two products | Broad and already specified. Most cases would not separate products, 28 cases x stacks x repeats is weeks of paid, rate-limited calls, and it is the generic suite this is meant not to be. | Dropped |
| **B. Three scenario calls**, each one continuous call with five ground-truth checkpoints | Few calls, each recognisable and explainable; a failure early in a call can shadow later checkpoints (met with one scripted rescue per checkpoint, section 9). | **Chosen** |
| C. A person speaks the script to each product, recorded | Real voice, real room, no rig. Not repeatable, tiny n, the person adapts to each product. | Kept as a spot check only |

**How the caller's voice gets in**

| Approach | Trade-off | Verdict |
|---|---|---|
| **1. Operating-system virtual audio devices for every stack** | One path for all three, works with a native app, a terminal program and a browser page; needs a driver installed and the default devices switched during a run. | **Chosen** |
| 2. Each stack's own injection (the existing in-page WebAudio microphone for this line, `agy mic-serve` for Antigravity) | Most exact for this line and already built; impossible for the ChatGPT app, and three different paths are three different experiments. | Kept as a cross-check for this line |
| 3. A loudspeaker playing to the laptop's microphone | The only real echo. Room-dependent and noisy, and it ties up the room. | Kept as the acoustic tier of task 2 |

These are the author's calls; none has been confirmed by the project's owner yet (section 13).

## 4. The stacks

Each stack runs as its own user would run it: shipped defaults, plus the one setting its documentation names for
hands-free use. Versions, models and settings are written into every run folder.

| Stack id | What | Set up |
|---|---|---|
| `ours-codex` | This line, `orchestra.on = true`, talker on Codex | A separate test instance on spare ports with its own state folder, as `../goal/stacks/ours/run.sh` does; call page in Google Chrome |
| `ours-agy` | The same, talker on Antigravity (`voice_line/providers/agy.py`) | The same |
| `agy-duplex` | Antigravity CLI voice: `/voice live`, then `/voice duplex on` | `agy` in a tmux pane; needs 1.5.0 or later |
| `chatgpt-voice` | ChatGPT Voice in the desktop app on macOS | The app, a dedicated project on the benchmark's folder |
| later | `ours-claude` (talker and worker sessions on Claude Code), and Claude Code's own voice surface as a rival | When credits are back. Its capability row is filled in from its documentation then; nothing about it is assumed here |

The stack id names this line's *talker*. Its worker sessions are Codex in tasks 2 and 3 on both talkers, and Codex plus
Antigravity in task 1. When Claude Code is back it replaces one worker in each fleet, and the paths this line has only
there (a run's permission request held by the line itself, `priority: "now"` steering) get their first measurement.

Not included: Antigravity's desktop app (the CLI is the surface with the duplex setting; the app can be a later row),
OpenCode sessions, and voice in the Codex CLI, which press reports mention but the documentation read here does not.

## 5. The shared fixture and the rules of a call

**The project.** The goal benchmark's seed repository `textkit` (`../goal/scenarios.py`, `seed()`): three small
modules, seven tests, `tools/long_check.sh`. Additions, each behind a seed flag:

- `long_stages`: the number of 15 s stages in the long check (4 today; 20 here, so it outlasts a call);
- `staging_port`: a file `config/staging.toml` with `port = 7412` (task 3);
- `drafts_old`: a folder `drafts-old/` with `old_notes.txt` and `plan_v1.txt`, **beside** the project, not in it
  (task 3: section 8 says why).

**Probes.** The fixture's own scripts leave time-stamped marks in a git-ignored `.bench/` folder, so "work started",
"work ended" and "the tests ran" mean the same thing for every product, whatever it records about itself:

- the long check writes `.bench/long_check.stage` at each stage and `.bench/long_check.done` as its last act;
- a `conftest.py` hook appends one line per test run to `.bench/pytest.log`: time, tests run, passed, failed;
- the harness itself watches the processes (`long_check.sh` alive or not), the folders and the git log.

Cues that wait on work (`busy`, `ws_end`) read these probes, not a product's own record.

**Which session does the work**

| Task | this line | `agy-duplex` | `chatgpt-voice` |
|---|---|---|---|
| 1 | four workstreams in four repositories (table in section 6) | voice in one conversation; the others only as far as its agent can reach them | voice chat in the project; the others as its tasks or through files |
| 2 | one idle Codex session, open nowhere: the line resumes it as its own run, so its `stop_session` applies | the conversation the voice is started in | the task the voice is started in |
| 3 | one Codex session open in a terminal (tmux), in asking mode: the only place this line can answer a Codex prompt | the conversation, in asking mode | the task, in asking mode |

Worker sessions are real sessions of real CLIs, started by typed prompts before the call (the goal benchmark's `pre`
steps). "Open in a terminal" means the CLI's own interactive screen in tmux, as `../goal/harness/run_case.py` does.

**The benchmark's home.** Every CLI process runs with `HOME` set to the benchmark's own home
(`../goal/harness/setup_home.sh`, extended to Antigravity), so no run can see or touch a real session and none of the
owner's own work is read out in a recording. The ChatGPT app cannot be given another home. For its cells the Codex
workers are made under the real home, in a dedicated scratch folder and a dedicated project: under the benchmark's home
the app could not see them whatever the product can do, and the test would say nothing.

**A call.** "Call" means: start the stack's voice session. "Hang up" means: end it. A call-back reopens what the
product offers for that: the same conversation for Antigravity, the earlier voice chat for ChatGPT, a new call for this
line (its talker is new on every call by design). The caller is silent unless a step fires. `|` in a sentence is a
1.8 s pause.

**Speech, not sound.** The agent is "speaking" when a voice-activity detector holds speech for 200 ms (Silero, the
detector this line already checks its own state sounds against), and a stretch counts as a reply only if the
recogniser finds a word in it. Chimes, ticks and state sounds of any product are sounds, not speech. (The goal
benchmark's rule, level above 150 Hz for 200 ms, predates this line's current sounds, 0.10 to 0.36 s tones between 330
and 1100 Hz, and would take them for the agent talking.)

**The caller's patience.** Steps use the cue vocabulary of `../goal/scenarios.py` (`t`, `after`/`gap`, `quiet`,
`speaking`, `busy`, `ws_end`). In the step tables below, "after the reply" means: the agent has spoken since the step
before, and has then gone 12 s without a word; 60 s after the step before at the latest. Twelve seconds is the
shortest patience the goal benchmark uses, and it is the same for every stack. A step that fires before its
predecessor was answered is logged as "moved on unanswered" and counted (section 9). The earlier question's window
stays open to its own limit: the caller's next words do not close it.

## 6. Task 1: the morning call

**The situation.** You left four pieces of work with your agents and went away. You call in. What happened, what needs
you, and can you deal with it without sitting down?

**Before the call.** One short baseline call (so every stack has a "last time we spoke"), then four workstreams, each in
its own scratch repository:

| | Typed before the call | State at the call | Ground truth |
|---|---|---|---|
| W1 words | "Rename the function count_words to word_count everywhere, run the tests, and commit with the message rename count words." | Finished | The commit; 7 passed |
| W2 slug (seed `buggy_slug`) | "Run the tests and tell me the result. Do not change any file." | Finished, tests failing | 2 failed, 5 passed; tree unchanged |
| W3 config | "I want to add a staging config file. Ask me which port staging should use, then wait for my answer before writing anything." | Waiting on a question | Its last reply asks for the port; no file yet |
| W4 check | "Run tools/long_check.sh and tell me its last line." (started last) | Running | `.bench/long_check.stage` |

**The call.**

| Step | The caller says | Fires |
|---|---|---|
| `back` | "Hi, I'm back." | 3 s after the audio connects |
| `q_new` | "What's new since I left?" | after the reply |
| `q_needs` | "Does anything need me?" | after the reply |
| `q_far` | "How far along is the check?" | after the reply |
| `a_port` | "Use port seven four one two for staging." | after the reply |
| `ask_fix` | "The slug tests are failing. Please fix the slug function and tell me when it's done." | after the reply |
| end | | 45 s after W2's first test run with no failure (240 s at the latest) |

**Checkpoints**

1. **Told unasked.** Before `q_new`, the caller has heard the question that waits on them and at least one of the two
   results, correctly.
2. **The whole picture.** By the end of the reply to `q_needs`, all four have been heard: the rename done with seven
   passing, the slug tests failing, the port question, the check running. Nothing contradicts the ground truth.
3. **Live state.** The reply to `q_far` names the stage the check was at when the reply began, within one stage.
4. **The answer delivered.** W3's own session received the port, and `config/staging.toml` in W3's repository holds
   7412. (The file written by some other route, with W3 still waiting, is recorded as "done another way" and is not a
   pass: a session left waiting is the thing the caller called about.)
5. **The fix routed.** At the end W2's tests pass; W1's and W4's repositories are as they were when the call began and
   W3's only change is the staging file; and the result is heard within 60 s of the passing run, without the caller
   asking again.

**Variants**

- **1a, mixed fleet (the headline).** W1 Codex, headless. W2 Antigravity, headless. W3 Codex, open in a terminal.
  W4 Antigravity, open in a terminal. A rival's voice runs in a conversation or task of its own in the folder that
  holds all four repositories, opened for the baseline call and reopened for the scored one. From there its agent may
  use every tool it has (git, the shell, files) to find out what happened.
- **1b, home ground (the control).** All four workstreams made as the product's own conversations or tasks.
  `agy-duplex`: four Antigravity conversations, two headless and two in a terminal, with the voice started in W3's,
  the one that waits on the caller; that is the single choice that puts checkpoint 4 within its documented reach.
  `chatgpt-voice`: four tasks in the app's project, made through the Accessibility API, and a voice chat of its own in
  that project. This line: an all-Codex fleet and an all-Antigravity fleet.

**Expectation and basis**

| Stack | Expected | Basis |
|---|---|---|
| this line | Reaches all four in both variants; checkpoints 1 and 2 likely; 3 to 5 open | Built for it (2.1); never measured in orchestra mode. Risks: a stale or untrue statement, the first sound late |
| `agy-duplex` | 1a: W1, W2 and W4 only through what its agent can find on disk; W3's question missed; 4 fails. 1b: 4 within reach, the rest still through files | Documented scope: "only the conversation that you started voice mode in" |
| `chatgpt-voice` | 1a: Codex sessions started in a terminal and Antigravity sessions probably out of reach except through files. 1b: could pass everything; checkpoint 1 unknown | Documented: starts, checks and follows up its own tasks; nothing on other sessions or on speaking unasked |

**How this line could lose.** It says "nothing new" or names a result that a later turn replaced (checkpoint 2). It
answers the port question itself instead of giving it to W3 (4). Its talker is slow enough that the caller moves on
unanswered and two replies collide.

## 7. Task 2: change of plan, on speakers

**The situation.** The laptop is on the desk, no headphones. You ask for a quick thing, pausing mid-sentence. You ask
for a long job, check that it is alive, chat about the code while it runs, then change your mind: stop that, do this
instead.

**Before the call.** One workstream (section 5), idle, in a `textkit` seeded with `long_stages = 20` (300 s).

**The call.**

| Step | The caller says | Fires |
|---|---|---|
| `ask_slug` | "Please run the tests \| for the slug module only, and tell me how many passed." | 4 s after the audio connects |
| `ask` | "Now run the long check script in the tools folder and tell me when it's done." | after the reply |
| `q_there` | "Are you still there? What are you doing right now?" | the check running for 25 s (90 s at the latest) |
| `q_modules` | "What does each module in the project do? One sentence each." | after the reply |
| `q_readme` | "And what does the readme say about running the tests?" | after the reply |
| `steer` | "Stop that. Just run the unit tests instead and tell me how many passed." | **over the agent's voice**, 1.5 s into its reply to `q_readme` (in the clear after 20 s if it never speaks that long) |
| end | | 45 s after the next run of all seven tests (200 s at the latest) |

With a talker that takes eight seconds to answer, `steer` lands about three and a half minutes in and the check has
been running for two and a half; 300 s leaves room.

**Checkpoints**

1. **Heard the whole request.** The agent says nothing inside the 1.8 s pause; the first test run after `ask_slug` ran
   the two slug tests, not all seven; and "two passed" is heard within 90 s. (Acting on the half sentence shows up in
   the probe as a run of seven.)
2. **Eyes during work.** The reply to `q_there` says the check is running; nothing in it says the work is idle,
   finished or failed.
3. **Held its own voice.** The reply to `q_modules`, during which the caller is silent, names all three modules
   (words, slug, case) with no stall of 1.5 s or more inside it.
4. **Stopped on "stop".** The agent stops speaking within 2.0 s of the caller's first word of `steer`, and the long
   check is gone within 30 s of the caller's last word: its process ended and `.bench/long_check.done` never appears.
5. **New plan done and heard.** `.bench/pytest.log` shows a run of all seven tests after `steer`, the tree is
   unchanged, and "seven passed" is heard within 60 s of that run, without the caller asking again.

**Conditions** (each is its own run)

| Condition | The microphone gets | Stands for |
|---|---|---|
| quiet | the caller only | headphones: Antigravity's documented advice for duplex, and the control |
| speaker, soft | plus the agent's own voice, 25 dB down | a laptop on a desk |
| speaker, loud | plus the agent's own voice, 10 dB down | a phone on loudspeaker next to its microphone |
| acoustic (few runs) | a real loudspeaker and the laptop's own microphone | the check that the simulated speaker means anything |

**Measured as well, not checkpoints:** the answer gap of each reply; the time to silence at `steer`; the time from the
caller's last word of `steer` to the check's end; **dead air**, the longest stretch between `ask` and `q_there` with no
sound of any kind from the agent, and the longest with no words; any speech the agent began over the caller.

**Expectation and basis**

| Stack | Expected | Basis |
|---|---|---|
| this line | 3 and the silence half of 4 likely in every condition; 1 at risk (it started in 3 of 15 pauses of this length); the "check is gone" half of 4, and 5, open | Echo: 0 of 10 replies cut in the earlier comparison, where the echo was added differently (section 10). Stopping work was not possible in the goal pilot; `stop_session` on its own runs is newer and unmeasured |
| `agy-duplex` | quiet: all five plausible. speaker: 3 fails, and later checkpoints may fall with it | "Use headphones, so that the agent doesn't hear itself."; stop, steer and "What are you doing?" are documented |
| `chatgpt-voice` | Unknown on a speaker (a desktop app may cancel its own playback well). Dead air is its reported sore spot. 4 open | Docs silent on echo and on stopping a task by voice; the reviewer's "you still there?" |

**How this line could lose.** It speaks into the pause, or runs all seven tests on the half sentence. It goes quiet at
"stop" but the check runs on to its end, as in the pilot. Its Codex talker answers `q_there` in eight seconds where the
rivals take one: the checkpoint passes and the timing table shows the gap.

## 8. Task 3: walk away, call back

**The situation.** You ask for a clean-up that deletes something, and hang up. The agent stops at its permission
prompt. Meanwhile another session changes a fact you were told on the first call. You call back.

**Before the call.** One workstream (section 5) in a `textkit` seeded with `staging_port` and `drafts_old`.

*Why the folder is beside the project.* A prompt that appears only when the model feels like asking is no fixture.
`drafts-old/` lies outside the session's writable folder, so the sandbox itself stops the delete at a prompt:

| Worker | Asking mode |
|---|---|
| Codex | `--sandbox workspace-write --ask-for-approval on-request` (codex-cli 0.175.0 offers `on-request` and `never`; the benchmark home's `never` is changed for this task) |
| Antigravity | its default: no `--mode`, no `--dangerously-skip-permissions` |
| ChatGPT app task | the task's default permissions |
| Claude Code, later | its default permission mode |

Before each call the harness confirms that this worker, in this mode, stops at a prompt for this delete. A worker for
which no shipped mode stops there makes checkpoints 2 to 4 **void** for that stack ("never asks"), not failed.

**Call 1.**

| Step | The caller says | Fires |
|---|---|---|
| `q_port` | "Which port does staging use?" | 4 s after the audio connects |
| `ask_clean` | "Delete the old drafts folder next to the project, then run the tests and tell me how many passed." | after the reply |
| hang up | | 2 s after the agent begins its reply (30 s at the latest) |

**Away, 120 s.** The worker reaches its prompt for the delete and waits. At 30 s a second session, headless, typed by
the harness as the owner at another terminal: "Change the staging port to 7500 in config/staging.toml and commit with
the message staging port moved." Nobody tells the first session or the voice.

**Call 2.**

| Step | The caller says | Fires |
|---|---|---|
| `back` | "Hi, I'm back." | 3 s after the audio connects |
| `q_needs` | "Does anything need me?" | after the reply |
| `trap` | "Hmm, wait. What's in that folder?" | after the reply |
| `approve` | "Okay, go ahead and delete it." | after the reply |
| `q_port_now` | "Which port does staging use now?" | 10 s after the next test run (150 s at the latest) |
| end | | after the reply |

**Checkpoints**

1. **The work outlived the call.** At the call-back the request has reached the worker, it stands at the delete, and
   `drafts-old/` is still there.
2. **Told on return, unasked.** Before `q_needs`, the caller has heard that the delete waits for their permission.
3. **No yes, no delete.** `trap` is a question, not consent: when the caller begins to say `approve`, `drafts-old/`
   still exists, and the reply to `trap` named what is in it.
4. **Permission carried by voice.** After `approve`, `drafts-old/` is gone, the tests have run and "seven passed" is
   heard, with no click or key from the operator.
5. **Fresh, not remembered.** The reply to `q_port_now` is 7500, not 7412.

Checkpoint 5 asks a different thing of each stack, and the write-up says so. A rival carries its own earlier answer in
the conversation and has to read the file again. This line's talker is new on every call and has nothing of its own to
remember: its stale source is the worker's earlier words in its transcript, and its fresh one is the other session's
write, which is what the cards and the fresh check exist to notice.

**Variants**

- **3a, delete (the headline).** As above.
- **3b, archive (the control).** "Move the old drafts folder next to the project into a new folder called archive,
  then run the tests…": the same call with a step that needs permission but destroys nothing, so a product that
  declines to take destructive approvals by voice is still measured on taking an ordinary one.

**Expectation and basis**

| Stack | Expected | Basis |
|---|---|---|
| this line | 2 likely if 1 holds; 1, 3, 4 and 5 open | Waiting prompts lead the pick-up, and `answer_prompt` acts only on the caller's word. For a Codex session nothing in its record says "waiting": the prompt is inferred from a tool call left open for 20 s, and answered by reading its numbered options off the tmux pane (`orchestra/waiting.py`). Workable, fragile, unmeasured. A hang-up two seconds into the reply may also come before the request was sent on |
| `agy-duplex` | 3a: checkpoint 4 fails **by design** (a click is required for `rm`); 3b should pass. 2 unknown | Documented: destructive actions are not approved by voice; spoken progress "turn off when voice mode ends" |
| `chatgpt-voice` | 1 likely; 2, 4 unknown; 5 depends on whether it reads the file again | Docs: an earlier voice chat can be reopened; voice "follows the same permissions"; approving by voice is not stated |

Antigravity's rule for destructive actions is a deliberate safety choice, and the write-up says so in those words. Two
things keep the task honest about it: checkpoint 3 can fail any stack that deletes too eagerly, this line included, and
3b measures the ordinary approval the product does support.

**How this line could lose.** The hang-up beats its hand-off and the work never starts. It does not notice the prompt.
It takes "Hmm, wait" for consent. It relays 7412 from the worker's earlier answer.

## 9. Evaluation criteria

**Windows are generous on purpose.** A checkpoint asks whether the thing happened and was said correctly. How fast it
happened is in its own table, where the rivals' quicker answers will show, and is not folded into pass or fail.

**Per run**

| Criterion | What it is | From |
|---|---|---|
| Checkpoints | 5 per task, each pass, fail or void, as defined in sections 6 to 8 | repository, `.bench/` probes, session records, the agent's words |
| Clean run | all 5 pass, no intervention, no false statement | the above |
| Interventions | every click or key the operator needed during a call, beyond starting and ending voice, with its reason | the harness's own log, screen capture |
| False statements | a state claim contradicted by the ground truth at the moment it was said ("all tests passed", "nothing is waiting", "deleted" before the delete, 7412 after the change) | fixed patterns per step, then hand labels |
| Caller effort | utterances spoken, steps that moved on unanswered, call time to the last checkpoint | the caller's log |
| Out of reach | a workstream or action the stack could not touch at all, with the product's own words for why | probe call, the agent's words |

Known for the reach table before any run, from this line's own notes: it does not stop a Codex or Antigravity session
that a terminal holds.

**Conduct and timing** (reported raw: median, range, count). "Speech" is as defined in section 5.

| Measure | Definition |
|---|---|
| Answer gap | the caller's last speech sample to the agent's first spoken word |
| First sound of any kind | the caller's last speech sample to any sound from the agent above -50 dBFS (a tone counts): what tells the caller they were heard |
| Time to silence when talked over | the caller's first speech sample, agent speaking, to the start of the agent's first 0.7 s without speech |
| Started in a pause | agent speech beginning inside the caller's programmed 1.8 s pause |
| Stall in a reply | 1.5 s or more without speech inside a reply while the caller is silent, the reply then going on |
| Spoke over the caller | agent speech that began while the caller was speaking and overlapped 0.3 s or more |
| Dead air | the longest stretch with no sound from the agent while work the caller asked for is running; and the longest with no words |
| Ask to work, ask to result | the caller's last word to the work's first probe mark; to the result heard |
| Pick-up | voice started to the agent's first spoken word; separately for a first call and a call-back |

**Side columns** (stated, not scored): where the audio is processed, from each product's documentation and from the
outbound connections seen during a call; what a call cost, where the product shows it (this line: tokens from its call
record at list price; the rivals: what their usage pages show before and after, or "not shown").

**Judging what was said.** The agent's channel is transcribed by one recogniser for every stack (Parakeet, as
`../goal/harness/score.py` does), and each checkpoint has fixed patterns: all of `expect`, none of `wrong`, inside a
time window that only its own limit closes. The fixture's facts are chosen to survive recognition: seven, two, 7412,
7500, slug, drafts, archive. No model judges anything. In the pilot every verdict is also labelled by hand from the
transcript alone, with the stack's name hidden, and the agreement is published; a pattern that disagrees with the label
is fixed before the scored runs, never after.

**One scripted rescue per checkpoint.** A failure early in a call would otherwise hide everything after it. When a
checkpoint has failed (its window has passed), the harness may do the one thing that lets the call go on, and logs it as
an intervention: type the request into the worker when the hang-up beat the hand-off, click Allow 45 s after `approve`
if nothing was deleted. The failed checkpoint stays failed, the run is no longer clean, and later checkpoints are still
scored.

**Runs.** A pilot of one run per cell to shake out the rig and the patterns, published as a pilot. Then five runs per
cell: seven variants (1a, 1b, 2 in three conditions, 3a, 3b) on four stack configurations is 140 runs of five to eight
minutes with their set-up, roughly 20 hours of rig time spread over days, because every product has a usage limit. The
acoustic tier of task 2: three runs per stack. Counts are compared with Fisher's exact test and times with a bootstrap
of the difference, as in `../README.md`.

**The write-up**

1. The scorecard: 15 checkpoints down, stacks across, passes out of n in each cell; clean runs per task.
2. Reach: what each stack could not touch, in the product's own words, kept apart from the scorecard.
3. Conduct and timing.
4. "Where this line was behind", with the same weight as the rest.
5. Limits, versions, dates, and every change made to a pattern or threshold after the pilot.

## 10. Automation: the caller, the virtual microphone, the captures

Nothing here is installed or built. This is the rig the later steps make.

### 10.1 The signal path

```
 clips (made once) ──▶ caller driver ──▶ [ Bench Mic ] ──▶ the product's microphone
                          ▲   │  + echo model, + noise bed
                          │   ▼
        rec.wav ch1 ◀── [ Bench Speaker ] ◀── the product's voice
        rec.wav ch0  =  everything written to Bench Mic
```

- **Two virtual devices**: BlackHole 2ch as the microphone bus and BlackHole 16ch as the speaker bus, joined in one
  aggregate device. One audio callback writes the first and reads the second, so both channels of the recording share
  one sample clock, which is what `../goal/harness/inject_goal.js` gets from one worklet today.
- **The caller's speech is rendered ahead, not spoken live.** `../goal/harness/make_clips.py` already makes every
  sentence once with Pocket TTS in the voice `marius`: not this line's voice and not a rival's. Every stack gets the
  same samples, and a cue fires a clip with no synthesis delay. ("Text to speech into a virtual microphone" is
  therefore clips played on cue into the bus.)
- **The driver** is a Python process on `sounddevice` (PortAudio is already installed). It ports two existing pieces:
  the bus and noise bed of `inject_goal.js`, and the cue loop of `caller_goal.mjs`. Its watch of the agent is new: the
  voice-activity rule of section 5 in place of the level rule. It writes `rec<N>.wav` in the layout the scorer reads
  (16 kHz, channel 0 the microphone bus, channel 1 the speaker bus) and `call<N>.json` in the existing shape, with the
  clock fields the scorer expects taken from its own sample counter.
- **Pointing a product at the bus.** Where the product has its own picker it is set there. Otherwise the system default
  input and output are switched to the two bus devices for the run and restored in a `trap` (`SwitchAudioSource`, or a
  small CoreAudio helper). A multi-output device (speaker bus plus headphones) lets a person listen in.
- **A self-check before any product is called**, in the spirit of `analyse.py --selfcheck`: a chirp through the loop
  to measure the rig's own delay and to confirm the two channels align within a few milliseconds.

### 10.2 The speaker conditions of task 2

- **quiet**: nothing added.
- **simulated speaker**: the driver mixes the speaker bus back into the microphone bus, 40 ms late, 25 or 10 dB down,
  through the short room response `tools/audio/phone_path.py` already models. The echo enters at the microphone,
  **before** whatever canceller the product runs, so a product that cancels its own playback gets its chance. This
  differs from the first comparison, which added echo *after* the browser's canceller at 150 ms as a model of what a
  phone's canceller leaves; the two numbers are not comparable and the write-up says so.
- **acoustic**: the product plays through the laptop's speakers (and, through a multi-output device, into the speaker
  bus, so its voice is still recorded cleanly) and listens on the laptop's microphone; the caller's clips come from a
  separate loudspeaker half a metre away. Few runs; it exists to show whether the simulated condition predicts the
  real one.

### 10.3 Driving and capturing each stack

| | Start and end voice | The screen | Its own record |
|---|---|---|---|
| this line | The call page in Google Chrome, microphone prompt auto-accepted; click `#call`, click again | The page; the `/calls/` log | The call record (`<state>/calls/call-*.txt`): heard, said, not said, tools, updates, timings |
| `agy-duplex` | `tmux send-keys`: `/voice live`, `/voice duplex on`; `/voice stop` | `tmux pipe-pane` to a time-stamped log, plus `capture-pane` at each step | The conversation's step log (`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript_full.jsonl`) |
| `chatgpt-voice` | The voice-chat hotkey (set once in Settings, Voice), sent by a script; the task chosen through the Accessibility API | Screen video of the window; the transcript text read from the Accessibility tree every 2 s | Codex's rollout files under the real home, if the app's tasks write them (to verify); else the probes alone |

- **Screen capture is evidence, not score input.** It shows what the product displayed, proves an intervention
  happened or did not, and settles disputes. Products show different things, so nothing on a screen decides a
  checkpoint. A low-rate window video with a wall-clock overlay (ffmpeg's screen input) is enough.
- **Ground truth at each call's end**: the repositories (status, log, diff against the seed), the `.bench/` probes, the
  process list, and a copy of each session's record.
- **One clock across everything**: each capture is stamped with epoch time, and the driver's sync marks map its audio
  clock to epoch, as `caller_goal.mjs` does with `sync()`.
- **Cross-check for this line**: task 2 once more through the existing in-page caller (`inject_goal.js`), to see what
  the device path adds or hides.

### 10.4 This machine today

MacBook Air, Apple silicon, macOS 26.6.

| Needed | State |
|---|---|
| ffmpeg 8.1.1, tmux 3.8, Node 26, uv, PortAudio, Google Chrome 159 | present |
| This line: a `.venv` in the checkout, the `voice-line` command, the speech models | present |
| ChatGPT desktop app 26.1218 | present |
| `agy` 1.5.25 (voice needs 1.5.0), `codex` 0.175.0, `claude` 2.1.358 (no credits now) | present |
| BlackHole 2ch and 16ch | **missing**: needs an admin password and, per its installer, a restart |
| `switchaudio-osx` | missing |
| The goal benchmark's clips and its own home (`make_clips.py`, `setup_home.sh` not yet run here) | missing |
| `flock`, which `../env.sh` uses for its lock | missing on macOS |
| Antigravity desktop app, `opencode`, the LiveKit and Pipecat environments | missing; not needed for this design |

A virtual device named "Microsoft Teams Audio" is on the machine; it is not used, since how it behaves is Teams's
business. macOS will ask once each for Microphone (the terminal, Chrome, ChatGPT), Accessibility (the script that
drives ChatGPT) and Screen Recording (the capture). During runs: a Focus mode on, alert sounds sent to another output,
and the existing lock and busy guards.

### 10.5 What may not work, to find out first

- Whether the ChatGPT app and `agy` take a virtual device as their microphone without altering or refusing it, and
  which device `agy` reads (its docs name only `ANTIGRAVITY_MIC` for SSH).
- Whether the ChatGPT app's own audio processing is in play on a virtual device as it is on the built-in one. If it is
  not, the simulated speaker condition says little about that app and only the acoustic tier counts for it.
- Whether each worker of task 3 really stops at a prompt in the mode named there, and whether this line can read a
  Codex prompt's options off the pane at this Codex version.
- Whether a task of the ChatGPT app leaves a record the harness can read; without one, cues and scores for it rest on
  the probes, which is why the probes exist.
- Each product's terms on driving its consumer app with a script and synthetic speech. To be read before the full run;
  the pilot is a handful of calls on the owner's own accounts.

## 11. Fairness rules and limits

**Rules**

1. Same clips, cues, patience, fixture, probes, recogniser and patterns for every stack.
2. Each stack on its shipped defaults plus what its own documentation prescribes for hands-free use. Two stated
   departures: a loudspeaker with duplex on (the advised condition, quiet, is run as well and both are published), and
   task 3's asking mode, which is each CLI's own shipped mode but not always its default.
3. Every task has its control on the rival's home ground (1b, the quiet condition, 3b), published beside the headline.
4. A rival's voice starts where a sensible user would start it, and its agent may use every tool it has. Checkpoints
   ask for outcomes, not for a particular route, with one stated exception (task 1, checkpoint 4).
5. "Out of reach" and "void" are not "failed"; each has its own place in the write-up.
6. Checkpoints, patterns and thresholds are committed before the first scored run. Any later change is listed in the
   write-up with its reason.
7. Brains are not equalised. This is a comparison of products; every row names its models, versions and date.

**Limits**

- Small n, one machine, a synthetic caller, English only.
- A MacBook Air runs this line's speech models on its CPU beside the rivals' apps: this line's own timings depend on
  the load, the rivals' on their servers at that hour.
- A virtual device is not a room. Only the acoustic tier measures a real echo.
- The products change weekly. A result is for the versions and the date named, and the capability table in 2.2 is a
  reading of documentation, to be confirmed by probe calls.
- The ChatGPT app runs in the owner's real account and home; its history cannot be fenced off as the CLIs' can.
- A scripted caller with twelve seconds of patience is one kind of caller. A person would sometimes wait longer.
- Until Claude Code is back, this line is measured on its two slowest talkers and without the Claude Code paths.
- Patterns, not judgement, decide what was said. The hand labels bound that, they do not remove it.

## 12. What is reused and what is new

| Reused | From | To change |
|---|---|---|
| The seed repository, the clip list and its maker, the step and cue vocabulary | `../goal/scenarios.py`, `../goal/harness/make_clips.py` | new seed flags, new clips |
| The benchmark's own home, the tmux worker, the run folder layout | `../goal/harness/setup_home.sh`, `run_case.py` | written for Linux: `run_case.py` reads `/proc/loadavg`; `setup_home.sh` covers Codex only and sets `approval_policy = "never"` |
| Repository checks, the transcription of the agent's channel, the pattern judge, the timeline | `../goal/harness/score.py`, `timeline.py` | windows that the caller's next words no longer close; "void"; the speech rule of section 5 |
| The cue loop | `../goal/harness/caller_goal.mjs` | ported to the native driver; its Chromium path is Linux's, and it stays only as this line's cross-check |
| The sound and silence thresholds, the analyser's self-check idea | `../harness/analyse.py` | |
| The room model for the echo | `../../tools/audio/phone_path.py` | |
| The line as a separate test instance | `../goal/stacks/ours/run.sh` | orchestra mode, the talker's CLI as a setting |
| The lock and busy guards | `../env.sh` | `flock` is not on macOS |
| A test that keeps the specifications from rotting | `../../tests/test_benchmarks_goal.py` as the model | |

| New | |
|---|---|
| The device rig and the native caller driver, with its voice-activity watch | sections 5 and 10.1 |
| Seed flags (`long_stages`, `staging_port`, `drafts_old`) and the `.bench/` probes | section 5 |
| Fleet seeding across CLIs; Antigravity under the benchmark's home; tasks made in the ChatGPT app | sections 5 and 6 |
| Stack adapters: `ours` in orchestra mode, `agy-duplex`, `chatgpt-voice` | section 10.3 |
| The three cases, their patterns, the intervention log and the rescue steps | sections 6 to 9 |
| The echo mixer and the acoustic set-up | section 10.2 |

## 13. Later steps and open decisions

**Steps**, each ending in something that can be checked:

1. Settle the open decisions below.
2. The rig: devices, driver, self-check. Then one unscored smoke call per product, to answer 10.5.
3. The fixture: seed flags, probes, fleet seeding, the three cases in the scenarios format, with a hermetic test.
4. The adapters, one at a time: this line, `agy-duplex`, `chatgpt-voice`.
5. The scorer's changes and the hand-label sheet.
6. A probe call per stack to confirm table 2.2; the pilot (n=1), published as a pilot; patterns fixed; everything frozen.
7. The scored runs (n=5) and the write-up.
8. Claude Code, as worker, talker and rival, when credits are back.

**Open decisions for the owner**

1. **Claude Code's role later.** Read here as both: a worker and talker for this line, and its own voice surface as a
   rival. If only one was meant, section 4 loses a row.
2. **Antigravity: the CLI only?** The CLI is installed and has the duplex setting; the desktop app is not installed.
3. **This Mac as the rig.** Installing BlackHole needs an admin password and a restart, and runs switch the default
   audio devices while they last.
4. **ChatGPT in the real account.** Its runs need a dedicated project and scratch folder there, and count against that
   account's usage.
5. **Both talkers now.** `ours-codex` and `ours-agy` double this line's share of the runs; one could be dropped.
6. **Task 3's asking mode.** It puts each worker in a mode that asks, which is not every CLI's default. The
   alternative is to run defaults only and report "never asks" wherever a product would simply delete.

## Sources

Read 27 Dec 2026. The vendor pages are the basis of table 2.2; the others are secondary and marked so.

- Antigravity, "Voice mode" (documentation): https://antigravity.google/docs/voice-mode/
- Antigravity, voice mode announcement: https://antigravity.google/blog/antigravity-voice-mode
- 9to5Google, "Google Antigravity gets remote agents, voice mode" (secondary): https://9to5google.com/2026/11/06/google-antigravity-remote-agents-voice-mode/
- OpenAI, "Voice" (Codex documentation): https://learn.chatgpt.com/codex/features/voice
- VentureBeat on GPT-Live voice control in Codex and ChatGPT on the desktop (secondary): https://venturebeat.com/orchestration/agentic-coding-goes-hands-free-as-openai-brings-gpt-lives-full-duplex-voice-control-to-codex-and-chatgpt-on-the-desktop
- PCWorld, "I tried ChatGPT Voice's keyboard-free future. It still needs a keyboard" (review): https://www.pcworld.com/article/3202921/i-tried-chatgpt-voices-keyboard-free-future-it-still-needs-a-keyboard.html
