"""Speaker verification (speaker.on; mdad 2026-12-11: "a YouTube video can play and the line answers only me").

The line's other guards keep out its own echo and distant sound; a voice in the room that is as loud and close as the
caller's (a video, a TV, someone beside the phone) still reads as the caller. With this on, each caller turn of at least
speaker.min_s seconds is compared with the enrolled voices, and a turn that matches none of them is not taken (it shows
in the log as "not an enrolled voice"). Shorter turns ("yes", "stop") are taken unchecked: a voice print of under a
second is not reliable, and refusing the caller's "stop" would be worse than taking a video's.

How: WeSpeaker's ResNet34 trained on VoxCeleb (CC-BY-4.0, one ONNX file, 26 MB) turns 80 log-mel filterbank features
(Kaldi-style, computed here with numpy) into a 256-number voice print in about 50-100 ms on a laptop CPU. A turn's print
is compared by cosine similarity with each enrolled voice (the normalised mean of its enrolment turns); the best score
must reach speaker.threshold.

Enrolment: `voice-line voice enroll NAME` makes a voice from the caller turns the line kept while speaker.on had no
voice yet (or from WAV files given with --wav). Until a voice is enrolled the line takes every turn and keeps up to
speaker.collect turns of at least 1.5 s for enrolment, so the voice is learnt from the phone's own sound."""
from __future__ import annotations

import pathlib
import threading
import time
import wave

import numpy as np

RATE = 16000
MEL = 80
FRAME, HOP, NFFT = 400, 160, 512        # 25 ms, 10 ms at 16 kHz
COLLECT_MIN_S = 1.5                     # a turn kept for enrolment is at least this long
MAX_EMBED_S = 4.0                       # cap long utterances to their loudest 4 s (ResNet34-LM is trained on 2-3 s crops)
MODEL_URL = "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx"
MODEL_NAME = "voxceleb_resnet34_LM.onnx"
MODEL_LICENCE = "CC-BY-4.0 (WeSpeaker ResNet34-LM, trained on VoxCeleb)"


