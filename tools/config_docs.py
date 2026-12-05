"""Write voice-line.example.toml from the settings declared in voice_line/config.py.
Run after changing a setting: python tools/config_docs.py   (tests/test_config.py fails while the file is stale)."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import config  # noqa: E402

(ROOT / "voice-line.example.toml").write_text(config.example())
print("wrote voice-line.example.toml")
