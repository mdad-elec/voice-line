"""The sound sets and the event sounds (docs/sounds.md): sounds.set picks one look for every state, a state's own setting
still overrides it, every set has a sound for every state, none is taken for speech; the event sounds (sent, finished,
needs you, held, error) have a level each and can be left out; the Conductor plays an event once, never over a voice.
Run: python3 -m unittest tests.test_sound_sets"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import config  # noqa: E402
from voice_line import sound_sets as SS  # noqa: E402
from voice_line import working_sound as WS  # noqa: E402

SOUNDS = ROOT / "voice_line" / "sounds"


def plan(values=None):
    return WS.plan_of(config.build(values or {}, env={}))


def stem(path):
    return pathlib.Path(path).stem


class Sets(unittest.TestCase):
    def test_every_set_has_a_packaged_sound_for_every_state(self):
        for name, sounds in SS.SETS.items():
            self.assertEqual(set(sounds), set(SS.STATES), name)
            for state, n in sounds.items():
                self.assertTrue((SOUNDS / f"{n}.ogg").is_file(), f"{name}.{state}: {n}")

    def test_the_packaged_files_are_exactly_the_sets_sounds(self):
        self.assertEqual(sorted(p.stem for p in SOUNDS.glob("*.ogg")), SS.every())

    def test_the_default_set_is_retro_and_keeps_the_original_six(self):
        p = plan()
        self.assertEqual({n: stem(s.file) for n, s in p.sounds.items() if n in SS.WORKING},
                         {s: SS.SETS["retro"][s] for s in SS.WORKING})

    def test_a_set_changes_every_state_the_user_did_not_set(self):
        p = plan({"sounds": {"set": "warm"}})
        for state in SS.STATES:
            self.assertEqual(stem(p.sounds[state].file), SS.SETS["warm"][state], state)

    def test_a_states_own_setting_overrides_the_set(self):
        p = plan({"sounds": {"set": "minimal"}, "tool_sound": {"file": "builtin:tool-blip"},
                  "event_sound": {"held": "builtin:warm-held"}})
        self.assertEqual(stem(p.sounds["tool"].file), "tool-blip")
        self.assertEqual(stem(p.sounds["held"].file), "warm-held")
        self.assertEqual(stem(p.sounds["hearing"].file), "minimal-hearing")

    def test_an_unknown_set_is_refused_naming_the_setting(self):
        with self.assertRaises(config.ConfigError) as e:
            plan({"sounds": {"set": "jazz"}})
        self.assertIn("sounds.set", str(e.exception))

    def test_no_sound_of_any_set_is_taken_for_speech_at_its_level(self):
        from voice_line import ears as E
        for name in SS.SETS:
            for state, s in plan({"sounds": {"set": name}}).sounds.items():
                with self.subTest(f"{name}.{state}"):
                    self.assertLess(len(WS.decode(s.file)) / WS.RATE, 0.5)
                    top, opened = WS.voice_confidence(WS.render(s, 16000))
                    self.assertFalse(opened)
                    self.assertLess(top, E.VAD_ON - 0.15)


class Events(unittest.TestCase):
    def test_each_event_has_its_own_level(self):
        p = plan({"event_sound": {"error_level_db": -15.0}})
        self.assertEqual(p.sounds["error"].level_db, -15.0)
        self.assertEqual(p.sounds["sent"].level_db, config.SECTIONS["event_sound"]["sent_level_db"].default)
        self.assertEqual(p.events, SS.EVENTS)

    def test_events_can_be_left_out_or_all_turned_off(self):
        p = plan({"event_sound": {"states": ["held", "error"]}})
        self.assertEqual(p.events, ("held", "error"))
        self.assertNotIn("sent", p.sounds)
        p = plan({"event_sound": {"on": False}})
        self.assertEqual(p.events, ())
        self.assertFalse(set(SS.EVENTS) & set(p.sounds))

    def test_an_unknown_event_is_refused(self):
        with self.assertRaises(WS.SoundError) as e:
            plan({"event_sound": {"states": ["held", "lunch"]}})
        self.assertIn("event_sound.states", str(e.exception))


class Conducting(unittest.TestCase):
    def conductor(self):
        lengths = {"tool": 0.2, "thinking": 0.2, "sent": 0.16, "held": 0.3, "error": 0.3}
        return WS.Conductor(lengths, think_steps=((0.0, "thinking"),), think_every_s=5.0)

    def test_an_event_plays_once_when_the_floor_is_quiet(self):
        c = self.conductor()
        self.assertIsNone(c.step(0.0, quiet=True, events={}))
        self.assertIsNone(c.step(0.1, quiet=False, events={"held": 1}))          # (a voice: it waits)
        self.assertEqual(c.step(0.5, quiet=True, events={"held": 1}), ("play", "held"))
        self.assertIsNone(c.step(2.0, quiet=True, events={"held": 1}))           # (counted once)

    def test_an_event_goes_before_a_tool_sound_and_waits_for_a_sound_playing(self):
        c = self.conductor()
        c.step(0.0, quiet=True, events={}, tool_starts=0)
        self.assertEqual(c.step(0.1, quiet=True, events={"error": 1}, tool_starts=1), ("play", "error"))
        self.assertIsNone(c.step(0.2, quiet=True, events={"error": 1, "sent": 1}, tool_starts=1))
        self.assertEqual(c.step(0.7, quiet=True, events={"error": 1, "sent": 1}, tool_starts=1), ("play", "sent"))
        self.assertEqual(c.step(1.2, quiet=True, events={"error": 1, "sent": 1}, tool_starts=1), ("play", "tool"))

    def test_an_event_with_no_sound_is_ignored_and_an_old_one_is_dropped(self):
        c = self.conductor()
        c.step(0.0, quiet=True, events={})
        self.assertIsNone(c.step(0.1, quiet=True, events={"finished": 1}))      # (no finished sound configured)
        c.step(0.2, quiet=False, events={"finished": 1, "held": 1})
        self.assertIsNone(c.step(0.2 + WS.EVENT_STALE_S + 1, quiet=True, events={"finished": 1, "held": 1}))


class Wiring(unittest.TestCase):
    def test_hand_off_events_count_as_event_sounds(self):
        import types
        from voice_line import handoff, line
        got = []
        stub = types.SimpleNamespace(log=lambda *a: None, call_rec=None, handoff_untold=[], add_event=got.append)
        for kind in ("started", "held", "failed", "waiting", "done", "late"):
            line.Line._handoff_event(stub, handoff.Event(kind, 1, "why", "inbox"))
        self.assertEqual(got, ["sent", "held", "error", "needs_you"])
        self.assertTrue(set(line.HANDOFF_SOUND.values()) <= set(SS.EVENTS))

    def test_the_line_counts_them_for_the_conductor(self):
        from voice_line import line
        stub = type("L", (), {"sound_events": {}, "add_event": line.Line.add_event})()
        stub.add_event("held")
        stub.add_event("held")
        self.assertEqual(stub.sound_events, {"held": 2})


if __name__ == "__main__":
    unittest.main()
