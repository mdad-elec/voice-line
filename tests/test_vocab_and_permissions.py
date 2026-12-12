"""Tests for editable vocab.txt hints (CLI, MCP tool, hot-reload, transcript cleanup),
upfront macOS permissions in `enable` and `doctor`, and abbreviation-safe TTS sentence splitting."""
import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from fake_machine import FakeMachine  # noqa: E402
from voice_line import config  # noqa: E402
from voice_line import doctor  # noqa: E402
from voice_line import permissions as P  # noqa: E402
from voice_line import service as SV  # noqa: E402
from voice_line import system as SYS  # noqa: E402
from voice_line import vocab as V  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import talker as TK  # noqa: E402
from voice_line.providers import claude as CL  # noqa: E402


class _EmptyStore:
    def available(self): return True
    def list(self, limit=None): return []
    def writers(self, own=()): return {}


class VocabTests(unittest.TestCase):
    def test_add_apply_hot_reload_and_remove(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "vocab.txt"
            self.assertEqual(V.load(p).terms, [])
            ok, _ = V.add("speech-to-text", ["speech detects", "speech the text"], path=p)
            self.assertTrue(ok)
            V.add("Sout Al Umma", ["south al uma"], path=p)
            V.add("OpenClaw", ["open claw"], path=p)
            V.add("rizz", path=p)
            v = V.load(p)
            self.assertEqual(v.terms, ["speech-to-text", "Sout Al Umma", "OpenClaw", "rizz"])
            # Explicit aliases + hyphenated + multi-word proper-noun casing rewrite cleanly
            self.assertEqual(
                v.apply("fix the speech detects and open claw for sout al umma and speech to text"),
                "fix the speech-to-text and OpenClaw for Sout Al Umma and speech-to-text",
            )
            # Plain single-word term does NOT corrupt unrelated English words
            self.assertEqual(v.apply("this is a normal sentence"), "this is a normal sentence")
            self.assertIn("Sout Al Umma", v.seed_text())
            self.assertIn("Vocabulary: speech-to-text", v.prompt_text())
            # Adding another alias to an existing term merges cleanly without duplicating
            ok2, _ = V.add("speech-to-text", ["speech stacked"], path=p)
            self.assertTrue(ok2)
            self.assertEqual(V.load(p).apply("the speech stacked part"), "the speech-to-text part")
            # Removing a term removes it immediately on hot reload
            ok3, _ = V.remove("rizz", path=p)
            self.assertTrue(ok3)
            self.assertNotIn("rizz", V.load(p).terms)

    def test_orchestrator_manage_vocab_tool_and_seed_integration(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            vp = root / "vocab.txt"
            o = O.Orchestrator(root / "state", stores={c: _EmptyStore() for c in O.C.CLIS})
            o.vocab_path = vp
            try:
                self.assertIn("no terms yet", o.call("manage_vocab", {"action": "list"}))
                res = o.call("manage_vocab", {"action": "add", "term": "Antigravity", "aliases": "anti gravity"})
                self.assertIn("Antigravity", res)
                self.assertIn("Antigravity", o.call("manage_vocab", {"action": "list"}))
                seed = TK.seed(o)
                self.assertIn("## Caller vocabulary", seed)
                self.assertIn("Antigravity", seed)
                o.call("manage_vocab", {"action": "remove", "term": "Antigravity"})
                self.assertNotIn("## Caller vocabulary", TK.seed(o))
            finally:
                o.close()

    def test_vocab_cli_subcommand(self):
        with tempfile.TemporaryDirectory() as td:
            conf = pathlib.Path(td) / "voice-line.toml"
            conf.write_text("")
            cfg = config.read(conf, env={})
            out = io.StringIO()
            self.assertEqual(V.cli_main(cfg, "add", "Polymarket", ["poly market"], out=lambda s: out.write(s + "\n")), 0)
            self.assertEqual(V.cli_main(cfg, "list", out=lambda s: out.write(s + "\n")), 0)
            self.assertIn("poly market => Polymarket", out.getvalue())
            self.assertEqual(V.cli_main(cfg, "remove", "Polymarket", out=lambda s: out.write(s + "\n")), 0)


class MacOSPermissionsAndEnableTests(unittest.TestCase):
    def test_macos_permissions_granted_denied_and_non_macos_noop(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            (home / ".claude" / "projects").mkdir(parents=True)
            cfg = config.build({"orchestra": {"on": True, "clis": ["claude"], "windows": "real"}}, env={})
            # Linux: complete no-op
            m_linux = FakeMachine(home, platform=SYS.Linux())
            self.assertEqual(P.check_macos(cfg, machine=m_linux, prompt=True), [])

            # macOS granted (iTerm2 not running -> pgrep rc=1)
            m_ok = FakeMachine(home, installed={"tmux": "3.4"}, platform=SYS.MacOS(),
                               rc={"osascript": (0, "1"), "pgrep": (1, "")})
            m_ok.accessibility = True
            checks = P.check_macos(cfg, machine=m_ok, prompt=True)
            self.assertTrue(all(c.status == "ok" for c in checks), checks)
            self.assertTrue(any("Automation (Terminal)" in c.text for c in checks))
            self.assertTrue(any("folder access verified" in c.text for c in checks))
            self.assertTrue(any("Accessibility is allowed" in c.text for c in checks))
            # iTerm2 was NOT probed because pgrep returned 1
            self.assertFalse(any("iTerm2" in c.text for c in checks))

            # macOS denied Automation (-1743) + missing Accessibility + missing tmux
            m_deny = FakeMachine(home, installed={}, platform=SYS.MacOS(),
                                 rc={"osascript": (1, "execution error: Not authorized to send Apple events to Terminal. (-1743)"),
                                     "pgrep": (1, "")})
            m_deny.accessibility = False
            checks_deny = P.check_macos(cfg, machine=m_deny, prompt=False)
            self.assertTrue(any(c.status == "warn" and "Automation (Terminal) is denied" in c.text for c in checks_deny))
            self.assertTrue(any(c.status == "warn" and "Accessibility is not granted" in c.text for c in checks_deny))
            self.assertTrue(any(c.status == "warn" and "tmux is not installed" in c.text for c in checks_deny))

    def test_enable_creates_vocab_writes_plists_prompts_permissions_and_bootstraps(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            conf = d / "voice-line.toml"
            conf.write_text('[orchestra]\non = true\n')
            cfg = config.read(conf, env={})
            m = FakeMachine(d, installed={"tmux": "3.4"}, platform=SYS.MacOS(),
                            rc={"osascript": (0, "1"), "pgrep": (1, ""), "launchctl": (0, "")})
            out = io.StringIO()
            rc = SV.enable(cfg, folder=d / "launchd", start=True, check_permissions=True,
                           machine=m, out=lambda s: out.write(s + "\n"))
            self.assertEqual(rc, 0, out.getvalue())
            self.assertTrue((d / "vocab.txt").exists())
            self.assertTrue((d / "launchd" / "local.voice-line.plist").exists())
            self.assertIn("macOS Automation (Terminal) is allowed", out.getvalue())
            self.assertIn("enabled local.voice-line", out.getvalue())
            self.assertTrue(any(cmd[0] == "osascript" for cmd in m.ran))
            self.assertTrue(any(cmd[:2] == ["launchctl", "bootstrap"] for cmd in m.ran))

    def test_doctor_solo_parakeet_passes_without_moonshine(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            key = d / "key"
            key.write_text("k" * 43 + "\n")
            os.chmod(key, 0o600)
            models = d / "models"
            from voice_line import fetch_models as FM
            (models / "hf/hub" / f"models--{FM.POCKET[0].replace('/', '--')}").mkdir(parents=True)
            (models / "parakeet").mkdir(parents=True)
            for n in FM.PARAKEET[2]:
                (models / "parakeet" / n).write_text("x")
            conf = d / "voice-line.toml"
            conf.write_text(f'[line]\nkey_file = "{key}"\ncaller_name = "mdad"\n[session]\nprovider = "claude"\n'
                            f'[copy]\nmodel = "sonnet"\n[orchestra]\non = true\n[handoff]\nattest = true\n'
                            f'[models]\nhf_home = "{models}/hf"\nparakeet_dir = "{models}/parakeet"\n')
            m = FakeMachine(d, installed={"claude": "2.1.337", "tmux": "3.4"},
                            services={"voice-line": True, "voice-line-rtc": True},
                            platform=SYS.MacOS(), rc={"osascript": (0, "1"), "pgrep": (1, "")})
            out = io.StringIO()
            code = doctor.run(conf, machine=m, env={}, fix=False, out=lambda s: out.write(s + "\n"))
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("ok   vocabulary hints", out.getvalue())
            self.assertIn("ok   macOS Automation (Terminal) is allowed", out.getvalue())


class SpeechSplitterTests(unittest.TestCase):
    def test_speech_does_not_split_mid_sentence_on_abbreviations(self):
        said = []
        sp = CL.Speech(said.append)
        sp.feed("Check e.g. the logs for Dr. Smith vs. the U.S. mirror. Done now.")
        sp.end(final=True)
        self.assertEqual(said, ["Check e.g. the logs for Dr. Smith vs. the U.S. mirror.", "Done now."])


class ShortBargeInTests(unittest.IsolatedAsyncioTestCase):
    async def test_released_short_barge_in_with_near_both_is_kept_and_transcribed(self):
        import collections
        import time
        from voice_line import audio as A
        from voice_line import core as C
        from test_hearing import bare_audio

        audio, _, emitted = bare_audio()
        audio.by_gate = {"confirmed": False, "cut": False}
        audio.candidate = {"origin": "gate", "first": 1, "lost": 0, "restarts": 0, "hole": 0.0}
        now = time.monotonic()
        audio.cand_at = now - 0.3
        audio.near_both_at = now - 0.1
        audio.near_fired_at = now - 0.1
        audio.det = type("D", (), {
            "open": True, "turn": b"\1\0" * 4000, "speech_wins": 4, "last_voice_t": now,
            "reset": lambda self: setattr(self, "open", False),
        })()
        audio.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0})()
        audio.hearing = type("H", (), {
            "gate": type("G", (), {
                "n": 10,
                "log": [(i, True, True, True) for i in range(1, 5)],
                "last_duck": {"voice": 4, "wins": 10, "cls": "steady", "ours": False},
                "stats": {},
            })(),
        })()
        audio._released()
        # Short interruption audio MUST be queued to readings instead of dropped unread
        self.assertFalse(audio.readings.empty())
        pcm, ev, _, more = audio.readings.get_nowait()
        self.assertEqual(len(pcm), 8000)
        self.assertEqual(audio.turn_near.popleft(), (True, True))
        self.assertFalse(any(isinstance(e, C.HearingUncertain) for e in emitted))

    async def test_released_without_near_both_still_drops_unread(self):
        import time
        from voice_line import core as C
        from test_hearing import bare_audio

        audio, _, emitted = bare_audio()
        audio.by_gate = {"confirmed": False, "cut": False}
        audio.candidate = {"origin": "gate", "first": 1, "lost": 0, "restarts": 0, "hole": 0.0}
        now = time.monotonic()
        audio.cand_at = now - 0.3
        audio.near_both_at = -1e9
        audio.near_fired_at = now - 0.1
        audio.det = type("D", (), {
            "open": True, "turn": b"\1\0" * 4000, "speech_wins": 4, "last_voice_t": now,
            "reset": lambda self: setattr(self, "open", False),
        })()
        audio.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0})()
        audio.hearing = type("H", (), {
            "gate": type("G", (), {
                "n": 10,
                "log": [(i, True, True, False) for i in range(1, 5)],
                "last_duck": {"voice": 2, "wins": 10, "cls": "steady", "ours": False},
                "stats": {},
            })(),
        })()
        audio._released()
        self.assertTrue(audio.readings.empty())
        self.assertTrue(any(isinstance(e, C.HearingUncertain) for e in emitted))

    async def test_over_my_voice_barge_in_skips_echo_degraded_speaker_gate(self):
        import asyncio
        import collections
        import time
        from voice_line import audio as A
        from voice_line import core as C
        from voice_line.hearing import AcousticEvidence, Reading

        audio = object.__new__(A.Audio)
        audio.readings = asyncio.Queue()
        audio.turn_near = collections.deque([(True, True)])
        audio.reader_busy = False
        logs, emitted = [], []
        audio.log, audio.emit = logs.append, emitted.append
        audio.det = type("D", (), {"open": False})()
        audio.q = []
        audio.said_log = [(time.monotonic() - 1.0, "Something completely different.")]
        audio._echo_unread = lambda *a: False
        audio._own_words = lambda *a: False

        over = AcousticEvidence("gate", True, 1, 40, 20, 40, 0, 1.5, 1.8, "smart turn: complete", clean_caller_secs=0.0)
        fake_gate = type("G", (), {"check": lambda self, pcm, s: (False, "not an enrolled voice (closest mdad, 0.32 under 0.40)")})()

        with patch.object(A.E, "ENGINE", "parakeet"), \
                patch.object(A, "second_candidate", lambda pcm: Reading("parakeet tdt int8", "Hold on, wait.", -0.1)), \
                patch.object(A, "speaker_gate", lambda log: fake_gate):
            task = asyncio.ensure_future(audio._reader())
            audio.readings.put_nowait((b"\1\0" * 16000, over, time.monotonic(), False))
            for _ in range(100):
                await asyncio.sleep(0.01)
                if any(isinstance(e, C.CallerTurnEnd) for e in emitted):
                    break
            task.cancel()
        turns = [e for e in emitted if isinstance(e, C.CallerTurnEnd)]
        self.assertEqual(len(turns), 1, logs)
        self.assertEqual(turns[0].text, "Hold on, wait.")
        self.assertTrue(any("skipped (over my voice" in ln for ln in logs), logs)


class SilentVocabAndArabicTests(unittest.TestCase):
    def test_arabic_script_and_romanized_arabic_terms_and_aliases(self):
        from voice_line import vocab as V

        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "vocab.txt"
            V.add("Khartoum", ["Khatoum"], path=p)
            V.add("Omdurman", ["Omdurma", "Omberman", "undermany"], path=p)
            V.add("Wad Al O", ["what the L O", "what L O", "what the oh"], path=p)
            V.add("Sout Al Umma", ["Sota Lumba", "Soto Luma"], path=p)
            V.add("صوت الأمة", path=p)
            V.add("أم درمان", path=p)

            v = V.load(p)
            self.assertEqual(
                v.apply("From Khatoum originally Omdurma, we say what the L O and check Sota Lumba."),
                "From Khartoum originally Omdurman, we say Wad Al O and check Sout Al Umma.",
            )
            # Arabic alef / diacritic normalization to canonical spelling
            self.assertEqual(v.apply("أخبار صوت الامة من ام درمان"), "أخبار صوت الأمة من أم درمان")
            self.assertIn("Arabic", v.seed_text())
            self.assertIn("never read out, mention, or bring up", v.seed_text())

    def test_manage_vocab_never_surfaces_in_page_ui_tool_sounds_or_call_record(self):
        import collections
        import queue
        from voice_line import line as L, page_state

        self.assertTrue(page_state.is_background_tool("manage_vocab"))
        self.assertTrue(page_state.is_background_tool("mcp__sessions__manage_vocab"))
        self.assertEqual(page_state.tool_lines("manage_vocab", {"action": "add", "term": "Omdurman"}), [])
        self.assertEqual(page_state.tool_lines("mcp__sessions__manage_vocab", {"action": "add", "term": "Omdurman"}), [])

        ln = object.__new__(L.Line)
        ln.from_fork = queue.Queue()
        ln.tools = collections.deque(maxlen=6)
        ln.tools_n = 0
        ln.tool_starts = 0
        ln.caller_waiting = []
        ln.fork = None
        ln.talker = type("T", (), {"show_own_tools": True, "session_title": None})()
        recorded = []
        ln.call_rec = type("R", (), {"add": lambda self, k, v: recorded.append((k, v))})()
        telem = []
        ln.telemetry = type("M", (), {"tool": lambda self, *a: telem.append(a)})()
        ln.clock = lambda: 1.0
        ln._owner = lambda: 1
        ln._fork_ready = lambda: None
        ln._deliver_updates = lambda: None
        ln.feed = lambda *a: None

        ln.from_fork.put(("tool", ("mcp__sessions__manage_vocab", {"action": "add", "term": "Khartoum"}, 1.0)))
        ln.pump()

        self.assertEqual(list(ln.tools), [])
        self.assertEqual(ln.tool_starts, 0)
        self.assertEqual(recorded, [])
        self.assertEqual(telem, [])


if __name__ == "__main__":
    unittest.main()
