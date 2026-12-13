"""Fetch and load agree on the Moonshine model, and a model that cannot load stops the line with one message naming it
(not a line that never gets ready and says nothing). No model is loaded: the loaders are stand-ins."""
import asyncio
import pathlib
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from voice_line import fetch_models, moonshine  # noqa: E402


class FetchAndLoadAgree(unittest.TestCase):
    def test_the_line_asks_for_the_revision_fetch_models_stores(self):
        asked = []

        def download(repo, name, revision=None, **kw):
            asked.append((repo, name, revision))
            return f"/models/{name}"
        hub = types.SimpleNamespace(hf_hub_download=download)
        ort = types.SimpleNamespace(SessionOptions=lambda: types.SimpleNamespace(), InferenceSession=lambda *a, **k: object())
        tok = types.SimpleNamespace(Tokenizer=types.SimpleNamespace(from_file=lambda p: object()))
        with mock.patch.dict(sys.modules, {"huggingface_hub": hub, "onnxruntime": ort, "tokenizers": tok}):
            moonshine.Moonshine("base", threads=1).load()
        repo, revision, files = fetch_models.MOONSHINE
        self.assertEqual(sorted((r, n) for r, n, _ in asked), sorted((repo, f) for f in files))
        self.assertEqual({rev for _, _, rev in asked}, {revision})
        self.assertTrue(revision)


class ALoudStart(unittest.IsolatedAsyncioTestCase):
    async def test_a_model_that_does_not_load_stops_the_line_naming_it(self):
        from voice_line import audio, server
        stopped, logged = [], []

        def boom():
            raise FileNotFoundError("not in the cache")
        with mock.patch.object(audio.E, "ENGINE", "moonshine"), \
                mock.patch.object(audio.EARS, "load", boom), \
                mock.patch.object(server, "log", lambda *a: logged.append(" ".join(a))):
            ok = await server.warm_or_stop(audio.warm, stop=stopped.append)
        self.assertFalse(ok)
        self.assertEqual(stopped, [server.EX_CONFIG])
        self.assertEqual(len(logged), 1)
        self.assertIn("Moonshine base", logged[0])
        self.assertIn(moonshine.REPO, logged[0])
        self.assertIn("not in the cache", logged[0])

    async def test_missing_parakeet_stops_solo_parakeet_line_naming_it(self):
        from voice_line import audio, server
        stopped, logged = [], []

        def boom(_pcm):
            raise FileNotFoundError("not in the cache")
        with mock.patch.object(audio.E, "ENGINE", "parakeet"), \
                mock.patch.object(audio.SMART, "load", lambda: None), \
                mock.patch.object(audio.B.MOUTH, "load", lambda v: None), \
                mock.patch.object(audio.B.MOUTH, "generate", lambda t, v: []), \
                mock.patch.object(audio.B, "Echo", lambda: None), \
                mock.patch.object(audio.B, "SECOND_MODEL_DIR", pathlib.Path("/nonexistent/parakeet")), \
                mock.patch.object(audio, "second_reading", boom), \
                mock.patch.object(server, "log", lambda *a: logged.append(" ".join(a))):
            ok = await server.warm_or_stop(audio.warm, stop=stopped.append)
        self.assertFalse(ok)
        self.assertEqual(stopped, [server.EX_CONFIG])
        self.assertEqual(len(logged), 1)
        self.assertIn("Parakeet TDT 0.6B v2", logged[0])
        self.assertIn("models.parakeet_dir", logged[0])

    async def test_models_that_load_make_the_line_ready(self):
        from voice_line import server
        stopped = []
        self.assertTrue(await server.warm_or_stop(lambda log: None, stop=stopped.append))
        self.assertEqual(stopped, [])


if __name__ == "__main__":
    unittest.main()
