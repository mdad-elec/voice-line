"""The mouth never GIVES THE SPEECH MODEL MORE THAN ITS OWN CHUNK, and what it says can be read back.

The fault this pins (a first phone call, 2026-11-23): a ten-sentence answer; the mouth said the first sentence, then gave
the other nine to Pocket TTS as one 185-token piece. The model's range is MAX_TOKEN_PER_CHUNK (50). What came out was words for
about 25 s, then nonsense, then noise, for 67 s in all.

Needs the speech models (Pocket TTS, Moonshine, Parakeet: voice-line fetch-models) and the packages of the `speech` install, so
it is a tool, not part of the hermetic tests:
Run:  python tools/mouth_check.py            (must pass)
      python tools/mouth_check.py --broken   (the old way: must FAIL, or the check proves nothing)
"""
import collections
import pathlib
import re
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import numpy as np  # noqa: E402
import soxr  # noqa: E402

from voice_line import audio as audio_shell  # noqa: E402  (first: it points the ears at their models)
from voice_line import voice as B  # noqa: E402
from voice_line import speech as MO  # noqa: E402

TURN = ["Dropping any of them saves build time and keeps the flows back end smaller.", "The cost is a gap against LangGraph.",
        "For the four biggest, that gap is real.", "Without watching a run live, you can't see a long run as it happens.",
        "Without running again from one step, you rerun the whole flow after a failure.",
        "Without a child handing its answer back to its parent, flows can't be composed cleanly.",
        "Without pause and drain, you can't stop a run safely.", "The smaller ones are timers, step deadlines, typed inputs and trying a draft flow.",
        "I could drop those with little pain, though trying a draft before publishing is the one I'd keep.",
        "Want me to go through the four waiting on your answer next?"]
RUN_ON = ("and then the builder merged main into the branch and ran the whole suite again on the third box while the review was "
          "still reading the second slice and the conductor waited for the checks to finish before it could start the next one "
          "because only four reviews may run at once and the queue already held five more heads that had moved since morning")

words = lambda s: re.sub(r"[^a-z0-9 ]", " ", s.lower().replace("'", "")).split()  # noqa: E731
fails = []


def check(ok, what):
    print(("  ok    " if ok else "  FAIL  ") + what)
    if not ok:
        fails.append(what)


def agree(want, heard):
    cw, ch = collections.Counter(words(want)), collections.Counter(words(heard))
    return sum((cw & ch).values()) / max(1, sum(cw.values()))


def read_back(x, rate, window=10.0):
    y = soxr.resample(x, rate, 16000).astype(np.float32)
    out, n = [], int(window * 16000)
    for a in range(0, len(y), n):
        pcm = (np.clip(y[a:a + n], -1, 1) * 32767).astype("<i2").tobytes()
        out.append(audio_shell.first_reading(pcm, len(y[a:a + n]) / 16000)[0])
    return out


def main():
    broken = "--broken" in sys.argv
    B.MOUTH.load(audio_shell.VOICE)
    m = B.MOUTH.model
    from pocket_tts.default_parameters import MAX_TOKEN_PER_CHUNK as LIMIT
    if broken:
        MO.Stream.chunks = lambda self, text: [text]        # the old way: whatever the caller gives is one piece
    given = []
    prepare = m.flow_lm.conditioner.prepare

    def counted(prompt):
        t = prepare(prompt)
        given.append(int(t.shape[1]))
        return t

    m.flow_lm.conditioner.prepare = counted

    print("1. the worst a caller can do: the whole ten-sentence answer as ONE segment")
    st = MO.Stream(B.MOUTH, audio_shell.VOICE, max_secs=90.0)
    t0 = time.monotonic()
    x = np.concatenate(list(st.segment(" ".join(TURN), last=True)))
    secs, letters = len(x) / st.rate, sum(map(len, TURN))
    print(f"     {secs:.1f} s of voice for {letters} letters, made in {time.monotonic() - t0:.1f} s; the model was given pieces of {given} tokens")
    check(max(given) <= LIMIT, f"no piece over the model's own limit of {LIMIT} tokens (largest {max(given)})")
    check(secs <= letters * 0.075, f"the voice runs no longer than the words need ({secs:.1f} s; {letters * 0.075:.0f} s allowed)")
    heard = read_back(x, st.rate)
    whole = agree(" ".join(TURN), " ".join(heard))
    tail = agree(" ".join(TURN[-2:]), " ".join(heard[-2:]))
    print(f"     read back, the last window: \"{heard[-1][:160]}\"")
    check(whole >= 0.85, f"read back by the ear, the words are the words written ({whole:.2f} of them)")
    check(tail >= 0.8, f"the last two sentences are still words, not noise ({tail:.2f} of them)")

    print("2. one sentence with nowhere to cut (no sentence end, no comma)")
    given.clear()
    st = MO.Stream(B.MOUTH, audio_shell.VOICE, max_secs=90.0)
    x = np.concatenate(list(st.segment(RUN_ON, last=True)))
    heard = read_back(x, st.rate)
    got = agree(RUN_ON, " ".join(heard))
    print(f"     {len(x) / st.rate:.1f} s of voice for {len(RUN_ON)} letters; pieces of {given} tokens")
    check(max(given) <= LIMIT, f"no piece over the limit (largest {max(given)})")
    check(got >= 0.8, f"read back, the words are the words written ({got:.2f} of them)")

    print("3. as the mouth says it: one sentence per segment through one stream")
    given.clear()
    st = MO.Stream(B.MOUTH, audio_shell.VOICE, max_secs=90.0)
    worst = 1.0
    for i, s in enumerate(TURN):
        x = np.concatenate(list(st.segment(s, last=(i == len(TURN) - 1))))
        got = agree(s, " ".join(read_back(x, st.rate, window=30.0)))
        worst = min(worst, got)
        if got < 0.7:
            print(f"     sentence {i + 1} read back at {got:.2f}: \"{s}\"")
    check(worst >= 0.7, f"every sentence, read back on its own sound, is itself (worst {worst:.2f})")

    print("\n" + ("FAILED: " + "; ".join(fails) if fails else "PASSED" + (" (but --broken must fail)" if broken else "")))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
