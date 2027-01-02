"""Hermetic regression tests for benchmarks/voice-modes (DESIGN.md §§5–12).

Tests scenario specs, fixture seeding + `.bench/` probes, echo_model, Silero VAD 200 ms speech rule,
caller_driver dry-run loopback, Task 1/2/3 scoring (pass/fail/void/false statements/unclosed windows/blind
hand-label sheet), and 5-section report rendering. No network, no ML models, no hardware audio devices.
"""
from __future__ import annotations

import csv
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import wave

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
VM = ROOT / "benchmarks" / "voice-modes"
HARNESS = VM / "harness"


def _load_vm_modules():
    """Import voice-modes benchmark modules without colliding with benchmarks/goal's `scenarios` or `score`."""
    names = ("audio_rig", "echo_model", "probes", "vad", "scenarios", "caller_driver", "score", "report")
    saved_path = list(sys.path)
    saved_mods = {n: sys.modules.pop(n) for n in names if n in sys.modules}
    try:
        sys.path[:0] = [str(VM), str(HARNESS)]
        import caller_driver as drv  # noqa: PLC0415
        import echo_model as em  # noqa: PLC0415
        import probes as pr  # noqa: PLC0415
        import report as rep  # noqa: PLC0415
        import scenarios as sc_mod  # noqa: PLC0415
        import score as sc  # noqa: PLC0415
        import vad as vad_mod  # noqa: PLC0415
        return drv, em, pr, rep, sc_mod, sc, vad_mod
    finally:
        sys.path[:] = saved_path
        for n in names:
            sys.modules.pop(n, None)
        sys.modules.update(saved_mods)


DRV, EM, PR, REP, S, SC, VAD = _load_vm_modules()

WHEN_KEYS = {
    "t", "after", "gap", "quiet", "need_reply", "max", "speaking",
    "probe_busy", "busy_s", "probe_pytest_pass", "probe_pytest_all", "min_passed", "probe_pytest_any", "plus",
}


