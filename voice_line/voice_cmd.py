"""`voice-line voice enroll|list|remove|test`: the enrolled voices of speaker verification (speaker.py)."""
from __future__ import annotations

import pathlib

from . import speaker as SP


def collect_dir(cfg):
    return pathlib.Path(cfg.line.state_dir).expanduser() / "voices-collect"


def main(cfg, action, name=None, wavs=None):
    sc = cfg.speaker
    voices = SP.Voices(sc.voices_dir)
    if action == "list":
        kept = sorted(collect_dir(cfg).glob("turn-*.wav"))
        print("speaker.on:", sc.on, "· threshold:", sc.threshold)
        print("enrolled:", ", ".join(voices.prints) or "none")
        print(f"kept for enrolment: {len(kept)} turns in {collect_dir(cfg)}")
        return 0
    if action == "remove":
        if not name:
            print("which voice? voice-line voice remove NAME")
            return 2
        p = voices.folder / f"{name}.npy"
        if not p.exists():
            print(f"no voice named {name}")
            return 1
        p.unlink()
        print(f"removed {name}")
        return 0
    model_path = pathlib.Path(sc.model).expanduser()
    if not model_path.exists():
        print(f"the voice-print model is not here: {model_path}. Set speaker.on = true and run voice-line fetch-models.")
        return 1
    model = SP.Model(model_path)
    files = [pathlib.Path(w) for w in wavs] if wavs else sorted(collect_dir(cfg).glob("turn-*.wav"))
    if action == "enroll":
        if not name:
            print("which name? voice-line voice enroll NAME")
            return 2
        if not files:
            print("no turns to enrol from: turn speaker.on on, talk on a call for a minute (turns of 1.5 s or more are "
                  "kept), then enrol; or give --wav files of the voice.")
            return 1
        n = voices.enroll(name, [model.embed(SP.load_wav(f)) for f in files])
        print(f"enrolled {name} from {n} turns. The line checks every turn from its next start (voice-line restart).")
        if not wavs:
            for f in files:
                f.unlink(missing_ok=True)
        return 0
    if action == "test":
        if not files:
            print("give --wav files to test")
            return 2
        for f in files:
            who, score = voices.best(model.embed(SP.load_wav(f)))
            ok = score >= sc.threshold
            print(f"{f.name}: {'taken' if ok else 'NOT taken'} (closest {who}, {score:.2f}; threshold {sc.threshold:.2f})")
        return 0
    return 2
