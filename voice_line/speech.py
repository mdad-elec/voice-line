"""The streaming voice (the mouth): one continuous voice stream per utterance (design 2026-11-14 §2.1, target 1).

Why (a real phone call, review §2): every false self-cut sat at the onset of a new audio piece. An earlier voice made one fresh
Pocket synthesis per clause: each starts from a new decoder (a fade-in from silence), ends on the model's own tail
silence, and so is a new playback onset for the phone's echo canceller, which leaks a burst of our voice at onsets.

An utterance is ONE stream here:
  - one Mimi decoder state for the whole utterance: it is decoded as one signal, a clause boundary is never a decoder
    restart (no fade-in from silence, no click);
  - the first clause is said alone (the first word must not wait for the rest), then everything queued is said as ONE
    segment, so later clauses keep sentence prosody instead of each ending on its own full stop;
  - no silence inside an utterance lasts MAX_PAUSE_SECS or more, wherever it comes from (the model's own pause at a
    full stop, its tail after a segment, the next segment's lead): the pause is kept, shortened to MAX_PAUSE_SECS, which
    is under the gate's onset rule (`gate.QUIET_WINS` x 32 ms). Inside an utterance there is no onset; an onset
    exists only where the conversation has one: the start of the agent's turn, or a real wait for its next words.
Measured in bench/mouth_bench.py (notebook B17). Carrying the flow model's state from one segment into the next was
measured too and REJECTED: the model repeats or drops the second segment (word agreement 0.23-0.4 against 0.93-1.0).

Blocking generators, one segment of one utterance at a time on the model (`voice.MOUTH.lock`). Generation and
decoding run in two threads, as Pocket's own streaming does.
"""
from __future__ import annotations

import copy
import queue
import re
import threading

import numpy as np

from . import config

MAX_PAUSE_SECS = config.settings().speech.max_pause_s
EOS_FRAMES = config.settings().speech.eos_frames           # latents generated after the model's end of speech
SILENT = 10 ** (-50 / 20)                                                  # a 10 ms frame under this RMS counts as silence


def _prep(model, text):
    from pocket_tts.models.text_chunking import prepare_text_prompt
    t, _ = prepare_text_prompt(text, model.pad_with_spaces_for_short_inputs, model.remove_semicolons, model.append_terminal_punctuation,
                               model.capitalize_first_letter, model.replace_characters)
    return t


