"""voice-line sounds: the packaged sound sets, listed, and played on this machine as the line would play them.

    voice-line [--config PATH] sounds                                   every set, the sound of each state; * marks yours
    voice-line [--config PATH] sounds --play [--set NAME] [--state a,b]  play them (your set unless --set), one by one

A preview plays each sound at the level the line plays it (the state's level_db), with your own settings applied: a state
whose file you set plays your file whatever the set."""
from __future__ import annotations

import copy
import pathlib
import tempfile
import time
import types
import wave

from . import config
from . import sound_sets as SS
from . import working_sound as WS


def _with_set(cfg, name):
    c = copy.copy(cfg)
    c.sounds = types.SimpleNamespace(**dict(vars(cfg.sounds), set=name))
    return c


def listing(cfg, out=print):
    mine = cfg.sounds.set
    for name, sounds in SS.SETS.items():
        out(f"{'*' if name == mine else ' '} {name}: {SS.ABOUT[name]}")
        for state in SS.STATES:
            out(f"      {state:<11} builtin:{sounds[state]}")
    out("sounds.set picks one; a state's own setting overrides it (docs/sounds.md). `voice-line sounds --play` plays them.")
    return 0


def preview(cfg, set_name=None, states=None, machine=None, out=print, sleep=time.sleep):
    """Play the sounds of `set_name` (default: the configured set), all states or `states`. -> how many were played."""
    if set_name is not None and set_name not in SS.SETS:
        raise SystemExit(f"no sound set {set_name!r} (there are: {', '.join(SS.SETS)})")
    bad = [s for s in states or () if s not in SS.STATES]
    if bad:
        raise SystemExit(f"no state {bad[0]!r} (there are: {', '.join(SS.STATES)})")
    if machine is None:
        from .machine import Machine
        machine = Machine()
    name = set_name or cfg.sounds.set
    c = _with_set(cfg, name)
    c.hearing_sound = types.SimpleNamespace(**dict(vars(cfg.hearing_sound), on=True))     # (every state, even one off)
    c.tool_sound = types.SimpleNamespace(**dict(vars(cfg.tool_sound), on=True))
    c.thinking_sound = types.SimpleNamespace(**dict(vars(cfg.thinking_sound), on=True))
    c.event_sound = types.SimpleNamespace(**dict(vars(cfg.event_sound), on=True, states=list(SS.EVENTS)))
    plan = WS.plan_of(c)
    played = 0
    with tempfile.TemporaryDirectory(prefix="voice-line-sounds-") as d:
        for state in states or SS.STATES:
            sound = plan.sounds.get(state)
            if sound is None:
                out(f"  {state}: none (its setting turns it off)")
                continue
            wav = pathlib.Path(d) / f"{state}.wav"
            pcm = WS.render(sound)
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(WS.RATE)
                w.writeframes(pcm.astype("<i2").tobytes())
            out(f"  {state:<11} {pathlib.Path(sound.file).stem if sound.file else 'the generated tick'} "
                f"at {sound.level_db:g} dBFS")
            if not machine.play(wav):
                out("  nothing here can play a sound (ffplay, afplay, paplay or aplay)")
                return played
            played += 1
            sleep(0.4)
    return played


def main(cfg, play=False, set_name=None, states=None):
    if not play:
        return listing(cfg)
    wanted = [s.strip() for s in states.split(",") if s.strip()] if states else None
    print(f"playing the {set_name or cfg.sounds.set} set")
    preview(cfg, set_name, wanted)
    return 0
