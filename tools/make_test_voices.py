"""Make the folder of labelled synthetic test voices the page check and the audio benches play as the caller.

    python tools/make_test_voices.py <out dir> [--voice alba] [--only name,name]

It speaks each sentence below with the local speaking voice (Pocket TTS, the model the line itself loads, from the
configuration's models.hf_home, offline) and writes, into <out dir>:
    clips.json           {name: {"text", "voice", "secs"}}
    <name>_48k.wav       16-bit mono at 48 kHz, one per sentence
Then give the folder to the tools as TEST_VOICES=<out dir>. No recording of any person is used. The default voice is
alba, the one fetch-models fetches; another Pocket TTS voice needs its own download (see THIRD_PARTY.md for which
voices may be used commercially). Heavy (it loads the voice model): run it while no call is open."""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import wave

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# The caller's sentences. Names are the ones the tools ask for; the texts are made up for the tests and refer only to the
# throwaway task the page check sets up (tools/page/codex_work.py) or to nothing at all.
CLIPS = {
    "q_status": "What is the status of the open pull requests on the platform?",
    "q_second": "Also check how many agents are running right now.",
    "owner_long": "Separate out all of the things that are waiting on me in the control panel. Then tell me which pull "
                  "requests are still open, and what the release work is blocked on.",
    "chat_hello": "Hello, can you hear me clearly?",
    "chat_how": "How are you doing today?",
    "chat_recall": "What was the first thing I asked you to check?",
    "chat_bye": "Okay, that's all for now. Goodbye.",
    "cmd_stop": "Stop.",
    "barge": "Wait, actually, tell me about the weather tomorrow instead.",
    "barge_short": "Hold on, one second.",
    "still_working": "Is it still working on that?",
    "go_on": "Okay, go on.",
    "say_again": "Say that again.",
    "say_yes": "Yes.",
    "what_are_you": "What are you, exactly?",
    "voice_use": "Use the other voice.",
    "brief_waiting": "What's waiting on me?",
    "number_three": "What is number three?",
    "number_two_why": "What's number two, and why?",
    "yes_two": "Yes to number two.",
    "meant_prs": "No, I meant the open pull requests, not the agents.",
    "brief_live_with": "Yeah, I can live with that. Go ahead with what we currently have.",
    "long_pause": "I need you to look at the test results from last week and check which of them are still waiting for a "
                  "second run. Then list the three slowest by time, and tell me which module each one is in.",
    "long_think": "I need you to look at the test results from last week and check which of them are still waiting for a "
                  "second run, then list the three slowest by time, and tell me which module each one is in.",
}
RATE = 48000


def main(argv=None):
    p = argparse.ArgumentParser(description="Make the synthetic test voices (TEST_VOICES) with the local voice model.")
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--voice", default="alba", help="the Pocket TTS voice to speak them in (default: alba)")
    p.add_argument("--only", default="", help="comma-separated clip names (default: all)")
    a = p.parse_args(argv)
    from voice_line import config
    config.apply_model_environment(config.load())
    import numpy as np
    import soxr
    from voice_line import voice
    names = [n for n in a.only.split(",") if n] or list(CLIPS)
    unknown = [n for n in names if n not in CLIPS]
    if unknown:
        p.error(f"unknown clip names: {', '.join(unknown)}")
    a.out.mkdir(parents=True, exist_ok=True)
    index = json.loads((a.out / "clips.json").read_text()) if (a.out / "clips.json").exists() else {}
    voice.MOUTH.load(a.voice)
    for name in names:
        x = voice.MOUTH.whole(CLIPS[name], a.voice)
        y = soxr.resample(x, voice.MOUTH.rate, RATE)
        with wave.open(str(a.out / f"{name}_48k.wav"), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
            w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
        index[name] = {"text": CLIPS[name], "voice": a.voice, "secs": round(len(y) / RATE, 2)}
        print(f"{name}: {index[name]['secs']} s", flush=True)
    (a.out / "clips.json").write_text(json.dumps(index, indent=1) + "\n")
    print(f"TEST_VOICES={a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
