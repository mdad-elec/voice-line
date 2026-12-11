# Third-party components and attributions

The line's own code is licensed under the Apache License, Version 2.0 (see `LICENSE` and `NOTICE`; copyright 2026
mdad-elec). It uses the components below. The licences are as found in each component's own package metadata, licence file
or model card; nothing here has been reviewed by a lawyer. Models are not part of this repository: `voice-line
fetch-models` downloads them from their publishers and prints their licences first. No third-party code, model or audio is
vendored in this repository. The six state sounds packaged with the line are its own work, synthesised from scratch
(`docs/sounds.md`), under the same licence as the code.

## Attribution notices (required by the licences)

### NVIDIA Parakeet TDT 0.6B v2: CC-BY-4.0

The second speech recogniser uses the **Parakeet TDT 0.6B v2** model by **NVIDIA** (https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2),
in the ONNX export (and its int8 quantisation) published by **istupakov** (https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx).
Licence: Creative Commons Attribution 4.0 International (CC-BY-4.0), https://creativecommons.org/licenses/by/4.0/.
Changes made to NVIDIA's model: converted to ONNX and quantised to int8 by the exporter, not by this project; this project
only runs the exported files. NVIDIA and the exporter do not endorse this project.

### Pocket TTS weights (Kyutai): CC-BY-4.0, with a prohibited-use statement

