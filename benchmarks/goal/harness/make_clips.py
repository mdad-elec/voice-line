"""The caller's clips for the goal benchmark: every sentence in scenarios.CLIPS in one caller voice (Pocket TTS "marius",
never the agents' "alba"), 16 kHz mono WAV at the first comparison's caller level; `|` in a text is a 1.8 s pause inside
the sentence. Plus a 30 s babble bed (six synthetic voices) for the noisy caller. Into goal/runtime/clips/.
    venvs/lk/bin/python goal/harness/make_clips.py"""
import json
import pathlib
import random
import sys
import wave

import numpy as np

VC = pathlib.Path(__file__).resolve().parents[2]      # the benchmarks folder
sys.path.insert(0, str(VC / "harness"))
sys.path.insert(0, str(VC / "goal"))
import make_sessions as M  # noqa: E402
import scenarios as S  # noqa: E402

OUT = VC / "goal/runtime/clips"
VOICE = "marius"


def write(name, x):
    with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(M.RATE)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    index = {}
    for name, text in S.CLIPS.items():
        parts = [p.strip() for p in text.split("|")]
        xs = []
        for i, p in enumerate(parts):
            if i:
                xs.append(np.zeros(int(S.PAUSE_S * M.RATE), np.float32))
            xs.append(M.tts(p, VOICE))
        x = np.concatenate(xs)
        write(name, x)
        index[name] = {"text": text.replace("|", ""), "secs": round(len(x) / M.RATE, 2)}
        print(name, index[name]["secs"], flush=True)
    b = M.babble(random.Random("goal-babble"), 30.0)
    write("babble", M.at_level(b, M.LEVEL_DB))
    index["babble"] = {"text": "", "secs": 30.0}
    (OUT / "index.json").write_text(json.dumps(index, indent=1))
