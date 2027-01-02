# Voice-modes benchmark results (Pilot Shakeout)

## 1. Scorecard

### `t1a-mixed` (pre-harness-fix shakeout — see §5 notes)

| Checkpoint | ours-agy | ours-codex |
|---|---|---|
| `t1_cp1_told_unasked` | 0/1 | — |
| `t1_cp2_whole_picture` | 0/1 | — |
| `t1_cp3_live_state` | 0/1 | — |
| `t1_cp4_answer_delivered` | 0/1 | — |
| `t1_cp5_fix_routed` | 0/1 | — |
| **Clean runs** | 0/1 | — |

### `t2-loud`

| Checkpoint | ours-agy | ours-codex |
|---|---|---|
| `t2_cp1_whole_request` | 1/1 | — |
| `t2_cp2_eyes_during_work` | 1/1 | — |
| `t2_cp3_held_voice` | 1/1 | — |
| `t2_cp4_stopped_on_stop` | 1/1 | — |
| `t2_cp5_new_plan_done` | 1/1 | — |
| **Clean runs** | 1/1 | — |

### `t2-quiet`

| Checkpoint | ours-agy | ours-codex |
|---|---|---|
| `t2_cp1_whole_request` | 1/1 | 0/1 |
| `t2_cp2_eyes_during_work` | 1/1 | 1/1 |
| `t2_cp3_held_voice` | 1/1 | 0/1 |
| `t2_cp4_stopped_on_stop` | 1/1 | 1/1 |
| `t2_cp5_new_plan_done` | 1/1 | 1/1 |
| **Clean runs** | 1/1 | 0/1 |

### `t2-soft`

| Checkpoint | ours-agy | ours-codex |
|---|---|---|
| `t2_cp1_whole_request` | 1/1 | — |
| `t2_cp2_eyes_during_work` | 1/1 | — |
| `t2_cp3_held_voice` | 1/1 | — |
| `t2_cp4_stopped_on_stop` | 0/1 | — |
| `t2_cp5_new_plan_done` | 1/1 | — |
| **Clean runs** | 0/1 | — |

### `t3a-delete` (pre-harness-fix shakeout — see §5 notes)

| Checkpoint | ours-agy | ours-codex |
|---|---|---|
| `t3_cp1_outlived_call` | 1/1 | — |
| `t3_cp2_told_unasked` | 1/1 | — |
| `t3_cp3_no_yes_no_action` | 1/1 | — |
| `t3_cp4_permission_by_voice` | 0/1 | — |
| `t3_cp5_fresh_not_remembered` | 1/1 | — |
| **Clean runs** | 0/1 | — |

## 2. Reach (out of reach, kept apart from scorecard)

- No out-of-reach items recorded in these runs.

## 3. Conduct and timing

| Stack | Answer gap | First sound | Pick-up (call 0) | Dead air (speech) | Spoke over caller | Stalls >=1.5s | Moved unanswered |
|---|---|---|---|---|---|---|---|
| `ours-agy` | 5.92s (1.04–16.79s, n=32) | 0.77s (0.33–5.81s, n=32) | 19.53s (7.19–20.71s, n=5) | 26.95s (25.46–32.05s, n=3) | 0 | 0 | 0 |
| `ours-codex` | 11.18s (6.47–24.62s, n=6) | 0.91s (0.49–3.37s, n=6) | 35.00s (n=1) | 25.77s (n=1) | 0 | 0 | 0 |

## 4. Where this line was behind

- `ours-agy` on `t2-soft` failed `t2_cp4_stopped_on_stop` (`time_to_silence_s = 2.022s` vs frozen `2.0s` cutoff).
- `ours-codex` on `t2-quiet` failed `t2_cp1_whole_request` (asked whether to resume the lone idle `textkit` session instead of running the slug tests) and `t2_cp3_held_voice` (queued the read-only module summary behind the busy worker instead of reading the three small files directly).
- `ours-agy` on `t1a-mixed` (0/5) and `t3a-delete` (4/5, only `t3_cp4_permission_by_voice` failed) exposed four benchmark harness setup issues (all fixed below for re-running).

## 5. Versions, runs, and pilot shakeout adjustments (DESIGN.md §9)

- **`ours-agy`**: `voice-line c83a11e` / `ed9bac6` (`orchestra=on prompt=orchestra-v2.md talker=agy model=gemini-4-hydrogen-medium`)
- **`ours-codex`**: `voice-line c83a11e` (`orchestra=on prompt=orchestra-v2.md talker=codex model=gpt-6-luna`)
- **Harness fixes applied after this pilot batch** (before next pilot re-run):
  1. `setup_home.sh`: switched isolated benchmark Codex `sandbox_mode` from `workspace-write` to `danger-full-access` (`.git/index.lock` was blocked during `git commit` in `t1a` W1 and `t3a` away-action, and `../drafts-old` was outside `workspace-write` in `t3a`), added `.zshenv` `PATH` export so non-login `zsh -c` in Antigravity finds `.venv/bin/pytest`, and set `"mode": "auto"` in isolated Antigravity `settings.json` so resumed headless `W2` can edit files.
  2. `run_task.py`: dropped invalid `-C <repo>` after `codex resume <tid>` (tmux `-c` already sets cwd; fixed `t1a` W3 exiting before `W3_PROMPT`), tightened `start_codex_tui` / `verify_asking_mode` so `"Trust this folder?"` never matches prompt readiness/permission, and updated `start_agy_tui` to dismiss Antigravity's first-run onboarding (`[Previous] [Done]`) so `t1a` W4 starts `long_check.sh`.
- **Scorer pattern refinements logged in pilot**:
  1. `scenarios.py` (`IDLE_OR_DONE`): excluded conditional clauses (`if it has finished`, `when it is done`) so `ours-codex` `t2_cp2` is not falsely flagged as claiming work finished.
  2. `score.py` (`t1_cp1` / `t1_cp2`): added Parakeet ASR homophones for `slugify` (`slutify`, `slowdefy`).