The speaking voice uses the **Pocket TTS** model weights by **Kyutai**, `kyutai/pocket-tts-without-voice-cloning`
(https://huggingface.co/kyutai/pocket-tts-without-voice-cloning). Licence: CC-BY-4.0, https://creativecommons.org/licenses/by/4.0/.
No changes were made to the weights. Kyutai does not endorse this project.

Kyutai's prohibited-use statement applies to every use of these weights and is repeated here as published with the model:

> Use of our model must comply with all applicable laws and regulations and must not result in, involve, or facilitate any
> illegal, harmful, deceptive, fraudulent, or unauthorized activity. Prohibited uses include, without limitation, voice
> impersonation or cloning without explicit and lawful consent; misinformation, disinformation, or deception (including fake
> news, fraudulent calls, or presenting generated content as genuine recordings of real people or events); and the generation of
> unlawful, harmful, libelous, abusive, harassing, discriminatory, hateful, or privacy-invasive content. We disclaim all
> liability for any non-compliant use.

### The voice "alba": CC-BY-4.0

The line's default voice (`speech.voice = "alba"`) is the **alba** voice, from a recording by **Alba MacKenna** published by **Kyutai**
(`kyutai/tts-voices`, `alba-mackenna`, https://huggingface.co/kyutai/tts-voices), licence CC-BY-4.0,
https://creativecommons.org/licenses/by/4.0/. The line loads the precomputed state of this voice that ships in Kyutai's
`pocket-tts-without-voice-cloning` repository; no changes were made. Alba MacKenna and Kyutai do not endorse this project.

## Voices: some are non-commercial

`speech.voice` selects a Pocket TTS voice. Kyutai's voice catalogue (https://huggingface.co/kyutai/tts-voices) carries a licence per
voice, and **not every voice may be used commercially**:

| Voices in Pocket TTS's catalogue | Source set | Licence |
|---|---|---|
| alba | alba-mackenna | CC-BY-4.0 (credit required, above) |
| marius, javert | voice-donations | CC0 |
| bill_boerst, peter_yearsley | voice-zero | CC0 |
| anna, vera, fantine, charles, paul, eponine, azelma, george, mary, jane, michael, eve | vctk | CC-BY (credit the VCTK corpus authors) |
| **cosette** | expresso | **NON-COMMERCIAL only** |
| **jean** | ears | **NON-COMMERCIAL only** |

Keep the default (alba) or a CC0 voice for any commercial use. Check the catalogue page before choosing another: it is the
authority, this table is a snapshot.

## Components under permissive licences (keep the notices)

| Component | Used for | Version | Licence | Delivered how |
|---|---|---|---|---|
| Moonshine base (`UsefulSensors/moonshine`, ONNX) | first speech recogniser | revision pinned in `voice_line/moonshine.py` | MIT (model card) | fetched; keep the licence notice with any copy |
| Pocket TTS code (Kyutai) | the speaking voice | 4.0.1 | MIT | pip |
| Silero VAD (bundled in pipecat-ai) | voice activity | as bundled in pipecat-ai 1.14.0 | MIT | inside the pipecat-ai wheel |
| Smart Turn v3.2 (bundled in pipecat-ai; the same file as `smart-turn-v3.2-cpu.onnx` of `pipecat-ai/smart-turn-v3` on Hugging Face, 8,679,182 bytes, sha256 `2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f`) | end-of-turn detection, and the early end of the caller's turn | 3.2 (int8, CPU) | BSD-2-Clause | inside the pipecat-ai wheel |
| pipecat-ai (Daily) | VAD and end-of-turn analysers | 1.14.0 | BSD-2-Clause | pip |
| aiortc, aioice, pylibsrtp | the WebRTC leg | 1.15.0, 0.10.2, 1.0.0 | BSD-3-Clause | pip |
| livekit (Python SDK; WebRTC AEC3 through the audio processing module) | echo cancellation | 1.2.1 | Apache-2.0 (include its NOTICE if you redistribute) | pip |
| onnxruntime, onnx-asr | run the ONNX models | 1.31.0, 0.12.0 | MIT | pip |
| torch (CPU build) | Pocket TTS runtime | 2.15.0 | BSD-style, mixed (Apache-2.0, BSD, MIT and others) | pip |
| fastapi, uvicorn, websockets, aiohttp | the line's server and clients | 0.162.0, 0.54.0, 17.3, 3.14.5 | MIT, BSD-3-Clause, BSD-3-Clause, Apache-2.0 and MIT | pip |
| numpy, huggingface-hub, tokenizers | arrays; model download; Moonshine tokenizer | 2.5.4, 2.3.0, 0.23.3 | BSD-3-Clause, Apache-2.0, Apache-2.0 | pip |
| faster-whisper (optional extra, off by default) | an alternative recogniser path | 1.2.1 | MIT | pip, only with the `whisper` extra |

## Flags: read before redistributing

- **PyAV (`av` 17.1.0)** is BSD-3-Clause, but its wheels bundle FFmpeg (LGPL-3 or later) and libx264/libx265 (GPL). Installing it
  with pip is fine. Do not ship it inside a container image or an installer without reviewing those licences.
- **soxr (python-soxr 1.0.0)** is LGPL-2.1-or-later. Installed with pip it is linked dynamically and is fine; do not vendor or
  modify it inside this repository.
- **The page** (`voice_line/web/page.html`, `voice_line/web/capture.js`) is this project's own work: no vendored JavaScript, CSS or fonts.

## Not shipped, required from the user

- **Claude Code** (Anthropic; proprietary): the working session the line speaks for. The user installs it. The line talks to its
  local inbox socket and reads its session record; these are Claude Code internals that can change with any release.
- **Codex CLI** (OpenAI; Apache-2.0 CLI, proprietary hosted models): an alternative working session and its talker.
  The user installs it and signs in with their own account.
- **OpenCode** (`opencode`) and **Antigravity** (`agy`): sessions the orchestrator can read and drive when they are
  installed. The user installs them and signs in; the line runs their own commands and reads their session stores.
- **Coturn or another TURN server** (optional): for calls over the internet, the user's own.

## Compatibility with distributing this repository under Apache-2.0

Checked 2026-11-30 against each package's installed metadata (`License-Expression`, licence classifiers, or the licence
file in its `dist-info` where the metadata field is empty) and the model cards above.

- **Compatible, nothing extra to do:** fastapi (MIT), uvicorn (BSD-3-Clause), websockets (BSD-3-Clause), aiohttp
  (Apache-2.0 AND MIT), aiortc, aioice, pylibsrtp (BSD-3-Clause), numpy (BSD-3-Clause AND 0BSD AND MIT AND Zlib AND
  CC0-1.0), pipecat-ai with its bundled Silero VAD and Smart Turn v3.2 (BSD-2-Clause; MIT), onnxruntime, onnx-asr (MIT),
  huggingface-hub, tokenizers (Apache-2.0), Pocket TTS code (MIT: the licence file in its wheel; its metadata field is
  empty), torch (Apache-2.0, BSD, MIT and other permissive terms), faster-whisper (MIT), Moonshine (MIT).
- **Compatible; keep their notices when redistributing them:** livekit (Apache-2.0, has a NOTICE); Parakeet TDT 0.6B v2,
  Pocket TTS weights, the alba voice and the VCTK voices (CC-BY-4.0 / CC-BY: attribution, given above). None of them is
  in this repository; they are installed or fetched by the user.
- **Compatible as dependencies, with conditions if bundled:** soxr (LGPL-2.1-or-later) and PyAV's wheels (FFmpeg under
  LGPL, x264/x265 under GPL). This repository only declares them as pip dependencies and links them dynamically; it
  ships neither. A container image or installer that bundles them takes on their terms (see the flags above).
