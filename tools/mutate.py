"""Seen red: each rule's tests run against a copy of the code with that rule broken, and must FAIL; then against the real code,
and must pass. Run: python3 tools/mutate.py  (needs pytest; copies into a temporary directory; the tree is not changed)."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent.parent
MUTATIONS = [
    # (rule, file, test selector, old, new)
    ("R1", "voice_line/core.py", "test_core.py::R1_every_sentence_ends_once",
     "        if caller_sound(i.evidence):", "        if False and caller_sound(i.evidence):"),
    ("R4", "voice_line/core.py", "test_core.py::R4_callers_words_and_one_label_line",
     '+ "\\n" + "\\n".join(w["text"] for w in words if w.get("text"))',
     '+ "\\nThe caller asks you to: " + " ".join(w["text"].strip() for w in words)'),
    ("R6", "voice_line/core.py", "test_core.py::R6_presence_from_the_door",
     "        if self.there is False and not back:", "        if False:"),
    ("R6-durable", "voice_line/core.py", "test_core.py::R6_presence_from_the_door::test_held_words_survive_a_restart_and_go_in_on_return_told_once",
     '        elif k == "hold":\n            self.holding +=', '        elif k == "hold_":\n            self.holding +='),
    ("record-late", "voice_line/record.py", "test_door.py::Record_facts::test_a_record_that_appears_later_is_read_from_its_first_line",
     "            self.absent = True\n            return []\n        path = pathlib.Path(path)", "            return []\n        path = pathlib.Path(path)"),
    ("door-presence", "voice_line/door.py", "test_door.py::Presence_from_the_door",
     "!= str(d.get(self.platform.start_field)):", "!= str(d.get(self.platform.start_field)) and False:"),
    ("platform-macos-start", "voice_line/system.py", "test_system.py::MacOS_reads_the_start_as_ps_prints_it",
     "t = time.gmtime(seconds)", "t = time.localtime(seconds)"),
    ("handoff-watch", "voice_line/handoff.py", "test_handoff.py::Inbox::test_tools_refused_in_the_turn_it_started_are_a_failure_with_the_real_reason",
     '            elif kind == "refused" and self.watch_s > 0:', '            elif kind == "refused_" and self.watch_s > 0:'),
    # the audio fixes of 2026-11-28 (self-interruption, long answers not caught)
    ("A-endpoint-hold", "voice_line/ears.py", "test_audio_endpoint.py::Endpoint::test_mid_thought_pause_does_not_end_the_turn",
     "        if self.asked == 1 and not (prob", "        if False and not (prob"),
    ("A-soft-split", "voice_line/ears.py", "test_audio_endpoint.py::Endpoint::test_the_longest_turn_is_split_at_a_pause_not_mid_word",
     "elif len(self.turn) / 2 / RATE >= SOFT_TURN_SECS and", "elif False and"),
    ("A-steady-coherence", "voice_line/gate.py", "test_audio_echo.py::EchoNeverCaller::test_a_canceller_leak_of_my_own_voice_is_not_caller",
     "            if is_caller and self._ours():\n", "            if is_caller and onset and self._ours():\n"),
    ("A-own-words", "voice_line/audio.py", "test_audio_own_words.py",
     "        if result.accepted and self._own_words(result.text, acoustic):", "        if False:"),
    ("A-no-duck", "voice_line/audio.py", "test_audio_own_words.py::NoProvisionalDuck",
     "        if DUCK_DB < 0:\n", "        if True:\n"),
    ("A-echo-unread", "voice_line/audio.py", "test_audio_own_words.py::NoReplyToMyOwnEcho",
     "        if self._echo_unread(result, acoustic, readings):", "        if False:"),
    ("R3-quiet-after-caller", "voice_line/core.py", "test_round3.py::Never_over_caller::test_nothing_starts_within_the_quiet_after_callers_last_sound",
     "                or self._at - self.caller_last < (max(", "                or False and self._at - self.caller_last < (max("),
    ("R3-dc-once", "voice_line/core.py", "test_round3.py::Never_over_caller::test_didnt_catch_at_most_once_per_silence",
     "            if not self.dc_owed:", "            if True:"),
    ("R3-no-sayback", "voice_line/core.py", "test_round3.py::No_say_back::test_readings_differing_only_in_case_punctuation_and_two_small_words_post_unmarked",
     "and not near_same(i.text, i.other)", "and i.text != i.other"),
    ("R4-quiet-from-voice", "voice_line/core.py", "test_round3.py::Never_over_caller::test_the_quiet_runs_from_callers_last_voice_not_from_the_turn_end",
     "            self.caller_last = max(self.caller_last, at - ago)", "            self.caller_last = at"),
    ("R5-near-signal", "voice_line/audio.py", "test_round5.py::Near_end_signal",
     "and e_can >= e_raw * 10 ** (-NEAR_RESID_DB / 10)", "and True"),
    ("R5-partial-pause", "voice_line/audio.py", "test_round5.py::Final_reading_first",
     'or getattr(d, "silence", 0.0) >= PARTIAL_PAUSE_S:', ":"),
    ("R6-two-speed", "voice_line/audio.py", "test_round6.py::Two_speed_stop::test_canceller_alone_pauses_only_after_the_long_run",
     "fire = self.near_caller_run >= NEAR_WINS or self.near_run >= NEAR_SLOW_WINS", "fire = self.near_run >= NEAR_WINS"),
    ("R6-fast-end", "voice_line/ears.py", "test_round6_speed.py::Fast_end::test_a_confident_complete_ends_a_long_turn_at_half_a_second",
     "if self.asked == 1 and not (prob is not None and prob >= FAST_PROB):", "if self.asked == 1 and not (prob is not None and prob >= FAST_PROB and self.speech_wins * WIN_SECS < FAST_VOICED_SECS):"),
    ("R6-continued", "voice_line/core.py", "test_round6_speed.py::Continued",
     "        if not back and self.last_post_at is not None and 0 <=", "        if False and self.last_post_at is not None and 0 <="),
    ("R6-partial-echo", "voice_line/audio.py", "test_round6_transcript.py::Streamed::test_no_partials_for_my_echo",
     'if c is not None and c.get("origin") == "gate" and self.near_fired_at', 'if False and self.near_fired_at'),
    ("R7-fresh-hearing", "voice_line/audio.py", "test_round5.py::Never_start_on_stale_hearing",
     " or now - getattr(self, \"last_window_at\", now) > MIC_FRESH_S", ""),
    ("R8-both-agree", "voice_line/audio.py", "test_round8.py::Posting::test_canceller_alone_does_not_post",
     "            if mine or lone or not (near or stop):", "            if mine or lone or not (near_any or stop):"),
    ("R8-own-text", "voice_line/audio.py", "test_round8.py::Posting::test_my_own_words_are_not_posted_even_when_both_agree",
     "            mine = any(self._own_text(r.text, since) for r in texts)", "            mine = False"),
    ("R8-pause-in-place", "voice_line/core.py", "test_round5.py::Near_end_voice_pauses_at_once",
     '            self._out.append(Pause("near-end voice"))\n            self.paused, self.near_cut_at = True, self._at',
     '            self._out.append(Cut("near-end voice"))\n            self._cut_air("near-end voice")\n            self.near_cut_at = self._at'),
    ("R8-lone-word", "voice_line/audio.py", "test_round8.py::One_word_over_my_voice",
     "            if mine or lone or not (near or stop):", "            if mine or not (near or stop):"),
    ("C-one-take", "voice_line/capture.py", "test_capture.py::OneTake::test_one_take_then_refused_and_kept_private",
     "    if taken():\n        return 409,", "    if False:\n        return 409,"),
    ("R8-raw-new-start", "voice_line/audio.py", "test_round5.py::Never_start_a_new_line_over_a_raw_voice",
     "        return (now - getattr(self, \"last_played_at\", -1e9) >= NEW_START_GAP_S", "        return False and (now - getattr(self, \"last_played_at\", -1e9) >= NEW_START_GAP_S"),
    ("R8-hold-at-sound", "voice_line/audio.py", "test_round5.py::Hold_is_checked_at_the_first_sound",
     "        while self._hold_start() and gen == self.gen", "        while False and gen == self.gen"),
    ("R8-own-text-spelling", "voice_line/audio.py", "test_round8.py::Own_text_spelling",
     "    if a == b:\n        return True\n    if len(a) >= 5", "    return a == b\n    if len(a) >= 5"),
    ("R9-reply-one-turn", "voice_line/core.py", "test_reply_stream.py::One_turn_for_the_answer::test_all_sentences_go_to_the_mouth_as_one_turn",
     '        if p.kind == "talk":\n            # round 9', '        if False:\n            # round 9'),
    ("T1-talker-mode-words", "voice_line/core.py", "test_talker.py::End_to_end",
     "        self._out.append(ToTalker(uid, text))", "        pass"),
    ("T1-flag-marker", "voice_line/line.py", "test_talker.py::End_to_end",
     '        self._post_marker(f"[my phone call {self.call_id} · {kind} ·', '        (f"[my phone call {self.call_id} · {kind} ·'),
    ("A-canceller-agrees", "voice_line/gate.py", "test_audio_echo.py::RawWitnessNeedsTheCancellerToAgree",
     "            if is_caller and RESID_DB and e_can < e_raw", "            if False and e_can < e_raw"),
]


def run(where, selector):
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", f"tests/{selector}"], cwd=where, capture_output=True, text=True)
    return r.returncode, (r.stdout.strip().splitlines() or [""])[-1]


def main():
    bad = 0
    for rule, name, selector, old, new in MUTATIONS:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            for f in [*HERE.glob("l_*.py"), *HERE.glob("l_*.json"), *HERE.glob("lab_*.py"), HERE / "voice_line/audio.py", HERE / "voice_line/hearing.py"]:
                shutil.copy(f, tmp)
            shutil.copytree(HERE / "tests", tmp / "tests", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(HERE / "tools", tmp / "tools", ignore=shutil.ignore_patterns("__pycache__"))
            src = (tmp / name).read_text()
            if src.count(old) != 1:
                print(f"{rule}: mutation does not apply ({src.count(old)} matches)")
                bad += 1
                continue
            (tmp / name).write_text(src.replace(old, new))
            code, tail = run(tmp, selector)
            stamp = time.strftime("%H:%M:%SZ", time.gmtime())
            print(f"{stamp} {rule:13} broken -> {'RED' if code else 'still green (BAD)'}: {tail}")
            bad += code == 0
        code, tail = run(HERE, selector)
        print(f"{time.strftime('%H:%M:%SZ', time.gmtime())} {rule:13} real   -> {'green' if code == 0 else 'RED (BAD)'}: {tail}")
        bad += code != 0
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