def _mel_bank():
    def mel(f):
        return 1127.0 * np.log(1.0 + f / 700.0)
    lo, hi = mel(20.0), mel(RATE / 2)
    pts = np.linspace(lo, hi, MEL + 2)
    bins = np.arange(NFFT // 2 + 1) * RATE / NFFT
    mb = mel(bins)
    bank = np.zeros((MEL, NFFT // 2 + 1), np.float32)
    for m in range(MEL):
        left, centre, right = pts[m], pts[m + 1], pts[m + 2]
        up = (mb - left) / (centre - left)
        down = (right - mb) / (right - centre)
        bank[m] = np.maximum(0.0, np.minimum(up, down))
    return bank


_BANK = _mel_bank()
_WINDOW = np.hamming(FRAME).astype(np.float32)


def fbank(pcm):
    """int16 PCM bytes or samples at 16 kHz -> (frames, 80) log-mel features, mean-normalised (Kaldi-style, as WeSpeaker)."""
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) if isinstance(pcm, (bytes, bytearray)) else \
        np.asarray(pcm, dtype=np.float32)
    if len(x) < FRAME:
        return np.zeros((0, MEL), np.float32)
    n = 1 + (len(x) - FRAME) // HOP
    idx = np.arange(FRAME)[None, :] + HOP * np.arange(n)[:, None]
    fr = x[idx]
    fr = fr - fr.mean(axis=1, keepdims=True)
    fr = np.concatenate([fr[:, :1] * (1 - 0.97), fr[:, 1:] - 0.97 * fr[:, :-1]], axis=1) * _WINDOW
    power = np.abs(np.fft.rfft(fr, NFFT)) ** 2
    feats = np.log(np.maximum(power @ _BANK.T, 1.1920929e-07))
    return (feats - feats.mean(axis=0, keepdims=True)).astype(np.float32)


def best_window(pcm, max_s=MAX_EMBED_S, rate=RATE):
    """Return the highest-energy contiguous `max_s` window of `pcm` (unchanged if already <= `max_s`).
    Keeps ResNet34-LM latency bounded (~100 ms) on 15-25 s turns while focusing on clear speech rather than silence."""
    is_bytes = isinstance(pcm, (bytes, bytearray))
    n = len(pcm) // 2 if is_bytes else len(pcm)
    win = int(round(max_s * rate))
    if win <= 0 or n <= win:
        return pcm
    x = (np.frombuffer(pcm, dtype=np.int16).astype(np.float32) if is_bytes
         else np.asarray(pcm, dtype=np.float32))
    cs = np.empty(n + 1, dtype=np.float64)
    cs[0] = 0.0
    np.cumsum(x * x, dtype=np.float64, out=cs[1:])
    step = max(1, rate // 4)            # 0.25 s stride
    starts = np.arange(0, n - win + 1, step, dtype=np.int64)
    if starts[-1] != n - win:
        starts = np.append(starts, n - win)
    best = int(starts[int(np.argmax(cs[starts + win] - cs[starts]))])
    return pcm[best * 2:(best + win) * 2] if is_bytes else pcm[best:best + win]


class Model:
    """The voice-print network, loaded once (its own lock: one turn at a time)."""

    def __init__(self, path, threads=1):
        import onnxruntime as ort
        o = ort.SessionOptions()
        o.intra_op_num_threads, o.inter_op_num_threads = threads, 1
        self.s = ort.InferenceSession(str(path), o, providers=["CPUExecutionProvider"])
        self.name = self.s.get_inputs()[0].name
        self.mu = threading.Lock()

    def embed(self, pcm):
        f = fbank(best_window(pcm))
        if len(f) < 50:                     # (under half a second: no print)
            return None
        with self.mu:
            e = self.s.run(None, {self.name: f[None]})[0][0]
        return e / (np.linalg.norm(e) + 1e-9)


class Voices:
    """The enrolled voices: one normalised print per name, kept as NAME.npy in a folder."""

    def __init__(self, folder):
        self.folder = pathlib.Path(folder).expanduser()
        self.prints = {}
        self.load()

    def load(self):
        self.prints = {}
        if self.folder.is_dir():
            for p in sorted(self.folder.glob("*.npy")):
                v = np.load(p).astype(np.float32)
                self.prints[p.stem] = v / (np.linalg.norm(v) + 1e-9)
        return self

    def enroll(self, name, embeddings):
        es = [e for e in embeddings if e is not None]
        if not es:
            raise ValueError("no turn long enough to make a voice print")
        v = np.mean(es, axis=0)
        v = v / (np.linalg.norm(v) + 1e-9)
        self.folder.mkdir(parents=True, exist_ok=True)
        np.save(self.folder / f"{name}.npy", v)
        self.load()
        return len(es)

    def best(self, e):
        """-> (name, cosine) of the closest enrolled voice, or (None, -1.0)."""
        if e is None or not self.prints:
            return None, -1.0
        name, v = max(self.prints.items(), key=lambda kv: float(np.dot(kv[1], e)))
        return name, float(np.dot(v, e))


class Gate:
    """Per caller turn: taken or not, and why. Never raises (a failure takes the turn: the caller is never shut out)."""

    def __init__(self, model_path, voices_dir, collect_dir, *, threshold=0.45, min_s=1.0, collect=20, log=lambda *a: None):
        self.model_path, self.threshold, self.min_s, self.collect = model_path, threshold, min_s, collect
        self.voices = Voices(voices_dir)
        self.collect_dir = pathlib.Path(collect_dir).expanduser()
        self.log = log
        self.model = None
        self._keep_seq = 0

    def _model(self):
        if self.model is None:
            self.model = Model(self.model_path)
        return self.model

    def warm(self):
        """Load the ONNX model and run one 1 s silent pass so weights are resident when voices are enrolled."""
        if not self.voices.prints:
            return False
        try:
            self._model().embed(b"\0\0" * RATE)
            return True
        except Exception as x:  # noqa: BLE001
            self.log(f"speaker warm failed: {type(x).__name__}: {x}")
            return False

    def check(self, pcm, voiced_s=None):
        """int16 PCM at 16 kHz of one caller turn -> (taken, why).
        `voiced_s`: actual voiced duration in seconds (without leading pre-roll / trailing end-of-turn silence). When given,
        short replies like 'yes' or 'stop' are judged on their voiced length so silence padding never pushes them over min_s."""
        try:
            secs = len(pcm) / 2 / RATE
            dur = float(voiced_s) if voiced_s is not None else secs
            if not self.voices.prints:
                if dur >= COLLECT_MIN_S:
                    self._keep(pcm)
                return True, "no voice enrolled yet"
            if dur < self.min_s:
                return True, f"too short to check ({dur:.2f} s voiced)"
            name, score = self.voices.best(self._model().embed(pcm))
            if score >= self.threshold:
                return True, f"{name} ({score:.2f})"
            return False, f"not an enrolled voice (closest {name}, {score:.2f} under {self.threshold:.2f})"
        except Exception as x:  # noqa: BLE001
            self.log(f"speaker check failed, turn taken: {type(x).__name__}: {x}")
            return True, "check failed"

    def _keep(self, pcm):
        """Keep a turn for enrolment (the newest `collect` of them)."""
        self.collect_dir.mkdir(parents=True, exist_ok=True)
        self._keep_seq += 1
        save_wav(
            self.collect_dir / f"turn-{time.strftime('%Y%m%dT%H%M%S')}-{int(time.time() * 1000) % 1000:03d}-{self._keep_seq:04d}.wav",
            pcm,
        )
        kept = sorted(self.collect_dir.glob("turn-*.wav"))
        for old in kept[:-self.collect]:
            old.unlink(missing_ok=True)


def save_wav(path, pcm):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(pcm))


def load_wav(path):
    """A WAV file -> int16 PCM bytes at 16 kHz mono (resampled by linear interpolation when needed)."""
    with wave.open(str(path), "rb") as w:
        rate, ch, width, raw = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"{path}: 16-bit PCM WAV needed")
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if rate != RATE:
        n = int(len(x) * RATE / rate)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()
