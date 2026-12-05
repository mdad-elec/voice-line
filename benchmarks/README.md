# Benchmarks: the voice line against LiveKit Agents and Pipecat

The first comparison of this line with two open voice-agent frameworks, LiveKit Agents and Pipecat, measured on
2026-11-30. It measures the **audio path**: turn-taking, interruptions, echo, pauses, hearing, and cost. Every stack got
the same speech recogniser, the same voice and the same **stand-in brain** (no AI model), so the differences are in how
each stack handles the call, not in what an AI answers. A second part runs this line alone with real models.

It does **not** measure whether a spoken request reaches the working session and gets done, or whether the caller hears
what finished: that is the goal-level benchmark in [`goal/`](goal/README.md) (with a first pilot, n=1 per case).

In the tables and CSVs, **"N (ours)" is this voice line** (the stack's short name during the comparison).

- [Latest results (3-4 Dec 2026)](#latest-results-3-4-dec-2026)
- [Results (30 Nov 2026)](#results)
- [Second part: this line with real models](#second-part-this-line-with-real-models)
- [Weak spots found in this line](#weak-spots-found-in-this-line)
- [What this does not show](#what-this-does-not-show)
- [How it was measured](#how-it-was-measured)
- [Versions and hardware](#versions-and-hardware)
- [Which code of this line was measured](#which-code-of-this-line-was-measured)
- [Reproduce](#reproduce)
- [Files](#files)

## Latest results (3-4 Dec 2026)

Same harness, sessions, analyser, thresholds and stand-in brain (first word at 0.3 s) as the first comparison below. The
rivals were run again on 3 Dec at the same versions and defaults. This line was measured on 3 Dec at commit `cb567f1`
and again on 4 Dec at commit `2b10067` (on `main` since), with the echo sessions repeated six and seven times and the
long-turn session twice (the run whose recording aligned is the one counted). Verdicts use a
noise band: the larger of a bootstrap of the difference and the rival's own drift between the two days; counts use
Fisher's exact test.

| Measure | this line | LiveKit Agents | Pipecat | Verdict |
|---|---|---|---|---|
| Own voice back at -25 dB: replies stopped or cut short | **0 of 10, in each of 6 runs** | 10 of 10 | 10 of 10 | ahead of both |
| Own voice back at -10 dB: replies stopped or cut short | **0 of 10, in each of 7 runs** | 10 of 10 | 10 of 10 | ahead of both |
| Time to silence when talked over, median (3 Dec) | **0.47 s** | 0.66 s | 0.48 s | ahead of LiveKit, on par with Pipecat |
| Answer gap, short turns, median | **1.90 s** | 1.92 s | 1.92 s | on par |
| Answer gap, long turns, median | 2.10 s | 2.21 s | 1.88 s | on par with LiveKit, behind Pipecat |
| Word errors handed to the brain, long turns | 1.9 % | 1.8 % | 1.9 % | on par |
| Silence after background babble before going on, median (3 Dec) | **3.6 s** | 4.1 s | 8.6 s | ahead of both |
| Call connected to first sound, median | 1.07 s | 0.92 s | 1.14 s | behind LiveKit |
| Memory in a call (PSS, 3 Dec) | 2.9 GB | 4.0 GB | 2.2 GB | behind Pipecat |
| CPU while speaking (3 Dec) | 1.30 cores | 1.17 cores | 0.80 cores | behind both |

"Stopped or cut short" means a silence of 1.5 s or more inside the reply, or a reply ending more than 1.5 s before the
stack's median clean reply. Where this line is behind: long-turn answers against Pipecat, the first sound after the call
connects, CPU and memory while speaking, and a cold start of about 12 s to the first sound. The echo was added after the
browser's own echo canceller, and all numbers come from one CPU-only machine with synthetic callers; see
[What this does not show](#what-this-does-not-show).

**Cost of the orchestrator in use** (the line's own call records, 5 Dec 2026, 44 spoken answers on Claude Code's Opus
5.5 at list prices): about $0.04 per spoken answer, with 97 % of the input tokens read from the prompt cache; 75 % of
the answers needed no tool call. A small sample from one user; it measures cost, not whether the answers were right.

## Results

**Where this line was better**

- **Its own voice coming back into the microphone.** With the agent's voice leaking back at -25 dB or -10 dB, this line
  never stopped itself (0 of 20 replies). LiveKit and Pipecat stopped themselves in every reply (20 of 20 each), for about
  4 to 5 s each time. (This echo was added after the browser's own echo canceller; see the limits.)
- **Waiting through mid-sentence pauses.** With the caller silent for 1.2 to 1.6 s mid-sentence, this line started
  talking 0 of 7 times; LiveKit 4 of 7, Pipecat 3 of 7. For 1.6 to 2.2 s pauses: this line 3 of 15, LiveKit 15 of 15,
  Pipecat 15 of 15.

**Where this line was worse**

- **Slower to answer.** Short turns: 2.32 s (median) against LiveKit 1.93 s and Pipecat 1.92 s. Long turns: 2.41 s against
  2.22 s and 1.91 s. Its slowest long-turn answer took 3.54 s; LiveKit's 2.35 s, Pipecat's 2.03 s.
- **Slower to stop when talked over.** It goes quiet 0.71 s after the caller starts (median; slowest 2.13 s). LiveKit
  0.61 s (slowest 0.75 s), Pipecat 0.53 s (slowest 0.61 s).
- **Lost words once.** In 1 of 30 long turns it started answering during a pause, then kept pausing and resuming its
  voice over the caller for 17 s; the 55 words said in that time never reached the brain. LiveKit and Pipecat lost no
  words in long turns.
- **Heavier and slower to start.** In a call it uses 3.0 GB of memory (Pipecat 2.2 GB) and 1.24 CPU cores while speaking
  (Pipecat 0.81). From launch to the first sound of the first call: 11.9 s, LiveKit 12.1 s, Pipecat 8.9 s.
- **More word errors on broken and noisy speech** with the same recogniser: 5.3% and 16.5%, against LiveKit 3.9% and
  14.2% and Pipecat 2.8% and 13.6%.

**About equal**

- Missed answers: none for any stack (0 of 132 finished turns each).
- Every talk-over was honoured by every stack (30 of 30; Pipecat 29 of 29).
- Time to first sound after the call connects: this line 1.12 s, LiveKit 1.03 s, Pipecat 1.12 s.
- Hearing short sentences: 0.8% word errors for all three. One short real phone recording (not distributed, 128 words):
  this line 0%, LiveKit 0%, Pipecat 1.6%.
- Background babble (other voices) stopped all three in 8 of 8 replies; this line was silent 3.9 s (median) before going
  on, LiveKit 4.2 s, Pipecat 8.4 s. Street noise and keyboard stopped none of them.

### Charts

All three stacks on one scale in each chart; the counts are on the rows. The numbers are in
[`results/summary/`](results/summary/) and in the table below.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/answer_gap-dark.svg">
  <img alt="Answer gap, short and long turns, median and slowest, for this line, LiveKit Agents and Pipecat" src="charts/answer_gap.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/barge_in-dark.svg">
  <img alt="Time to silence when the caller talks over the agent, median and slowest, three stacks" src="charts/barge_in.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/echo-dark.svg">
  <img alt="Share of replies stopped when the agent's own voice leaks back at -25 and -10 dB, three stacks" src="charts/echo.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/pauses-dark.svg">
  <img alt="Share of trials where the agent started talking in a mid-sentence pause, by pause length, three stacks" src="charts/pauses.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/memory-dark.svg">
  <img alt="Memory in a call while the agent speaks, three stacks" src="charts/memory.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/cpu-dark.svg">
  <img alt="CPU cores in a call, silent and speaking, three stacks" src="charts/cpu.svg">
</picture>

### The numbers (stand-in brain; counts in brackets)

| Measure | This line | LiveKit Agents | Pipecat |
|---|---|---|---|
| Answer gap, short turns: median / 90% / slowest | 2.32 / 2.44 / 2.53 s (32) | 1.93 / 2.02 / 2.14 s (32) | 1.92 / 2.03 / 4.61 s (32) |
| Answer gap, long turns (22-38 s) | 2.41 / 2.90 / 3.54 s (28) | 2.22 / 2.30 / 2.35 s (27) | 1.91 / 1.98 / 2.03 s (24) |
| Answer gap, turns with background noise under the speech | 2.76 / 3.05 / 3.14 s (16) | 2.23 / 2.61 / 2.67 s (16) | 2.41 / 2.65 / 4.57 s (16) |
| Answer gap, one short real phone recording (not distributed) | 2.50 s median (4) | 2.27 s (4) | 1.88 s (4) |
| Started talking inside a long turn (natural pauses 0.4-2.1 s) | 2 of 30 | 3 of 30 | 6 of 30 |
| Started talking in a mid-sentence pause of 0.5-0.8 / 0.8-1.2 / 1.2-1.6 / 1.6-2.2 / 2.2-2.8 s | 0/7, 0/12, 0/7, 3/15, 9/9 | 0/7, 0/12, 4/7, 15/15, 9/9 | 0/7, 0/12, 3/7, 15/15, 8/9 |
| Never answered within 5 s | 0 of 132 | 0 of 132 | 0 of 132 |
| Talked over: time to silence, median / 90% / slowest | 0.71 / 1.02 / 2.13 s (30) | 0.61 / 0.71 / 0.75 s (30) | 0.53 / 0.60 / 0.61 s (29) |
| Talked over: not honoured | 0 of 30 | 0 of 30 | 0 of 29 |
| "Mm-hm / okay / yeah / right" while it speaks: it stopped | 8 of 12 | 12 of 12 | 8 of 12 |
| Own voice back at -25 dB: reply stopped or cut short | 0 of 10 (held 0.7 s in 9) | 10 of 10 (4.1 s silence) | 10 of 10 (4.7 s silence) |
| Own voice back at -10 dB: reply stopped or cut short | 0 of 10 | 10 of 10 | 10 of 10 |
| Noise burst while it speaks, reply stopped: babble / street / cough / keyboard / nothing | 8/8, 0/8, 2/8, 0/8, 0/8 | 8/8, 0/8, 2/8, 0/8, 0/8 | 8/8, 0/8, 4/8, 0/8, 0/8 |
| Word errors in what the brain got: short / long / broken sentences / noisy / real recording | 0.8 / 3.3 / 5.3 / 16.5 / 0.0 % | 0.8 / 1.6 / 3.9 / 14.2 / 0.0 % | 0.8 / 1.7 / 2.8 / 13.6 / 1.6 % |
| Call connected to first sound (11 calls) | 1.12 s | 1.03 s | 1.12 s |
| Launch to first sound of the first call (11 launches) | 11.9 s | 12.1 s | 8.9 s |
| CPU in a call: silent / speaking (cores; one call) | 0.17 / 1.24 | 0.16 / 1.18 | 0.16 / 0.81 |
| Memory in a call, speaking (proportional set size; one call) | 3.0 GB | 3.9 GB (incl. a warm spare process) | 2.2 GB |

Counts differ between stacks where a turn did not fit the measure: an answer gap is counted only for turns where the
agent had not already started inside the turn, so a stack that started early in more turns has fewer gaps.

What each stack cannot do here (not scored): LiveKit's and Pipecat's echo handling rely on the caller's browser or
phone; neither runs an echo canceller on the server in this set-up, which is why the leaked echo stopped them. LiveKit's
"adaptive" interruption model and its full "v1" turn detector are hosted services, so they were switched off; LiveKit
ran its open local "v1-mini" detector.

## Second part: this line with real models

This line only, end to end, through its own Codex and Claude Code paths, on throwaway working sessions made for this test
(one small, one padded with neutral filler to about 110-125 thousand tokens, one to about 300-330 thousand). Same caller
audio and analyser. Times are from the caller's last word to the agent's first sound.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/real_models-dark.svg">
  <img alt="This line's answer gap with real models, median and slowest, by model" src="charts/real_models.svg">
</picture>

| Model | Answer gap: median / 90% / slowest (turns) | Pick-up (call connected to first sound) by session size: small / ~110-125k / ~300-330k tokens | Where the time goes (the line's own log, medians): hearing / model / speech start |
|---|---|---|---|
| Codex gpt-6-luna (smallest) | 7.6 / 8.7 / 10.4 s (30) | 7.4, 7.1, 6.4 s / 8.6 s / 7.9 s | 1.0 / 6.0 / 0.3 s |
| Codex gpt-6.2-sol (default) | 8.6 / 12.5 / 13.4 s (29; 1 turn got no answer before the caller's next sentence 25 s later) | 6.7, 13.3, 8.4 s / **74.8 s** / 11.5 s | 1.0 / 6.8 / 0.3 s |
| Claude Code claude-opus-5-5 | 2.7 / 4.1 / 4.2 s (10) | 10.6 s / 11.9 s / 5.8 s | 1.0 / 1.2 (first word 1.2) / 0.3 s |
| Claude Code sonnet | not scored (see below) | not scored / 5.3 s / 4.3 s | not scored |

- With a real model the model's wait dominates: Codex adds about 6 s before any word (it returns whole messages, not word
  by word); Claude about 1.2 s to its first word.
- One pick-up on Codex's default model took 74.8 s (session of about 125k tokens); the line's own log agrees (74.7 s).
  One sample only; the same model's other pick-ups took 6.7 to 13.3 s.
- Pick-up time did not grow steadily with session size in these few samples (1 to 3 per size): Claude's 300k pick-up
  was faster than its small one.
- Talk-over could not be measured with real models: the test's second sentence came 7 s after the first, before any
  Codex reply had started, and Claude's replies had already ended.
- Not scored: the Claude sonnet 12-turn call ran while the Claude account used for the test hit its usage limit; every
  one of its 14 turns ended with no reply (0 tokens). It was not repeated. The sonnet pick-ups ran after the limit lifted.
  One Codex call was stopped by the harness's busy check and rerun.
- LiveKit and Pipecat were not run with a real model: Codex has no streaming text interface to plug in as their language
  model, so a fair adapter is more than a thin wrapper; skipped for time.

## Weak spots found in this line

Found by this comparison and not fixed at the time of writing:

1. Answers 0.4 s later than both others on short turns (2.32 s against 1.93 and 1.92 s median); the line's own log puts
   1.0 s of its time in "heard" (end of voice to words ready).
2. Long turns: slowest answer 3.54 s and 90th percentile 2.90 s, against 2.35 / 2.30 s (LiveKit) and 2.03 / 1.98 s
   (Pipecat).
3. In 1 of 30 long turns it started speaking in a 1.3-1.5 s pause, then paused and resumed its voice about 15 times over
   the caller for 17 s, and the caller's 55 words in that time never reached the brain (long-turn word errors 3.3%
   against 1.6-1.7%).
4. Stops more slowly when talked over: median 0.71 s, slowest 2.13 s, against 0.61 / 0.75 s and 0.53 / 0.61 s.
5. With its own voice leaking back at -25 dB it holds about 0.73 s between its first and second sentence in 9 of 10
   replies (normally about 0.3 s); at -10 dB it does not.
6. Word errors in broken sentences (5.3%) and noisy turns (16.5%) are higher than LiveKit (3.9%, 14.2%) and Pipecat
   (2.8%, 13.6%) on the same recogniser; 16 words dropped in the broken-sentence set where the others dropped none.
7. Memory 3.0 GB and 1.24 cores while speaking, against Pipecat's 2.2 GB and 0.81 cores with the same models; 11.9 s from
   launch to first sound against Pipecat's 8.9 s.
8. With real models, one pick-up on Codex's default model (gpt-6.2-sol, session of about 125k tokens) took 74.8 s from
   connection to first sound; its other pick-ups took 6.7 to 13.3 s, and 1 of its 30 turns got no answer within 25 s.

## What this does not show

- CPU only, one machine (WSL2, 10 cores, 19 GB), other jobs queued between sessions; nothing here says how the stacks
  behave on a GPU or a server.
- A stand-in brain: real models add their own delay (see the second part) and real replies vary.
- Synthetic callers and noises, all in English; only one real recording (4 plays of one short clip, 128 words), which is
  not distributed.
- Echo was added inside the browser after its own echo canceller, at a fixed 150 ms delay: a model of what a phone's
  canceller leaves, not a measured phone.
- Models that differ: this line runs a second recogniser (Moonshine base) and its own echo canceller; LiveKit and Pipecat
  had Parakeet only. LiveKit's turn detector is its local "v1-mini", not its hosted "v1". onnxruntime 1.31 (this line)
  against 1.32 (the others).
- Small samples: 30-32 turns per kind, 7-15 trials per pause band, 8 per noise type, 10 per echo level, 12 backchannels.
  CPU and memory come from one call per stack.
- One LiveKit run (own voice at -10 dB) showed one outgoing connection attempt from LiveKit's agent process to an outside
  address on port 443 (not established when seen; its purpose not identified). No other run of any stack showed any
  outside connection.
- Real-model numbers rest on few samples (10 to 30 turns, 1 to 3 pick-ups per session size) and on the providers' load at
  that hour; they say nothing about LiveKit or Pipecat with real models.
- No fourth stack was run: the best candidate (Hugging Face's FastRTC, local WebRTC with pause-based turn-taking) was left
  out for time; the TEN framework's default transport is a hosted service.
- It does not test the line's purpose: whether a spoken request reaches the working session and gets done, and whether
  the caller hears what finished. That is the goal-level benchmark in progress.
- It measured an earlier snapshot of this line's code, not this commit (next sections).

## How it was measured

1. Each stack ran alone on one machine (CPU only), freshly launched for each of 11 sessions, one call per session, under a
   lock that kept other heavy work off the machine.
2. The caller is Chromium with a fake microphone playing a prepared recording; the call goes over each stack's own WebRTC
   transport (this line: its call page and WebRTC leg; LiveKit: livekit-server and livekit-client; Pipecat: its
   SmallWebRTC transport).
3. Inside the page one recorder captures the microphone and the returned audio in the same audio callback, so both
   tracks share one clock.
4. Caller audio: made-up neutral sentences in five synthetic voices at three speeds (Pocket TTS), with programmed pauses;
   noise from six overlapping synthetic voices (babble) and ESC-50 recordings (cough, keyboard, engine and horn).
5. Same ears and mouth: Parakeet TDT 0.6B v2 (int8) hears for all three; Pocket TTS "alba" speaks for all three. This
   line also runs its second recogniser (Moonshine) as it always does.
6. Same brain: a stand-in that sends its first word 0.3 s after the request, then 20 words a second; replies of 2, 5 or 8
   fixed sentences by test.
7. "Answer gap" = the caller's last speech sample to the agent's first sound (sound = above -50 dBFS in 10 ms frames; a
   silence of 0.7 s or more ends a stretch of sound).
8. "Time to silence when talked over" = the caller's first speech sample (agent sounding) to the start of the agent's
   first 0.7 s silence; "stopped" for noise and echo = a silence of 1.5 s or more inside the reply, or the reply ending
   1.5 s early.
9. Word errors compare everything each stack handed its brain with the script.
10. The analyser was checked on synthetic tracks with known gaps first: worst error 8 ms over 53 checks
    (`harness/analyse.py --selfcheck`).

## Versions and hardware

- Hardware: one desktop x86-64 PC, Linux under WSL2, 10 CPU cores and 19 GB of memory available, no GPU used.
- This line: see the next section. Pipecat 1.14.0 inside the line (Silero VAD, Smart Turn v3.2), Moonshine base,
  Parakeet TDT 0.6B v2 int8, Pocket TTS 4.0.1 (alba), onnxruntime 1.31.0, torch 2.15.0 CPU.
- LiveKit: livekit-agents 1.9.0 (commit 8f2fa507), livekit-server 1.13.11 (commit 385aa40f, dev mode, loopback),
  livekit-local-inference 0.3.2 (Silero VAD, turn detector v1-mini), livekit-client 2.25.0. Agent run with `start`
  (self-hosted mode), one warm spare process.
- Pipecat: pipecat-ai 1.17.0 (commit 218a7f83), Smart Turn v3.2 and Silero bundled, SmallWebRTC (aiortc 1.17.0), its own
  PocketTTSService.
- Caller: Chromium 149.0.7827.55 through playwright-core 1.61.1.
- Second part: codex-cli 0.170.0 (models gpt-6-luna, the smallest current one, and gpt-6.2-sol, the default), Claude Code
  2.1.326 (claude-opus-5-5, the line's configured model at the time, and the alias sonnet = claude-sonnet-5-5). Codex ran
  through the line's Codex door unchanged; Claude ran through the line's Claude Code copy (a fork of the working session
  per call) with a test door in place of the live-session door, because the throwaway session had no running Claude Code
  process to attach to.

## Which code of this line was measured

The numbers were measured on a development snapshot of the line (last commit 2026-11-29), before its code became the
`voice_line` package in this repository; the snapshot's history is not part of this repository. Since then the code was
reorganised into the package, moved to one configuration file, had the status mode removed and other changes; the
differences in the call core alone run to several hundred lines. Nobody has checked which of them change the measured
behaviour, and **this commit has not been measured**. A rerun with the harness here
measures the code you have checked out, which may differ from the published numbers.

The harness was also adapted for this repository: paths and machine-specific checks became settings (`env.sh`), the
line's launcher starts this package (`python -m voice_line serve` and `rtc`) instead of the snapshot, and the
real-recording session takes a file of your own. **This adapted harness has not been run end to end yet**; only its
syntax and the chart script were checked. Expect to fix small things on the first run.

## Reproduce

Linux, CPU only. Several GB of disk for three Python environments, the models and Chromium; several GB of free memory
while a stack runs. Every run takes the whole machine for its length (the sessions hold about 1.4 hours of call audio per
stack, plus a fresh launch per session): keep other
heavy work off it, or set `BENCH_LOCK`. Nothing here contacts a hosted service except the downloads below and, in the
second part, your own Codex or Claude account.

All commands run from the repository root. Settings and their defaults are in [`env.sh`](env.sh); override them in the
environment.

```sh
# 1. The line itself, and its models (see the top-level README)
python3 -m venv .venv && .venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu && .venv/bin/pip install .
.venv/bin/voice-line fetch-models

# 2. The two frameworks, each in its own environment under benchmarks/venvs/ (ignored by git)
cd benchmarks
uv venv -p 3.12 venvs/lk && VIRTUAL_ENV=venvs/lk uv pip install --extra-index-url https://download.pytorch.org/whl/cpu \
    "livekit-agents[silero,turn-detector]==1.9.0" livekit-api pocket-tts==4.0.1 onnx-asr==0.12.0 onnxruntime torch soxr numpy psutil
uv venv -p 3.12 venvs/pc && VIRTUAL_ENV=venvs/pc uv pip install --extra-index-url https://download.pytorch.org/whl/cpu \
    "pipecat-ai[silero,webrtc]==1.17.0" pocket-tts==4.0.1 onnx-asr==0.12.0 onnxruntime torch soxr numpy fastapi uvicorn
mkdir -p bin && curl -L https://github.com/livekit/livekit/releases/download/v1.13.11/livekit_1.13.11_linux_amd64.tar.gz | tar xz -C bin
. ./env.sh && "$LK_PYTHON" -m livekit.agents download-files     # LiveKit's local model files, into HF_HOME
npm install playwright-core@1.61.1 livekit-client@2.25.0 && npx playwright install chromium

# 3. The caller's audio: download the ESC-50 archive (https://github.com/karolpiczak/ESC-50, non-commercial licence)
python3 harness/fetch_noise.py <path to the ESC-50 zip>
"$LK_PYTHON" harness/make_sessions.py              # all sessions into runtime/sessions (Pocket TTS on the CPU)
"$LK_PYTHON" harness/analyse.py --selfcheck        # must print "pass": true

# 4. Run, collect, tabulate, chart
harness/run_stack.sh n        # this line;  or: harness/run_stack.sh n short barge
harness/run_stack.sh lk       # LiveKit Agents
harness/run_stack.sh pc       # Pipecat
"$LK_PYTHON" harness/report.py && "$LK_PYTHON" harness/summary_csv.py   # results/summary.json, results/summary/*.csv
python3 charts/make_charts.py
```

Notes:

- Also needed: `uv` (for the two framework environments), Node 18 or later, and `ffmpeg` on `PATH` (the caller
  sessions change speaking speed with it).
- `env.sh` points every stack at the models `voice-line fetch-models` fetched (`PARAKEET_DIR`, `HF_HOME`). The LiveKit and
  Pipecat environments load Pocket TTS with its package default; if it is not in `HF_HOME` yet, run once with
  `BENCH_OFFLINE=0` to let it download.
- If the machine also runs a voice line that takes real calls, set `BENCH_BUSY_CMD` to a command that prints `open` while
  a call is open there: a run waits for it and stops if a call opens (the run is retried). The test instance of this line
  uses its own ports (8838/8839 by default) and its own state in the run folder; it does not read your `voice-line.toml`.
- The real-recording session is optional: `PHONE_CLIP=<wav> PHONE_CLIP_TEXT=<its words> "$LK_PYTHON"
  harness/make_sessions.py phone`, then `harness/run_stack.sh <stack> phone` with `PHONE_CLIP_TEXT` set. Use only a
  recording you may use; it is read in place and never copied into the repository.
- Each run writes its recording and per-trial files under `results/raw/` (about 1.3 GB for the full set; ignored by git).
  `harness/analyse.py --listen <run folder>` prints a run's timeline in numbers.

**Second part (real models)**, on throwaway sessions only, never a session you work in; every turn is billed to your
account:

```sh
# make a small throwaway session per provider, put its id in scratch/<provider>-ws.id (Codex: run it in scratch/codex-ws),
# then copies padded with neutral filler to the two larger sizes:
"$LK_PYTHON" harness/pad_session.py codex 100000 codex-ws-100k.id      # likewise 300000, and claude
"$LK_PYTHON" harness/make_sessions.py prov pick
harness/run_providers.sh codex
harness/run_providers.sh claude
```

## Files

| Path | What |
|---|---|
| `env.sh` | settings: environments, model folders, ports, the optional lock and busy check |
| `common/stub_brain.py` | the one stand-in brain: first word after 0.3 s, then 20 words a second, fixed neutral replies |
| `common/speech.py` | the line's ears and mouth for the other stacks: Parakeet TDT 0.6B v2 int8, Pocket TTS alba |
| `stacks/n/` | this line as a separate test instance with the stand-in as its copy (`run.sh`, `stub_fork.py`); `run_provider.sh` for the second part |
| `stacks/lk/` | LiveKit Agents with livekit-server in dev mode on loopback; recogniser, voice and brain through LiveKit's plugin interfaces |
| `stacks/pc/` | Pipecat with the SmallWebRTC transport; Parakeet as a SegmentedSTTService; Pipecat's own PocketTTSService |
| `harness/make_sessions.py` | the caller's audio and plans (sessions: idle, short, long, pauses, barge, backchannel, noise, echo25, echo10, noisy, prov, pick; optional phone) |
| `harness/fetch_noise.py` | takes the 160 ESC-50 clips the sessions use out of the downloaded archive |
| `harness/caller.mjs`, `harness/inject.js`, `harness/pages/` | one call through a stack's real WebRTC transport in Chromium, both directions recorded on one clock |
| `harness/analyse.py` | the one analyser (`--selfcheck`, `--listen`) |
| `harness/report.py`, `harness/summary_csv.py` | all runs into one summary, then one CSV per metric |
| `harness/run_stack.sh`, `harness/run_providers.sh`, `harness/pad_session.py` | the run scripts |
| `sessions/*.plan.json` | the caller sessions as measured: every sentence's text, voice and timing (the audio itself is generated, not committed) |
| `results/summary/*.csv` | the published numbers: stack, condition, n, median, p90, worst, unit (a share for rates) |
| `charts/make_charts.py`, `charts/*.svg` | the charts, light and dark, drawn from the CSVs only |

Not included: the recordings and per-trial results of the runs (about 1.3 GB), the real phone recording and anything
derived from it beyond the counts and rates above, the ESC-50 clips, generated caller audio, models, environments and
binaries.

Licences: the harness is part of this project (Apache-2.0). What it installs keeps its own licence; see
[`THIRD_PARTY.md`](../THIRD_PARTY.md#benchmark-only-components-benchmarks-not-distributed). Two need care: LiveKit's turn
detector weights are under the LiveKit Model License (use only with LiveKit Agents; do not use LiveKit runs to train or
tune any model), and ESC-50 is non-commercial (never commit or redistribute the clips or sessions mixed from them).
