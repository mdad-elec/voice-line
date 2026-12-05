"""Moonshine (Useful Sensors, MIT) on this machine's CPU with plain onnxruntime: a recogniser that encodes only what was said
(Whisper always encodes 30 s), so a short turn costs a fraction of a second. Weights: UsefulSensors/moonshine on Hugging
Face, `onnx/merged/<size>/float`. The decode loop is greedy and written here so every token's probability is kept: the
call's "not sure" gate needs the recogniser's own confidence.
"""
from __future__ import annotations

import threading
import time

import numpy as np

SIZES = {"tiny": (6, 8, 36), "base": (8, 8, 52)}      # decoder layers, heads, key/value width per head
REPO = "UsefulSensors/moonshine"
REVISION = "48b4e427b587bcf67797a5be706d6ddc4a298149"   # the revision fetch-models stores and the line loads (offline)
FILES = ("encoder_model.onnx", "decoder_model_merged.onnx", "tokenizer.json")


class Moonshine:
    def __init__(self, size="base", threads=6):
        self.size = size
        self.layers, self.heads, self.dim = SIZES[size]
        self.threads = threads
        self.enc = self.dec = self.tok = None
        self._lock = threading.Lock()
        self.load_secs = None

    def load(self):
        with self._lock:
            if self.enc is None:
                import onnxruntime as ort
                from huggingface_hub import hf_hub_download
                from tokenizers import Tokenizer
                t0 = time.monotonic()
                sub = f"onnx/merged/{self.size}/float"
                so = ort.SessionOptions()
                so.intra_op_num_threads = self.threads
                get = lambda name: hf_hub_download(REPO, f"{sub}/{name}", revision=REVISION)  # noqa: E731
                self.enc = ort.InferenceSession(get("encoder_model.onnx"), so, providers=["CPUExecutionProvider"])
                self.dec = ort.InferenceSession(get("decoder_model_merged.onnx"), so, providers=["CPUExecutionProvider"])
                self.tok = Tokenizer.from_file(get("tokenizer.json"))
                self.load_secs = time.monotonic() - t0
        return self

    def transcribe(self, x: np.ndarray):
        """float32 mono 16 kHz -> (text, token log-probabilities). Greedy; at most 6.5 tokens per second of audio (the
        model's own guard against running on)."""
        self.load()
        x = np.asarray(x, dtype=np.float32)[None, :]
        max_len = max(4, int(x.shape[-1] / 16000 * 6.5))
        with self._lock:
            hidden = self.enc.run(None, {"input_values": x})[0]
            past = {f"past_key_values.{i}.{a}.{b}": np.zeros((0, self.heads, 1, self.dim), dtype=np.float32)
                    for i in range(self.layers) for a in ("decoder", "encoder") for b in ("key", "value")}
            tokens, logps, ids = [], [], [[1]]
            for i in range(max_len):
                cached = i > 0
                logits, *present = self.dec.run(None, {"input_ids": np.array(ids, dtype=np.int64), "encoder_hidden_states": hidden,
                                                       "use_cache_branch": np.array([cached]), **past})
                row = logits[0, -1].astype(np.float64)
                row -= row.max()
                lp = row - np.log(np.exp(row).sum())
                nxt = int(lp.argmax())
                if nxt == 2:
                    break
                tokens.append(nxt)
                logps.append(float(lp[nxt]))
                ids = [[nxt]]
                for k, v in zip(past.keys(), present):
                    if not cached or "decoder" in k:
                        past[k] = v
        return self.tok.decode(tokens, skip_special_tokens=True).strip(), logps