class Stream:
    """One utterance's voice. `segment(text, last)` yields float32 chunks at `rate` while it is being made."""

    def __init__(self, mouth, voice, stop: threading.Event | None = None, max_secs=240.0):
        from pocket_tts.modules.stateful_module import init_states
        mouth.load(voice)
        self.mouth, self.voice = mouth, voice
        self.model = m = mouth.model
        self.stop = stop or threading.Event()
        self.steps = int(m.mimi.encoder_frame_rate / m.mimi.frame_rate)
        self.mimi_state = init_states(m.mimi, batch_size=1, sequence_length=int(max_secs * m.mimi.frame_rate) * self.steps)
        self.rate = int(m.sample_rate)
        self.frame = self.rate // 100
        self.max_pause = int(MAX_PAUSE_SECS * 100)              # in 10 ms frames
        self.quiet = 0                                           # 10 ms frames of silence in a row, so far
        self.started = False                                     # any sound sent yet (lead silence of the line is dropped)
        self.rest = np.zeros(0, dtype=np.float32)                # < 10 ms carried to the next chunk
        self.fade = True
        self.segments = 0
        self.secs = 0.0
        self.pauses_shortened = 0

    # ------------------------------------------------------------------ the pause rule
    def _shape(self, a, flush=False):
        """Audio in -> audio out with every silence inside the utterance kept under MAX_PAUSE_SECS. Silence is passed on
        AS IT COMES (the page's timeline must not wait for it) up to MAX_PAUSE_SECS; beyond that it is dropped, so the next
        sound follows a natural pause instead of a gap that reads as a new onset. The line's own lead silence is dropped."""
        x = np.concatenate([self.rest, a]) if len(self.rest) else a
        n = len(x) // self.frame
        self.rest = x[n * self.frame:]
        out = []
        for i in range(n):
            f = x[i * self.frame:(i + 1) * self.frame]
            if float(np.sqrt(np.mean(f * f))) < SILENT:
                self.quiet += 1
                if not self.started:
                    continue
                if self.quiet <= self.max_pause:
                    out.append(f)
                elif self.quiet == self.max_pause + 1:
                    self.pauses_shortened += 1
                continue
            self.quiet = 0
            self.started = True
            out.append(f)
        if flush:
            self.rest = np.zeros(0, dtype=np.float32)
        return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)

    def gap(self):
        """The page ran dry waiting for this line's next words: that silence was the pause already."""
        self.quiet = self.max_pause + 1

    # ------------------------------------------------------------------ one segment
    def chunks(self, text):
        """THE MODEL'S OWN UNIT. Pocket TTS speaks short texts: its own generate() cuts anything longer into chunks of at most
        MAX_TOKEN_PER_CHUNK tokens (whole sentences; an over-long sentence at its commas) and makes each one separately. Text
        reaches the model only through here, so no caller can hand it more than that. (Seen on an early phone call:
        nine sentences given as one 185-token piece came out as words for 25 s, then nonsense, then noise.) A piece with no
        sentence end or comma to cut at is halved between words until it fits."""
        from pocket_tts.default_parameters import MAX_TOKEN_PER_CHUNK
        from pocket_tts.models.text_chunking import split_into_best_sentences
        m = self.model
        tok = m.flow_lm.conditioner.tokenizer

        def fit(t):
            words = t.split()
            if len(words) < 2 or len(tok(t.strip())[0]) <= MAX_TOKEN_PER_CHUNK:
                return [t]
            return fit(" ".join(words[:len(words) // 2])) + fit(" ".join(words[len(words) // 2:]))

        out = []
        for c in split_into_best_sentences(tok, text, MAX_TOKEN_PER_CHUNK, m.pad_with_spaces_for_short_inputs, remove_semicolons=m.remove_semicolons,
                                           append_terminal_punctuation=m.append_terminal_punctuation, capitalize_first_letter=m.capitalize_first_letter,
                                           replace_characters=m.replace_characters):
            out += fit(c)
        return out

    def segment(self, text, last=True):
        """Say `text` through this utterance's one decoder: each of the model's own chunks in turn."""
        for chunk in self.chunks(text):
            yield from self._chunk(chunk)
        self.segments += 1
        if last:
            self._shape(np.zeros(0, dtype=np.float32), flush=True)

    def _chunk(self, text):
        import torch
        from pocket_tts.modules.stateful_module import increment_steps
        m = self.model
        prompt = _prep(m, text)
        lat_q, res_q = queue.Queue(), queue.Queue()

        def generate(st, prepared, max_gen):
            try:
                with torch.no_grad():
                    x = torch.full((1, 1, m.flow_lm.ldim), float("NaN"), dtype=m.flow_lm.dtype)
                    eos = None
                    for step in range(max_gen):
                        if self.stop.is_set():
                            break
                        lat, is_eos = m._run_flow_lm_and_increment_step(model_state=st, backbone_input_latents=x)
                        if bool(is_eos.item()) and eos is None and step >= m._MIN_FRAMES_BEFORE_EOS:
                            eos = step
                        if eos is not None and step >= eos + EOS_FRAMES:
                            break
                        lat_q.put(lat)
                        x = lat
            except Exception as e:  # noqa: BLE001
                res_q.put(("error", e))
            lat_q.put(None)

        def decode():
            try:
                with torch.no_grad():
                    done = False
                    while not done:
                        if self.stop.is_set():
                            break
                        lat = lat_q.get()
                        if lat is None or self.stop.is_set():
                            break
                        lats = [lat]
                        while True:
                            try:
                                nxt = lat_q.get_nowait()
                            except queue.Empty:
                                break
                            if nxt is None:
                                done = True
                                break
                            lats.append(nxt)
                        if self.stop.is_set():
                            break
                        audio = m.mimi.decode_from_latent(torch.cat(lats, dim=1) * m.flow_lm.emb_std + m.flow_lm.emb_mean, self.mimi_state)
                        increment_steps(m.mimi, self.mimi_state, increment=self.steps * len(lats))
                        res_q.put(("audio", audio[0, 0].detach().cpu().numpy().astype(np.float32)))
            except Exception as e:  # noqa: BLE001
                res_q.put(("error", e))
            res_q.put(("done", None))

        with self.mouth.lock:
            with torch.no_grad():
                st = copy.deepcopy(self.mouth.states[self.voice])
                prepared = m.flow_lm.conditioner.prepare(prompt)
                max_gen = m._estimate_max_gen_len(prepared.shape[1])
                m._expand_kv_cache(st, sequence_length=m._flow_lm_current_end(st) + prepared.shape[1] + max_gen)
                m._run_flow_lm_and_increment_step(model_state=st, text_tokens=prepared)
            g = threading.Thread(target=generate, args=(st, prepared, max_gen), daemon=True)
            d = threading.Thread(target=decode, daemon=True)
            g.start(), d.start()
            err = None
            while True:
                kind, val = res_q.get()
                if kind == "done":
                    break
                if kind == "error":
                    err = val
                    continue
                if self.stop.is_set():
                    continue
                a = val
                if self.fade:
                    k = min(len(a), self.rate // 200)
                    a[:k] *= np.linspace(0, 1, k, dtype=np.float32)
                    self.fade = False
                a = self._shape(a, flush=False)
                if len(a):
                    self.secs += len(a) / self.rate
                    yield a
            g.join(), d.join()
        if err is not None:
            raise err


# ---------------------------------------------------------------------------------------------------------- measures
def gaps(x, rate, min_secs=0.06):
    """-> [(start s, length s)] of silences (10 ms frames under -50 dBFS) inside a signal, its own edges excluded."""
    f = rate // 100
    n = len(x) // f
    if n == 0:
        return []
    loud = np.sqrt(np.mean(x[:n * f].reshape(n, f) ** 2, axis=1)) >= SILENT
    idx = np.flatnonzero(loud)
    if len(idx) == 0:
        return []
    out, run = [], None
    for i in range(idx[0], idx[-1] + 1):
        if not loud[i]:
            run = i if run is None else run
        elif run is not None:
            if (i - run) / 100 >= min_secs:
                out.append((round(run / 100, 2), round((i - run) / 100, 2)))
            run = None
    return out


def onsets(x, rate, quiet_secs=0.32):
    """How many times sound starts after >= `quiet_secs` of silence, the line's own start included: the gate's onset rule
    (`gate.QUIET_WINS` x 32 ms) applied to what we play."""
    return 1 + sum(1 for _, g in gaps(x, rate) if g >= quiet_secs) if len(x) and np.max(np.abs(x)) >= SILENT else 0


def split_first(text):
    """-> (the line's first clause, the rest). The first clause is a sentence, or 3+ words before a comma."""
    m = re.match(r"\s*(.+?[.!?;:])(\s+|$)", text)
    c = re.match(r"\s*((?:\S+\s+){2,}?\S*?,)(\s+)", text)
    if c and (not m or c.end() < m.end()):
        m = c
    if not m:
        return text.strip(), ""
    return m.group(1).strip(), text[m.end():].strip()