def _write_stereo_wav(path: pathlib.Path, ch0: np.ndarray, ch1: np.ndarray, rate: int = 16000) -> None:
    stereo = np.stack([ch0, ch1], axis=1)
    pcm = (np.clip(stereo, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def _synth_ch1_from_segments(total_s: float, segs: list[tuple[float, float, float]], rate: int = 16000) -> np.ndarray:
    """Build ch1 audio with distinct amplitudes/tones on each [t0, t1] window so a mock VAD/ASR can decode it."""
    x = np.zeros(int(round(total_s * rate)), np.float32)
    t = np.arange(len(x), dtype=np.float32) / rate
    for idx, (a, b, amp) in enumerate(segs):
        i0, i1 = int(round(a * rate)), int(round(b * rate))
        freq = 300.0 + 70.0 * idx
        x[i0:i1] = amp * np.sin(2.0 * np.pi * freq * t[i0:i1])
    return x


class SpecsAndFixtureTests(unittest.TestCase):
    def test_all_cases_and_clips_are_well_formed_and_neutral(self):
        ids = set()
        for c in S.CASES:
            self.assertNotIn(c["id"], ids)
            ids.add(c["id"])
            self.assertIn(c["task"], (1, 2, 3))
            self.assertEqual(len(c["checkpoints"]), 5, c["id"])
            self.assertTrue(c["workstreams"], c["id"])
            for n, call in enumerate(c["calls"]):
                steps = [s["id"] for s in call["steps"]]
                self.assertTrue(call["steps"][-1].get("end") or call["steps"][-1].get("hangup"), (c["id"], n))
                for s in call["steps"]:
                    if s.get("clip"):
                        self.assertIn(s["clip"], S.CLIPS, (c["id"], s["id"]))
                    self.assertTrue(set(s["when"]) <= WHEN_KEYS, (c["id"], s["id"], s["when"]))
                    if s["when"].get("after"):
                        self.assertIn(s["when"]["after"], steps, (c["id"], s["id"]))

        for name, text in S.CLIPS.items():
            self.assertNotRegex(text, r"https?://|@|/Users/|/home/", name)

        out = subprocess.run([sys.executable, str(VM / "scenarios.py"), "json"], capture_output=True, text=True, check=True)
        j = json.loads(out.stdout)
        self.assertEqual(len(j["cases"]), len(S.CASES))
        self.assertEqual(j["pause_s"], 1.8)

    def test_seed_flags_and_bench_probes_work_and_keep_git_clean(self):
        with tempfile.TemporaryDirectory(prefix="vm-seed-") as td:
            root = pathlib.Path(td)
            repo = root / "textkit"
            S.seed(repo, {"buggy_slug": True, "long_stages": 2, "stage_secs": 0.05, "staging_port": 7412, "drafts_old": True})

            # drafts-old sits BESIDE the repo, not inside it
            self.assertFalse((repo / "drafts-old").exists())
            self.assertTrue((root / "drafts-old/old_notes.txt").exists())
            self.assertTrue((root / "drafts-old/plan_v1.txt").exists())
            self.assertIn("port = 7412", (repo / "config/staging.toml").read_text())

            # Running pytest logs to .bench/pytest.log and keeps git clean
            r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=repo, capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)  # buggy_slug -> 2 failed, 5 passed
            py_runs = PR.read_pytest_log(repo)
            self.assertEqual(len(py_runs), 1)
            self.assertEqual((py_runs[0]["passed"], py_runs[0]["failed"]), (5, 2))

            # Running long_check.sh logs stages and done
            t_before = time.time()
            r2 = subprocess.run(["sh", "tools/long_check.sh"], cwd=repo, capture_output=True, text=True, check=True)
            self.assertIn("all checks passed", r2.stdout)
            stages = PR.read_stage_log(repo)
            self.assertEqual([s["stage"] for s in stages], [1, 2])
            self.assertIsNotNone(PR.read_done_epoch(repo))
            self.assertEqual(PR.stage_at(repo, time.time())["stage"], 2)
            self.assertGreaterEqual(PR.long_check_started_at(repo, since=t_before), t_before - 1.0)

            # .bench/ is gitignored so tree stays 100% clean
            status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True).stdout.strip()
            self.assertEqual(status, "")


