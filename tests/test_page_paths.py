"""The call page reaches the line under line.path and is served by the leg under rtc.path: neutral defaults from the
configuration, no path named for one set-up."""
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from voice_line import config  # noqa: E402


class PagePaths(unittest.TestCase):
    def test_the_defaults_are_neutral(self):
        cfg = config.build({}, env={})
        self.assertEqual((cfg.line.path, cfg.rtc.path), ("/voice/", "/rtc/"))

    def test_a_path_is_normalised_and_checked(self):
        self.assertEqual(config.build({"line": {"path": "/a/b"}}, env={}).line.path, "/a/b/")
        for bad in ("voice", "/a b/", "/a?x/"):
            with self.assertRaises(config.ConfigError):
                config.build({"line": {"path": bad}}, env={})

    def test_the_page_gets_the_configured_paths(self):
        from voice_line import server
        cfg = config.build({"line": {"path": "/somewhere/line/"}, "rtc": {"path": "/call/"}}, env={})
        with mock.patch.object(server, "CFG", cfg):
            html = server.page_html()
        self.assertIn("'/somewhere/line/'", html)
        self.assertIn("'/call/'", html)
        self.assertNotIn("__LINE_PATH__", html)
        self.assertNotIn("__RTC_PATH__", html)

    def test_the_page_finds_the_line_from_the_legs_path(self):
        """The page's own path logic, run in Node: opened under rtc.path it reaches the line under line.path."""
        html = (ROOT / "voice_line" / "web" / "page.html").read_text()
        head = html.split("<script>/* line.path", 1)[1].split("</script>", 1)[0]
        code = head.split("*/", 1)[1].replace("__LINE_PATH__", "/some/line/").replace("__RTC_PATH__", "/call/")
        src = ("var base={href:'/'};var document={querySelector:function(){return base}};"
               "var location={pathname:'/call/'};" + code + ";console.log(base.href)")
        try:
            out = subprocess.run(["node", "-e", src], capture_output=True, text=True, timeout=30)
        except FileNotFoundError:
            self.skipTest("node")
        self.assertEqual(out.stdout.strip(), "/some/line/", out.stderr)

    def test_no_set_up_path_is_left_in_the_tree(self):
        hits = []
        for p in (ROOT / "voice_line").rglob("*"):
            if p.is_file() and p.suffix in (".py", ".html", ".js") and ("gdirect" in p.read_text() or "/grtc" in p.read_text()):
                hits.append(str(p.relative_to(ROOT)))
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
