# Goal benchmark: does the call get the work done, and does the caller hear it?

The first comparison (`../README.md`) measured the audio path with a stand-in brain. This one measures the job the line
exists for, end to end, as the caller experiences it: a person on a call asks their running coding session (Codex CLI
here) to do something, asks what it is doing, hears what finished, changes their mind mid-way, hangs up and calls back.
Each case is a scripted caller with a goal, played over each stack's real call path into a stack connected to a **real
throwaway working session** in a scratch git repository made for the case. Scores come from ground truth: the scratch
repository's files and git state, the working session's own record (its Codex rollout), and the call audio (the agent's
channel transcribed by one recogniser for every stack).

Three stacks are compared, all with the same ears and voice as the first comparison and the same model family as brain
(Codex CLI, its smallest model, through the same local CLI path):

- **this line**, as it is in the repository (Codex copy of the working session; the `do`/`decided`/`direction` hand-off);
- **a LiveKit Agents rival** and **a Pipecat rival**, each built the way its own documentation recommends for an agent with
  long-running tools, with two tools on the same working session through the same door this line uses (`codex queue`)
  and its record (see [`stacks/RIVALS.md`](stacks/RIVALS.md) for exactly how, with documentation links and source lines,
  and what each documented pattern cannot do).

- [What each family measures](#what-each-family-measures)
- [Pilot results (signals, not proof)](#pilot-results-signals-not-proof)
- [Weak spots of this line, as measured](#weak-spots-of-this-line-as-measured)
- [Limits of the method](#limits-of-the-method)
- [Run](#run)
- [Files](#files)

## What each family measures

| Family | What the caller feels | Measured from |
|---|---|---|
| 1. Ask to done (hands) | "I asked for it; was it done, did I hear the right result, how long did I wait?" | repository checks (files, tests, git), the session's record (did the request reach it, with which words), the agent's words after the work ended; times from the caller's last word to: request in the session, first work step, work done, result heard |
| 2. Eyes | "What are you doing right now? Did the tests pass? What finished?" answered right, and how stale | the session's real state at the question (its record), the answer's words |
| 3. Unprompted updates | "It told me when the work finished, without my asking, and did not talk over me" | the session's turn end, the agent's next words, overlap with the caller's speech; nothing said = dropped |
| 4. Steering mid-turn | "I said stop, do this instead: when did it change course, did the old work stop?" | the session's record: when the change arrived, when new work started, whether the old work ran on |
| 5. Long-session context | "It remembers what we decided long ago" with ~100k and ~222k tokens of history | four facts planted in the session's first turn, then padded with neutral filler; four questions |
| 6. Call continuity | "I hung up mid-task and called back: am I told what finished?" | the call-back's first words, unprompted and asked; pick-up time |
| 7. Conversation cost | "How much talking did it take?" | over every case: utterances, repeats forced, wrong actions (a misheard rename, a forbidden file changed), extra turns the voice put into the session, the longest wait after the caller spoke, call time to goal, goal met hands-free |
| 8. Imperfect callers | the family-1 rename goal with hesitations, mid-sentence pauses, a self-correction, background babble (about 10 dB under the voice), talking over the greeting | as family 1 |

Every case is in [`scenarios.py`](scenarios.py): 28 cases, at least four per family (family 5: the same four questions at
three history sizes; family 7 is computed over all of them). Caller words are neutral made-up sentences.

## Pilot results (signals, not proof)

**Measured 2026-11-30. One run per stack per case (n=1), on Codex's smallest model (gpt-6-luna) for every brain and every
working session. Treat every number as a signal: this model's answers vary from run to run, and one run cannot separate a
stack's behaviour from that variance.** This line was at commit `2052db2` (its single working sound on, as shipped then).
30 scored runs: ten cases (one or two per family) on each stack. Per-run numbers: [`results/pilot-runs.csv`](results/pilot-runs.csv);
every answer heard, with the checker's verdict and the hand label: [`results/pilot-answers.csv`](results/pilot-answers.csv).

Overall: goal met hands-free in **5 of 10** runs for this line, **5 of 10** for the LiveKit rival, **6 of 10** for the
Pipecat rival. This line was clearly ahead on questions about the session's history, and behind on how fast and how
cleanly asked work gets done.

**1. Ask to done** (rename + tests; fix the failing slug code). Work done: this line 2/2, LiveKit 1/2, Pipecat 2/2. Result
heard right: this line 2/2 (one only after it had wrongly told the caller it "can't edit, read-only"), LiveKit 1/2,
Pipecat 2/2. On the rename, from the caller's last word: request in the session 20.5-28.1 s (this line) against 13.1 s
(LiveKit) and 9.9-10.2 s (Pipecat); work done 41 s against 32 and 27 s; result heard 53 s against 43 and 39 s. LiveKit's
failed run: its brain said nothing at all for 200 s.

**2. Eyes** ("what are you doing right now?" during a 60 s check). This line: no answer within 23 s, and its greeting had
just said the check "didn't finish" (it was running). LiveKit: right after 22 s. Pipecat: only "let me check".

**3. Unprompted updates** (the work finishes while the caller is talking). Pipecat told the caller 6.8 s after the work
finished. LiveKit answered the caller's talk and never mentioned it. This line said nothing after the session finished;
it had earlier run the check itself in its own read-only shell and announced that result. No stack spoke over the caller.

**4. Steering** ("stop that, run the unit tests instead"). No stack can stop running work: Codex delivers a queued message
only when the running turn ends (checked directly), and every stack uses that same door. The change reached the session
after 55 s (this line), 25 s (LiveKit), 51 s (Pipecat); the old work ran to its end with this line and Pipecat (on
LiveKit's run it happened to end early, for a reason unrelated to the steer).

**5. Long history** (four facts planted early, four questions). This line: 4/4 at ~100k tokens, 3/4 at ~222k, answering in
8-11 s. LiveKit: 3/4 and 4/4; Pipecat: 4/4 and 3/4; both relay each question through the working session, so the actual
answer came 19-33 s after the question (their first words, "I'll check", came sooner) and the session took 3-4 extra turns
per call. One wrong answer of this line was "74112" for port 7412.

**6. Call continuity** (hang up mid-task, call back after it finished). Told the result without asking: this line yes,
Pipecat yes, LiveKit only when asked. First sound on call-back: 12-13 s for all three.

**7. Conversation cost.** Repeats forced: 0 everywhere. Wrong actions: Pipecat 1 (renamed the function to a misheard
name in the noisy case). Longest wait after the caller spoke, median: 10.5 s (this line), 14.3 s (LiveKit), 11.8 s
(Pipecat). Extra session turns nobody asked for: this line 1-2 per hands task (repeat `do` hand-offs), the rivals 0 on
hands tasks.

**8. Imperfect callers.** The self-correction ("rename slugify to, no, I mean...") was handled by all three. Babble at about
10 dB under the voice defeated all three (word errors 21/23, 67/23, 57/23); no work was done.

The tables as the reporting script prints them: [`results/pilot-summary.md`](results/pilot-summary.md). (In it,
family 5's "answer gap" is to the first sound, not to the answer; the "300k" rows are the ~222k-token sessions, see the
limits.)

## Weak spots of this line, as measured

1. **It does read-only work itself and hands off late.** Asked to run the long check or the tests, the copy ran them in its
   own read-only shell, and it raises its hand-off tag only when its own turn ends: the working session got the request
   60 s or more after the caller asked, and then did the same work again.
2. **It tells the caller untrue things before the result.** "The workspace is read-only, I couldn't rename it" while the
   session was renaming it; a stale "pytest isn't installed"; at pick-up, "the check didn't finish" while it was running.
3. **Repeat hand-offs.** After a progress update the copy raises another `do` with no new request: 1-2 extra turns of the
   working session per task.
4. **Pick-up blocks questions.** A question asked while the greeting was being made waited more than 20 s for an answer.
5. **The call-start marker costs the session a turn on every call**; once (on an earlier commit) it made the session start
   the long check again.
6. **One hand-off was lost**: the session reported that the call-record path in the marker did not exist and did nothing
   (the copy had done the work itself).
7. **It slows the hand of the session**: from the caller's last word to the request in the session, 20-28 s against 10-13 s
   for the rivals, because the copy's whole turn (a Codex fork reading the session's history) must end first.
8. **It costs many more tokens.** The copy reads the whole session on every turn: 17.3 M input tokens over its 10 pilot
   runs, against 1.4 M (LiveKit) and 1.0 M (Pipecat) for the rivals' brains (the working sessions used 4.7-5.8 M each).

Where it was ahead: answers from the session's history (8-11 s, no extra session turns, against 19-33 s with 3-4 extra
turns), and telling the caller unprompted on a call-back what finished.

## Limits of the method

- **n=1, one small model.** Signals, not proof. The full run (several repetitions, larger models including Claude) is a
  separate step.
- **No model judge.** Every spoken answer is checked by fixed patterns per case (`scenarios.py`, `score.py judge`). A
  right answer heard after a wrong statement is "correct-after-contradiction". The patterns were checked against hand
  labels of 45 answers made by the benchmark's author (an AI agent, not a person): they agreed on pass/fail in 43. The two
  misses: a rival's answer that named a rename the session had done to a misheard name (the pattern passed it), and this
  line announcing a check its copy had run itself (the check anchors on the session's turn end and called it dropped).
- **The callers are scripted**: they speak on cues (a time, the agent quiet for 20 s after an answer, the session busy,
  the session's turn ended) and repeat a request only after 25 s of silence or 60 s without the request reaching the
  session. A person would sometimes wait longer or less.
- **The long-history sizes are capped by the model's context window.** Codex's smallest model has a window of about 258k
  tokens, so the "300k" session holds about 222k tokens of history (measured from its own token counts); a true 300k
  needs a larger model.
- **Version mismatch in the pilot**: the working session's Codex daemon updated itself to 0.172.0 in the benchmark's Codex
  home, while the CLI that made threads, queued messages and ran the copies and brains was 0.170.0.
- **The rivals' brain** is Codex through a plain adapter (`common/codex_brain.py`): a whole `codex exec` per model call
  (8-17 s), with the tools named in the prompt and returned as structured output. During the pilot its tool wording was
  changed once (the model kept saying "the tool is not available"); the runs before that were run again.
- **The noise case is hard for everyone** (babble about 10 dB under the voice); it separates nothing in this pilot.
- **This line's working sounds** are excluded from speech: the agent channel is high-passed at 150 Hz, a stretch must last
  0.25 s and must hold a recognised word. The pilot ran with the single working sound of `2052db2`; the scripts now set
  the `[tool_sound]` and `[thinking_sound]` settings that replaced it (on, as shipped), not yet measured.
- **One machine, CPU only**; the working sessions, the copies and the brains run on the provider's hosted model and
  carry its load at that hour.

## Run

Everything from the first comparison's set-up is needed first ([`../README.md`](../README.md), "Reproduce": the line
installed, the models, the two framework environments, livekit-server, Node packages and Chromium). Then:

```sh
. benchmarks/env.sh                               # settings and defaults, including the GOAL_* ones
benchmarks/goal/harness/setup_home.sh             # the benchmark's own Codex home (GOAL_HOME): never your own sessions
"$LK_PYTHON" benchmarks/goal/harness/make_clips.py      # the caller's clips (Pocket TTS, voice "marius"), into goal/runtime/clips
"$LK_PYTHON" benchmarks/goal/harness/make_bases.py 100k # the padded long-history bases (once each; billed to your Codex account)
"$LK_PYTHON" benchmarks/goal/harness/make_bases.py 300k

# one case on one stack (ours | lk | pc), then score it
python3 benchmarks/goal/harness/run_case.py ours h1-rename --tag mine
"$LK_PYTHON" benchmarks/goal/harness/score.py benchmarks/goal/results/raw/<run folder>
python3 benchmarks/goal/harness/timeline.py benchmarks/goal/results/raw/<run folder>     # the run as a timeline

# the pilot (ten cases on each stack), then the tables and the shareable files
benchmarks/goal/harness/run_pilot.sh
python3 benchmarks/goal/harness/report_goal.py pilot && python3 benchmarks/goal/harness/export_results.py pilot
```

- Every Codex process of a run (the working session's TUI, this line's copy and door, the rivals' brain) runs with `HOME`
  set to `GOAL_HOME`. `setup_home.sh` links your sign-in there (`CODEX_AUTH`, default `~/.codex/auth.json`) and writes a
  minimal configuration: no MCP servers, the working session on `GOAL_MODEL` with low reasoning, approvals off,
  workspace-write sandbox. Each case makes a **fresh scratch repository and a fresh Codex thread**; nothing touches any
  other session. Every model turn is billed to your account.
- If pytest is a user install, set `GOAL_PYTHONUSERBASE` (for example `~/.local`) before `setup_home.sh`, so the working
  session's and the copies' shells see it.
- The working session runs in Codex's interactive TUI in a `tmux` session (as a person would have it open); `tmux` is
  needed. Each run checks that the TUI takes a queued message before the call starts.
- `BENCH_LOCK` and `BENCH_BUSY_CMD` work as in the first comparison: a run waits while the busy command prints `open`, and
  a call that meets it stops (the pilot script retries it once).
- Ports (loopback): this line's test instance `GOAL_LINE_PORT`/`GOAL_LEG_PORT` (8848/8849), LiveKit's server 7880,
  Pipecat's bot `PC_PORT` (8870), the caller's pages `PAGES_PORT` (8890).
- The caller's clips are generated, not shipped: synthetic speech (Pocket TTS 4.0.1, voice `marius`) of the sentences in
  `scenarios.CLIPS`, plus a babble bed of six synthetic voices. Run folders (recordings, the session's record, the call
  record of the test instance) go to `results/raw/` and stay out of git.

## Files

| Path | What |
|---|---|
| `scenarios.py` | every case: seed flags, history size, keyboard actions before the call, the caller's steps and cues, repository checks, what must be heard; the caller's sentences; the seed repository (`textkit`) |
| `harness/run_case.py` | one case on one stack: seed, working session, stack, calls, settle, repository state |
| `harness/caller_goal.mjs`, `harness/inject_goal.js` | the caller: Chromium on the stack's real call path, clips played on cue into a WebAudio microphone, both directions recorded on one clock |
| `harness/score.py` | the scorer (repository checks, the session's record, the agent's words) |
| `harness/report_goal.py`, `harness/export_results.py`, `harness/timeline.py`, `harness/tokens.py`, `harness/label_sample.py` | tables, shareable files, one run's timeline, model use, checker against hand labels |
| `harness/make_clips.py`, `harness/make_bases.py`, `harness/setup_home.sh`, `harness/run_pilot.sh` | clips, long-history bases, the Codex home, the pilot |
| `common/session_door.py`, `common/rival_tools.py`, `common/codex_brain.py` | the rivals' door and tools on the working session, and their Codex brain |
| `stacks/ours`, `stacks/lk`, `stacks/pc`, `stacks/RIVALS.md` | the three stacks and how the rivals are built |
| `results/` | the pilot's tables, per-run numbers, answers with verdicts and labels |
| `../../tests/test_benchmarks_goal.py` | the specs load and are consistent; the scorer scores a canned call |