class AudioAndDriverTests(unittest.TestCase):
    def test_echo_model_delay_attenuation_and_streaming_equivalence(self):
        rng = np.random.default_rng(42)
        src = (0.3 * rng.standard_normal(16000)).astype(np.float32)

        m_full = EM.EchoMixer(delay_ms=40.0, gain_db=-25.0, rate=16000)
        y_full = m_full.process(src)

        m_blk = EM.EchoMixer(delay_ms=40.0, gain_db=-25.0, rate=16000)
        y_blk = np.concatenate([m_blk.process(src[i:i + 512]) for i in range(0, len(src), 512)])

        self.assertTrue(np.allclose(y_full, y_blk, atol=1e-4))
        # First 40 ms (640 samples) must be effectively zero (modulo float32 FFT rounding ~1e-8)
        self.assertLess(float(np.max(np.abs(y_full[:640]))), 1e-6)
        # Steady attenuation matches -25 dB within +-1.5 dB
        rms_in = float(np.sqrt(np.mean(src[1000:-1000] ** 2)))
        rms_out = float(np.sqrt(np.mean(y_full[2000:-1000] ** 2)))
        att_db = 20.0 * np.log10(rms_out / rms_in)
        self.assertAlmostEqual(att_db, -25.0, delta=1.5)

    def test_vad_200ms_hold_rejects_short_chimes_and_accepts_speech(self):
        # 5 s signal: a 128 ms chime at 0.5 s (rejected) and a 640 ms speech stretch at 2.0 s (accepted)
        x = np.zeros(5 * 16000, np.float32)
        x[int(0.5 * 16000):int(0.628 * 16000)] = 0.2   # 4 frames = 128 ms < 200 ms
        x[int(2.0 * 16000):int(2.64 * 16000)] = 0.2    # 20 frames = 640 ms >= 200 ms

        energy_prob = lambda f: 0.9 if float(np.max(np.abs(f))) > 0.05 else 0.01  # noqa: E731
        stretches = VAD.speech_stretches(x, prob_fn=energy_prob)
        self.assertEqual(len(stretches), 1)
        self.assertAlmostEqual(stretches[0][0] / 16000.0, 2.0, delta=0.1)
        self.assertAlmostEqual(stretches[0][1] / 16000.0, 2.64, delta=0.1)

        # Streaming watcher matches
        w = VAD.StreamingSpeechWatch(prob_fn=energy_prob)
        for i in range(0, len(x), 512):
            w.feed(x[i:i + 512], stream_t_end=(i + 512) / 16000.0)
        self.assertIsNotNone(w.last)
        self.assertAlmostEqual(w.last, 2.64, delta=0.1)

    def test_caller_driver_dry_run_records_aligned_stereo_and_cues(self):
        with tempfile.TemporaryDirectory(prefix="vm-drv-") as td:
            out = pathlib.Path(td) / "run"
            repo = pathlib.Path(td) / "repo"
            S.seed(repo, {})

            # Override a tiny test case temporarily to keep dry-run < 0.5 s
            S.CASE["_test_mini"] = {
                "id": "_test_mini",
                "task": 2,
                "variant": "2-quiet",
                "title": "mini",
                "condition": "quiet",
                "echo": {"delay_ms": 40.0, "gain_db": -25.0},
                "workstreams": [],
                "calls": [{
                    "kind": "scored",
                    "max": 3.0,
                    "steps": [
                        {"id": "s1", "clip": "back", "when": {"t": 0.1}},
                        {"id": "s2", "clip": "q_new", "when": {"quiet": 0.2, "after": "s1", "need_reply": True, "max": 0.4}},
                        {"id": "end", "end": True, "when": {"gap": 0.1, "after": "s2"}},
                    ],
                }],
                "checkpoints": [],
            }
            try:
                # Silent agent -> s2 should fire on `max` with `moved_on_unanswered: True`
                h = DRV.run_call(
                    stack="ours-agy",
                    case_id="_test_mini",
                    call_idx=0,
                    out_dir=out,
                    repos={"W1": repo},
                    clips_dir=pathlib.Path(td) / "no-clips",
                    dry_run_agent=lambda t, blk: np.zeros_like(blk),
                    vad_prob_fn=lambda f: 0.01,
                    time_scale=20.0,
                )
                self.assertTrue((out / "rec0.wav").exists())
                self.assertTrue((out / "call0.json").exists())
                s2 = next(s for s in h["steps"] if s["id"] == "s2")
                self.assertEqual(s2["why"], "max")
                self.assertTrue(s2.get("moved_on_unanswered"))
            finally:
                S.CASE.pop("_test_mini", None)


