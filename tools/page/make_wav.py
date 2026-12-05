"""The page check's microphone: the scripted conversation as one 48 kHz WAV (Chromium's fake capture), and its timing.
Synthetic fixture voices only (the folder named by TEST_VOICES; tools/make_test_voices.py makes one). Usage: make_wav.py <out dir>"""
import json
import pathlib
import sys
import wave

import numpy as np
import soxr

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "audio"))
from line_bench import CLIPS, clip  # noqa: E402

# (clip, seconds of silence before it): long answers, a question, a stop word timed to land in the line's answer
SCRIPT = [("q_status", 4.0), ("long_think", 9.0), ("cmd_stop", 3.2), ("brief_live_with", 6.0), ("long_ask", 9.0),
          ("cmd_stop", 3.2), ("meant_prs", 8.0)]


def main(out, script=None):
    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    parts, t, plan = [], 0.0, []
    for name, gap in (script or SCRIPT):
        parts.append(np.zeros(int(gap * 16000), np.float32))
        t += gap
        x = clip(name)
        plan.append({"clip": name, "start": round(t, 3), "end": round(t + len(x) / 16000, 3), "text": CLIPS[name]["text"]})
        parts.append(x)
        t += len(x) / 16000
    parts.append(np.zeros(16000 * 12, np.float32))
    y = soxr.resample(np.concatenate(parts), 16000, 48000)
    with wave.open(str(out / "caller.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(48000)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    (out / "plan.json").write_text(json.dumps({"total": round(t + 12, 1), "clips": plan}, indent=1))
    print(out / "caller.wav", round(t + 12, 1))


if __name__ == "__main__":
    main(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else None)
