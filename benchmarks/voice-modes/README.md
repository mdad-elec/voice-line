# Voice-mode benchmark harness

Implements [DESIGN.md](DESIGN.md): three realistic calls (`t1a-mixed`/`t1b-*`, `t2-quiet`/`t2-soft`/`t2-loud`/`t2-acoustic`, `t3a-delete`/`t3b-archive`) scored from ground truth (`.bench/` probes, git/files, session records, Silero VAD + Parakeet TDT audio transcription).

## Layout

- `scenarios.py` — single source of truth for all 10 case variants, 19 caller clips (`|` = 1.8 s pause), seed flags (`long_stages`, `staging_port`, `drafts_old`, `buggy_slug`), and `.bench/pytest.log` / `.bench/long_check.*` probes.
- `harness/setup_home.sh` — creates isolated `VM_HOME` (`benchmarks/voice-modes/home/`, gitignored) sharing only Codex and Antigravity auth tokens via symlinks, plus `.venv` `python3`/`pytest` on `PATH`.
- `harness/make_clips.py` — renders all 19 caller clips once in Pocket TTS voice `marius` into `runtime/clips/` with exact pause bounds in `index.json`.
- `harness/probes.py` — stack-agnostic ground-truth readers for `.bench/pytest.log`, `.bench/long_check.stage`, `.bench/long_check.done`, running processes, and git/files.
- `harness/vad.py` — Silero VAD 200 ms continuous-speech rule (both streaming for live cues and offline for scoring; separates chimes/ticks from speech).
- `harness/echo_model.py` — causal simulated-speaker echo mixer (40 ms delay, `-25 dB` soft / `-10 dB` loud, short room IR).
- `harness/audio_rig.py` — CoreAudio device discovery, `SwitchAudioSource` save/restore wrapper, and chirp loopback `--selfcheck`.
- `harness/caller_driver.py` — unified native `sounddevice` full-duplex driver for BlackHole 2ch + 16ch (plus `--dry-run` for hermetic testing).
- `harness/caller_web.mjs` + `harness/inject_web.js` — macOS/Linux Chrome in-page WebAudio caller for `ours-agy` and `ours-codex` (works without BlackHole; includes simulated-speaker echo in WebAudio).
- `harness/run_task.py` — end-to-end cell runner (macOS-native `os.getloadavg()` and `fcntl.flock`).
- `harness/score.py` — evaluates all 15 checkpoints (`pass|fail|void`), false statements, conduct/timing, `timeline.txt`, and blind `hand_labels.csv`.
- `harness/report.py` — generates the 5-section Markdown report from scored runs.
- `stacks/ours/run.sh`, `stacks/agy_duplex/adapter.py`, `stacks/chatgpt_voice/adapter.py` — stack adapters.

## Quick start

```bash
# 1. Hermetic tests
.venv/bin/python -m unittest -v tests/test_benchmarks_voice_modes.py

# 2. Isolated home & clips (already prepared once)
benchmarks/voice-modes/harness/setup_home.sh
.venv/bin/python benchmarks/voice-modes/harness/make_clips.py

# 3. Pilot runs for this line (in-page WebAudio driver; no BlackHole required)
.venv/bin/python benchmarks/voice-modes/harness/run_task.py ours-agy t2-quiet --driver web --tag pilot
.venv/bin/python benchmarks/voice-modes/harness/score.py benchmarks/voice-modes/results/raw/<run_id>
.venv/bin/python benchmarks/voice-modes/harness/report.py benchmarks/voice-modes/results/raw/*

# 4. Cross-product virtual audio bus runs (agy-duplex, chatgpt-voice, ours-* via bus)
# Install BlackHole 2ch and 16ch once (requires macOS admin password):
#   brew install --cask blackhole-2ch blackhole-16ch
# Then verify alignment:
.venv/bin/python benchmarks/voice-modes/harness/audio_rig.py --selfcheck
.venv/bin/python benchmarks/voice-modes/harness/run_task.py agy-duplex t2-quiet --driver bus --tag pilot
```