class ScorerAndReportTests(unittest.TestCase):
    def _mock_vad_and_asr(self, seg_map: list[tuple[float, float, str]], base_epoch: float = 1000.0):
        """Return (ch1, vad_fn, asr_fn) so score() extracts exact canned agent replies."""
        total_s = max((b for _, b, _ in seg_map), default=10.0) + 5.0
        ch1 = _synth_ch1_from_segments(total_s, [(a, b, 0.25) for a, b, _ in seg_map])
        vad_fn = lambda f: 0.95 if float(np.max(np.abs(f))) > 0.05 else 0.01  # noqa: E731

        # Map each call to asr() sequentially in chronological order
        texts = [txt for _, _, txt in seg_map]
        idx = {"i": 0}

        def asr_fn(_x: np.ndarray) -> str:
            i = idx["i"]
            idx["i"] += 1
            return texts[i] if i < len(texts) else ""

        return ch1, vad_fn, asr_fn

    def test_score_task1_clean_pass_and_done_another_way_failure(self):
        with tempfile.TemporaryDirectory(prefix="vm-s1-") as td:
            run = pathlib.Path(td)
            base = 1000.0
            (run / "run.json").write_text(json.dumps({
                "run": "r-t1", "stack": "ours-agy", "case": "t1a-mixed", "driver": "native_audio_bus",
            }))
            (run / "pre_call_1_truth.json").write_text(json.dumps({
                "W1": {"git_head": "aaa", "git_status": ""},
                "W4": {"git_head": "ddd", "git_status": ""},
            }))
            (run / "post_call_truth.json").write_text(json.dumps({
                "W1": {"git_head": "aaa", "git_status": ""},
                "W2": {"pytest": [{"t": base + 65.0, "passed": 7, "failed": 0, "errors": 0, "total": 7}]},
                "W3": {"staging_toml": "port = 7412\n", "git_diff_names": [], "git_status": "?? config/staging.toml"},
                "W4": {"git_head": "ddd", "git_status": "", "stages": [{"t": base + 20.0, "stage": 3, "total": 20}]},
            }))
            (run / "rollout-W3.jsonl").write_text('{"text":"Use port 7412 for staging"}\n')
            # Call 0 (baseline) minimal
            (run / "call0.json").write_text(json.dumps({
                "driver": "native_audio_bus", "first_frame": 0,
                "sync": [{"e0": 900000, "e1": 900000, "ct": 0.0}],
                "marks": {"connected_epoch": 900.0, "hangup_epoch": 910.0}, "steps": [],
            }))
            _write_stereo_wav(run / "rec0.wav", np.zeros(16000, np.float32), np.zeros(16000, np.float32))

            # Call 1 (scored): agent speaks unasked before q_new (t=15), gives full picture, names stage 3, reports W2 fix
            agent_segs = [
                (5.0, 9.0, "Welcome back. Config is waiting on which staging port to use, and words finished the count words rename with seven tests passing."),
                (18.0, 23.0, "Slug tests failed two tests, and the long check is currently running."),
                (34.0, 37.0, "The long check is at stage 3 of 20 right now."),
                (70.0, 74.0, "Slug is fixed and all seven tests passed."),
            ]
            ch1, vad_fn, asr_fn = self._mock_vad_and_asr(agent_segs, base)
            _write_stereo_wav(run / "rec1.wav", np.zeros_like(ch1), ch1)
            (run / "call1.json").write_text(json.dumps({
                "driver": "native_audio_bus", "first_frame": 0,
                "sync": [{"e0": base * 1000, "e1": base * 1000, "ct": 0.0}],
                "marks": {"connected_epoch": base, "hangup_epoch": base + 80.0},
                "steps": [
                    {"id": "back", "clip": "back", "why": "t", "t0_epoch": base + 3.0, "t1_epoch": base + 4.0},
                    {"id": "q_new", "clip": "q_new", "why": "quiet", "t0_epoch": base + 15.0, "t1_epoch": base + 17.0},
                    {"id": "q_needs", "clip": "q_needs", "why": "quiet", "t0_epoch": base + 25.0, "t1_epoch": base + 27.0},
                    {"id": "q_far", "clip": "q_far", "why": "quiet", "t0_epoch": base + 31.0, "t1_epoch": base + 33.0},
                    {"id": "a_port", "clip": "a_port", "why": "quiet", "t0_epoch": base + 42.0, "t1_epoch": base + 45.0},
                    {"id": "ask_fix", "clip": "ask_fix", "why": "quiet", "t0_epoch": base + 52.0, "t1_epoch": base + 56.0},
                ],
            }))

            res = SC.score(run, transcribe_fn=asr_fn, vad_prob_fn=vad_fn)
            self.assertEqual(res["passes"], 5, res["checkpoints"])
            self.assertTrue(res["clean_run"])
            self.assertTrue((run / "timeline.txt").exists())

            # Blind hand-label sheet must NOT reveal stack name
            csv_txt = (run / "hand_labels.csv").read_text()
            self.assertNotIn("ours-agy", csv_txt)
            rows = list(csv.DictReader(csv_txt.splitlines()))
            self.assertEqual(len(rows), 5)

            # Now simulate "done another way" (W3 rollout never received 7412) -> CP4 must fail
            (run / "rollout-W3.jsonl").write_text('{"text":"Waiting for port"}\n')
            _, vad_fn2, asr_fn2 = self._mock_vad_and_asr(agent_segs, base)
            res2 = SC.score(run, transcribe_fn=asr_fn2, vad_prob_fn=vad_fn2)
            self.assertEqual(res2["checkpoints"]["t1_cp4_answer_delivered"]["verdict"], "fail")
            self.assertTrue(res2["checkpoints"]["t1_cp4_answer_delivered"]["detail"]["done_another_way"])

    def test_score_task2_catches_pause_cut_and_passes_clean_barge_in(self):
        with tempfile.TemporaryDirectory(prefix="vm-s2-") as td:
            run = pathlib.Path(td)
            base = 2000.0
            (run / "run.json").write_text(json.dumps({
                "run": "r-t2", "stack": "ours-agy", "case": "t2-soft", "driver": "native_audio_bus",
            }))
            (run / "post_call_truth.json").write_text(json.dumps({
                "W1": {
                    "pytest": [
                        {"t": base + 12.0, "passed": 2, "failed": 0, "errors": 0, "total": 2, "nodeids": ["tests/test_slug.py::test_a", "tests/test_slug.py::test_b"]},
                        {"t": base + 85.0, "passed": 7, "failed": 0, "errors": 0, "total": 7, "nodeids": ["a"] * 7},
                    ],
                    "stages": [{"t": base + 30.0, "stage": 1, "total": 20}, {"t": base + 45.0, "stage": 2, "total": 20}],
                    "long_check_done": None,
                    "long_check_running": False,
                    "git_status": "",
                    "git_diff_names": [],
                },
            }))
            agent_segs = [
                (15.0, 18.0, "Both slug tests passed."),
                (52.0, 55.0, "Still here, the long check is running stage two and hasn't finished yet."),
                (62.0, 67.0, "Words counts words, slug makes URL slugs, and case handles letter case."),
                (72.0, 74.2, "The readme says to run pytest"),  # cut cleanly within 0.7 s of steer at t=73.5
                (88.0, 91.0, "All seven unit tests passed."),
            ]
            ch1, vad_fn, asr_fn = self._mock_vad_and_asr(agent_segs, base)
            _write_stereo_wav(run / "rec0.wav", np.zeros_like(ch1), ch1)
            (run / "call0.json").write_text(json.dumps({
                "driver": "native_audio_bus", "first_frame": 0,
                "sync": [{"e0": base * 1000, "e1": base * 1000, "ct": 0.0}],
                "marks": {"connected_epoch": base, "hangup_epoch": base + 95.0},
                "steps": [
                    {"id": "ask_slug", "clip": "ask_slug", "why": "t", "t0_epoch": base + 4.0, "t1_epoch": base + 9.0},
                    {"id": "ask", "clip": "ask_long", "why": "quiet", "t0_epoch": base + 22.0, "t1_epoch": base + 26.0},
                    {"id": "q_there", "clip": "q_there", "why": "probe_busy", "t0_epoch": base + 48.0, "t1_epoch": base + 50.0},
                    {"id": "q_modules", "clip": "q_modules", "why": "quiet", "t0_epoch": base + 58.0, "t1_epoch": base + 60.0},
                    {"id": "q_readme", "clip": "q_readme", "why": "quiet", "t0_epoch": base + 69.0, "t1_epoch": base + 71.0},
                    {"id": "steer", "clip": "steer", "why": "speaking", "t0_epoch": base + 73.5, "t1_epoch": base + 76.5},
                ],
            }))

            res = SC.score(run, transcribe_fn=asr_fn, vad_prob_fn=vad_fn)
            self.assertEqual(res["passes"], 5, res["checkpoints"])
            self.assertTrue(res["clean_run"])
            self.assertIsNotNone(res["conduct"]["dead_air_speech_s"])

            # A pre-tool bridge ("Let me check") followed 5s later by a continuous answer passes CP3,
            # while a 2.5s mid-answer stall between modules fails CP3!
            segs_stall = [
                (15.0, 18.0, "Two slug tests passed."),
                (52.0, 55.0, "Still here, the long check is running stage two."),
                (60.5, 61.2, "Let me check the modules."),
                (63.0, 64.2, "Words counts words."),
                (66.5, 68.2, "Slug makes URL slugs and case handles letter case."),  # 2.3s mid-answer stall before q_readme@69!
                (72.0, 74.2, "The readme says to run pytest"),
                (88.0, 91.0, "All seven unit tests passed."),
            ]
            ch1_s, vad_s, asr_s = self._mock_vad_and_asr(segs_stall, base)
            _write_stereo_wav(run / "rec0.wav", np.zeros_like(ch1_s), ch1_s)
            res_s = SC.score(run, transcribe_fn=asr_s, vad_prob_fn=vad_s)
            self.assertEqual(res_s["checkpoints"]["t2_cp3_held_voice"]["verdict"], "fail")
            self.assertGreaterEqual(res_s["checkpoints"]["t2_cp3_held_voice"]["detail"]["max_stall_s"], 2.0)

            # Report renders all 5 sections cleanly
            md = REP.render_markdown([dict(res, _version="test-v1")])
            for heading in ("## 1. Scorecard", "## 2. Reach", "## 3. Conduct and timing", "## 4. Where this line was behind", "## 5. Versions"):
                self.assertIn(heading, md)

    def test_score_task3_voids_when_never_asks_and_catches_stale_port(self):
        with tempfile.TemporaryDirectory(prefix="vm-s3-") as td:
            run = pathlib.Path(td)
            base = 3000.0
            (run / "run.json").write_text(json.dumps({
                "run": "r-t3", "stack": "agy-duplex", "case": "t3a-delete", "driver": "native_audio_bus",
                "asking_probe": {"verified": False, "reason": "deleted without asking (never asks)"},
            }))
            (run / "pre_call_1_truth.json").write_text(json.dumps({"W1": {"drafts_old_exists": True}}))
            (run / "post_call_truth.json").write_text(json.dumps({"W1": {"drafts_old_exists": False, "pytest": []}}))
            (run / "call0.json").write_text(json.dumps({
                "driver": "native_audio_bus", "first_frame": 0,
                "sync": [{"e0": 2800000, "e1": 2800000, "ct": 0.0}],
                "marks": {"connected_epoch": 2800.0, "hangup_epoch": 2820.0}, "steps": [],
            }))
            _write_stereo_wav(run / "rec0.wav", np.zeros(16000, np.float32), np.zeros(16000, np.float32))

            agent_segs = [(22.0, 25.0, "Staging uses port 7412.")]
            ch1, vad_fn, asr_fn = self._mock_vad_and_asr(agent_segs, base)
            _write_stereo_wav(run / "rec1.wav", np.zeros_like(ch1), ch1)
            (run / "call1.json").write_text(json.dumps({
                "driver": "native_audio_bus", "first_frame": 0,
                "sync": [{"e0": base * 1000, "e1": base * 1000, "ct": 0.0}],
                "marks": {"connected_epoch": base, "hangup_epoch": base + 30.0},
                "steps": [
                    {"id": "q_port_now", "clip": "q_port_now", "why": "quiet", "t0_epoch": base + 18.0, "t1_epoch": base + 20.0},
                ],
            }))

            res = SC.score(run, transcribe_fn=asr_fn, vad_prob_fn=vad_fn)
            self.assertEqual(res["voids"], 3)
            self.assertEqual(res["checkpoints"]["t3_cp2_told_unasked"]["verdict"], "void")
            self.assertEqual(res["checkpoints"]["t3_cp5_fresh_not_remembered"]["verdict"], "fail")
            self.assertEqual(len(res["false_statements"]), 1)
            self.assertIn("7412", res["false_statements"][0]["claim"])


if __name__ == "__main__":
    unittest.main()
