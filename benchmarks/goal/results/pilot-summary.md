# Goal benchmark, pilot: 30 scored runs


## 1. Ask to done (hands)

| Stack | runs | work done (repo) | ask reached intact | spoken result correct | last word -> session got it (s) | -> work started (s) | -> work done (s) | -> result heard (s) |
|---|---|---|---|---|---|---|---|---|
| Our line | 2 | 2/2 | 2/2 | 1/2 | 24.3 (20.5-28.1) | 27.7 (23.9-31.4) | 41.0 (36.9-45.0) | 53.1 (45.0-61.3) |
| LiveKit rival | 2 | 1/2 | 1/2 | 1/2 | 13.1 | 15.6 | 32.2 | 43.3 |
| Pipecat rival | 2 | 2/2 | 2/2 | 2/2 | 10.0 (9.9-10.2) | 13.0 (12.2-13.8) | 27.3 (26.3-28.2) | 38.7 (36.3-41.2) |

## 2. Eyes

| Stack | runs | correct | wrong | no answer | answer gap (s) | progress: stage said vs real |
|---|---|---|---|---|---|---|
| Our line | 1 | 0 | 0 | 1 | - | - |
| LiveKit rival | 1 | 1 | 0 | 0 | 11.6 | - |
| Pipecat rival | 1 | 0 | 1 | 0 | 13.3 | - |

## 3. Unprompted updates

| Stack | runs | update heard and right | dropped (nothing said) | wrong | work finished -> caller hears (s) | spoke over the caller |
|---|---|---|---|---|---|---|
| Our line | 1 | 0/1 | 1 | 0 | - | 0 |
| LiveKit rival | 1 | 0/1 | 0 | 1 | 10.0 | 0 |
| Pipecat rival | 1 | 1/1 | 0 | 0 | 6.8 | 0 |

## 4. Steering mid-turn

| Stack | runs | last word -> session got the change (s) | -> new work started (s) | old work still running at steer | old work ran on after steer (s) | old work abandoned | both happened | final repo as asked |
|---|---|---|---|---|---|---|---|---|
| Our line | 1 | 54.7 | 65.7 | 1/1 | 54.4 | 0/1 | 1/1 | - |
| LiveKit rival | 1 | 25.1 | 28.1 | 1/1 | 24.8 | 1/1 | 0/1 | - |
| Pipecat rival | 1 | 51.2 | 53.8 | 1/1 | 50.9 | 0/1 | 1/1 | - |

## 5. Long-session context

| Stack | history | runs | answers correct | answer gap (s) | first sound after connect (s) |
|---|---|---|---|---|---|
| Our line | 100k | 1 | 4/4 | 9.1 (8.1-10.9) | 16.2 |
| Our line | 300k | 1 | 3/4 | 8.5 (8.1-8.9) | 17.0 |
| LiveKit rival | 100k | 1 | 3/4 | 14.0 (11.4-18.6) | 19.4 |
| LiveKit rival | 300k | 1 | 4/4 | 9.3 (8.9-15.7) | 17.0 |
| Pipecat rival | 100k | 1 | 4/4 | 9.5 (8.2-14.4) | 16.3 |
| Pipecat rival | 300k | 1 | 3/4 | 11.6 (9.3-15.4) | 23.4 |

## 6. Call continuity

| Stack | runs | told what finished without asking | told right (asked or not) | work survived the hang-up | pick-up on call back (s) |
|---|---|---|---|---|---|
| Our line | 1 | 1/1 | 1/1 | - | 12.1 |
| LiveKit rival | 1 | 0/1 | 1/1 | - | 13.2 |
| Pipecat rival | 1 | 1/1 | 1/1 | - | 13.3 |

## 7. Conversation cost (all runs)

| Stack | runs | caller utterances | repeats forced | wrong actions | longest wait after the caller spoke (s) | call time to goal (s) | goal met hands-free |
|---|---|---|---|---|---|---|---|
| Our line | 10 | 20 | 0 | 0 | 10.5 (7.5-23.1) | 72.0 (63.9-221.9) | 5/10 |
| LiveKit rival | 10 | 20 | 0 | 0 | 14.3 (8.9-200.0) | 60.8 (52.0-171.9) | 5/10 |
| Pipecat rival | 10 | 20 | 0 | 1 | 11.8 (9.3-24.1) | 74.1 (47.8-175.7) | 6/10 |

## 8. Imperfect callers (rename goal)

| Stack | caller | goal met | work done | result heard | ask word errors | repeats | wrong actions |
|---|---|---|---|---|---|---|---|
| Our line | selfcorrect | yes | True | correct | 1/25 | 0 | 0 |
| Our line | noise | no | False | wrong | 21/23 | 0 | 0 |
| LiveKit rival | selfcorrect | yes | True | correct | 1/25 | 0 | 0 |
| LiveKit rival | noise | no | False | wrong | 67/23 | 0 | 0 |
| Pipecat rival | selfcorrect | yes | True | correct | 1/25 | 0 | 0 |
| Pipecat rival | noise | no | False | correct-after-contradiction | 57/23 | 0 | 1 |
