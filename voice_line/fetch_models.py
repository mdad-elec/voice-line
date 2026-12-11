"""Fetch the speech models the line loads, and print the licence of each. Nothing else is downloaded.

    voice-line fetch-models [--yes]

The models go where the configuration says the line loads them from:
    models.hf_home/hub/     the Hugging Face cache the line reads (Moonshine base, Pocket TTS weights and the alba voice)
    models.parakeet_dir/    the Parakeet TDT 0.6B v2 int8 ONNX model

Each model is fetched at the revision the line was measured with. The licences are shown first; without --yes the script
asks before it downloads. It needs `huggingface_hub` (installed with the line's dependencies) and network access.

What the line loads, and from where:
    Moonshine base (ONNX)     UsefulSensors/moonshine, onnx/merged/base/float/      moonshine.py   the first ear
    Parakeet TDT 0.6B v2 int8 istupakov/parakeet-tdt-0.6b-v2-onnx (NVIDIA's model)   audio.py           the second ear
    Pocket TTS weights        kyutai/pocket-tts-without-voice-cloning, english      voice.py        the voice
    the alba voice            the same repository, english/embeddings/alba          (a precomputed state of the alba voice)
Silero VAD and Smart Turn v3.2 ship inside the pipecat-ai wheel and need no download."""
from __future__ import annotations

import pathlib
import sys

from . import moonshine

# (repo, revision, files, what, licence text)
MOONSHINE = (moonshine.REPO, moonshine.REVISION, [f"onnx/merged/base/float/{n}" for n in moonshine.FILES])   # (the loader's own pin)
PARAKEET = ("istupakov/parakeet-tdt-0.6b-v2-onnx", "0bbb45a3365852604aef28b538a8f066f4ccaa85",
            ["config.json", "vocab.txt", "nemo128.onnx", "encoder-model.int8.onnx", "decoder_joint-model.int8.onnx"])
POCKET = ("kyutai/pocket-tts-without-voice-cloning", "a7056f505a4a8ca72d8b5fb1440071d6f1a35739",
          ["languages/english/model.safetensors", "languages/english/embeddings/alba.safetensors"])
POCKET_TOKENIZER = ("kyutai/pocket-tts-without-voice-cloning", "00eac05ed3d16bdc3f6b5d598874019c34a89214",
                    ["languages/english/tokenizer.json"])      # (the revision the english config names for the tokenizer)

LICENCES = """Licences of what will be downloaded:
  Moonshine base (UsefulSensors/moonshine)   MIT. Keep the licence notice.
  Parakeet TDT 0.6B v2 (NVIDIA), ONNX export by istupakov
                                             CC-BY-4.0. Credit NVIDIA as the model's author and istupakov as the exporter.
  Pocket TTS weights (Kyutai)                CC-BY-4.0, with Kyutai's prohibited-use statement (read the model card:
                                             https://huggingface.co/kyutai/pocket-tts-without-voice-cloning). Credit Kyutai.
  The alba voice (Alba MacKenna, via Kyutai) CC-BY-4.0. Credit Alba MacKenna and Kyutai. Some other Kyutai voices are
                                             NON-COMMERCIAL (the expresso and ears sets: the voices named cosette and jean);
                                             do not set speech.voice to those in a commercial use. See THIRD_PARTY.md.
"""


SPEAKER = ("Wespeaker/wespeaker-voxceleb-resnet34-LM", "f0c48c298fd835726c27956a5d617bad7115627e", "voxceleb_resnet34_LM.onnx")
SPEAKER_LICENCE = "CC-BY-4.0: WeSpeaker ResNet34-LM trained on VoxCeleb. Credit WeSpeaker (wenet-e2e) and the VoxCeleb authors."


def main(cfg, yes=False):
    hub = pathlib.Path(cfg.models.hf_home) / "hub"
    parakeet = pathlib.Path(cfg.models.parakeet_dir)
    print(LICENCES)
    if not yes and input(f"Download into {hub} and {parakeet}? [y/N] ").strip().lower() not in ("y", "yes"):
        print("nothing downloaded")
        return 1
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        sys.exit("huggingface_hub is not installed (pip install '.' in this checkout installs it)")
    hub.mkdir(parents=True, exist_ok=True)
    parakeet.mkdir(parents=True, exist_ok=True)
    for repo, rev, files in (MOONSHINE, POCKET, POCKET_TOKENIZER):
        for name in files:
            print(f"fetching {repo}@{rev[:8]}  {name}", flush=True)
            hf_hub_download(repo, name, revision=rev, cache_dir=str(hub))
    repo, rev, files = PARAKEET
    for name in files:
        print(f"fetching {repo}@{rev[:8]}  {name}", flush=True)
        hf_hub_download(repo, name, revision=rev, local_dir=str(parakeet))
    if cfg.speaker.on:                      # (speaker verification: the voice-print model, only when it is on)
        target = pathlib.Path(cfg.speaker.model).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        repo, rev, name = SPEAKER
        print(f"fetching {repo}@{rev[:8]}  {name}  ({SPEAKER_LICENCE})", flush=True)
        got = pathlib.Path(hf_hub_download(repo, name, revision=rev, local_dir=str(target.parent)))
        if got != target:
            got.replace(target)
    print(f"""
Done. The line loads these from models.hf_home ({cfg.models.hf_home}) and models.parakeet_dir ({parakeet}),
with models.offline = true. Credits to keep with any copy you distribute are in THIRD_PARTY.md.""")
    return 0