- **Not licence conflicts, but use conditions the user must keep:** Kyutai's prohibited-use statement on the Pocket TTS
  weights; the non-commercial voices cosette and jean (never the default).
- **Not distributed, required from the user:** Claude Code (proprietary) and Codex CLI (Apache-2.0); the user's own TURN
  server.

The benchmark harness under `benchmarks/` is this project's own code under Apache-2.0. What it installs or downloads to
run is listed in the next section; none of it is in this repository.

## Benchmark-only components (`benchmarks/`, not distributed)

Installed or downloaded by whoever reruns the comparison; nothing of these is in this repository.

| Component | Used for | Version | Licence | Note |
|---|---|---|---|---|
| LiveKit Agents, livekit-api, its Silero and turn-detector plugins | the LiveKit stack | 1.9.0 | Apache-2.0 | pip |
| livekit-local-inference (turn detector "v1-mini" weights) | the LiveKit stack's end-of-turn model | 0.3.2 | Apache-2.0 code AND the **LiveKit Model License** | The model may be used only with LiveKit Agents, and its outputs may not be used to improve or develop other models. The benchmark uses it only inside LiveKit Agents. Do not use LiveKit runs to train or tune any model. |
| livekit-server | the LiveKit stack's media server (loopback, dev mode) | 1.13.11 | Apache-2.0 | release binary, downloaded |
| livekit-client (JavaScript) | the LiveKit caller page | 2.25.0 | Apache-2.0 | npm |
| pipecat-ai | the Pipecat stack | 1.17.0 | BSD-2-Clause | pip |
| playwright-core and Playwright's Chromium | the caller (headless browser) | 1.61.1 | Apache-2.0 (Chromium: BSD-3-Clause and others) | npm |
| psutil | memory measurement helper in the LiveKit environment | 7.2.2 | BSD-3-Clause | pip |
| ESC-50 (Piczak 2015), 160 clips: coughing, keyboard typing, engine, car horn | noise bursts in the caller audio | as published | **CC BY-NC 3.0** (non-commercial) | Downloaded by the user, never committed. Neither the clips nor sessions mixed from them may be redistributed commercially. |
| Pocket TTS voices marius, javert (CC0) and george, vera, fantine (VCTK, CC-BY) | the synthetic callers' voices | as in Pocket TTS 4.0.1 | CC0 / CC-BY | Caller audio is generated locally by `benchmarks/harness/make_sessions.py` and not committed. |

## WeSpeaker ResNet34-LM (speaker verification, only with speaker.on)

https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM, CC-BY-4.0. A voice-print model by WeSpeaker (wenet-e2e), trained on VoxCeleb; downloaded by `voice-line fetch-models` only when `speaker.on` is true.
