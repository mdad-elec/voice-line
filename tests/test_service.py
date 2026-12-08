"""The service files of each system (voice_line/service.py, `voice-line install-service`): every file runs this install's
command on the one configuration file, is valid for its service manager's format, and nothing is started. The Windows task
is checked as XML here only: it has not been registered on real Windows."""
import os
import pathlib
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import service as S  # noqa: E402
from voice_line import system as P  # noqa: E402

CLI, CONF, PATH = "/opt/vl/.venv/bin/voice-line", "/home/someone/.config/voice-line/voice-line.toml", ["/x/bin", "/usr/bin"]


class Each_system(unittest.TestCase):
    def plan(self, platform):
        return S.plan(CONF, cli=CLI, platform=platform, path=PATH)

    def test_systemd_units_as_the_example_with_this_installs_paths(self):
        folder, files, steps = self.plan(P.Linux())
        self.assertEqual(sorted(files), ["voice-line-rtc.service", "voice-line.service"])
        for name, command in (("voice-line.service", "serve"), ("voice-line-rtc.service", "rtc")):
            self.assertRegex(files[name], rf"(?m)^ExecStart={re.escape(CLI)} --config {re.escape(CONF)} {command}$")
            self.assertIn("RestartPreventExitStatus=78", files[name])
            self.assertIn("UMask=0077", files[name])
        self.assertIn("Environment=PATH=/x/bin:/usr/bin", files["voice-line.service"])
        self.assertIn("After=voice-line.service", files["voice-line-rtc.service"])
        self.assertTrue(folder.endswith(".config/systemd/user"))
        self.assertIn("systemctl --user start voice-line voice-line-rtc", steps)

    def test_launchd_agents_are_valid_plists_with_absolute_paths(self):
        folder, files, steps = self.plan(P.MacOS())
        self.assertEqual(sorted(files), ["local.voice-line-rtc.plist", "local.voice-line.plist"])
        for name, command, log in (("local.voice-line.plist", "serve", "line.log"), ("local.voice-line-rtc.plist", "rtc", "rtc.log")):
            d = plistlib.loads(files[name].encode())
            self.assertEqual(d["Label"], name[:-len(".plist")])
            self.assertEqual(d["ProgramArguments"], [CLI, "--config", CONF, command])
            self.assertEqual(d["EnvironmentVariables"]["PATH"], "/x/bin:/usr/bin")
            self.assertEqual((d["Umask"], d["KeepAlive"], d["ProcessType"]), (0o077, {"SuccessfulExit": False}, "Interactive"))
            self.assertTrue(d["StandardOutPath"].endswith("Library/Logs/voice-line/" + log))
            self.assertNotIn("~", d["StandardOutPath"])
        self.assertTrue(folder.endswith(".config/voice-line/launchd"))       # (not LaunchAgents: nothing at login)
        self.assertIn("launchctl bootstrap gui/$(id -u)", steps)

    def test_windows_tasks_are_task_scheduler_xml(self):
        folder, files, steps = self.plan(P.Windows(env={}))
        self.assertEqual(sorted(files), ["voice-line-rtc.xml", "voice-line.xml"])
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        for name, command in (("voice-line.xml", "serve"), ("voice-line-rtc.xml", "rtc")):
            root = ET.fromstring(files[name].split("\n", 1)[1])
            self.assertIsNotNone(root.find("t:Triggers/t:LogonTrigger", ns))
            self.assertEqual(root.find("t:Actions/t:Exec/t:Command", ns).text, "cmd.exe")
            args = root.find("t:Actions/t:Exec/t:Arguments", ns).text
            self.assertIn(f'"{CLI}" --config "{CONF}" {command} >>', args)
            self.assertIn("set PYTHONUTF8=1&&", args)
            self.assertEqual(root.find("t:Settings/t:RestartOnFailure/t:Interval", ns).text, "PT1M")
        self.assertIn('schtasks /Create /TN "voice-line" /XML', steps)

    def test_paths_with_xml_characters_are_escaped(self):
        _, files, _ = S.plan("/a&b/<c>.toml", cli=CLI, platform=P.MacOS(), path=PATH)
        self.assertEqual(plistlib.loads(files["local.voice-line.plist"].encode())["ProgramArguments"][2], "/a&b/<c>.toml")

    def test_an_unknown_system_has_no_service_files(self):
        with self.assertRaisesRegex(RuntimeError, "no service files"):
            S.plan(CONF, cli=CLI, platform=P.Unknown("plan9"), path=PATH)


class The_command(unittest.TestCase):
    def run_cli(self, *args, cwd=None, home=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("VOICE_LINE_")}
        if home is not None:            # (an empty home: no ~/.config/voice-line/voice-line.toml of an installed line)
            env["HOME"] = str(home)
            env["USERPROFILE"] = str(home)
        return subprocess.run([sys.executable, "-m", "voice_line", *args], env={**env, "PYTHONPATH": str(ROOT)},
                              capture_output=True, text=True, timeout=60, cwd=cwd)

    def test_it_writes_this_systems_files_and_starts_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            conf = pathlib.Path(d) / "voice-line.toml"
            conf.write_text("")
            r = self.run_cli("--config", str(conf), "install-service", "--folder", str(pathlib.Path(d) / "out"))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("not started", r.stdout)
            names = sorted(p.name for p in (pathlib.Path(d) / "out").iterdir())
            self.assertEqual(len(names), 2, names)
            text = (pathlib.Path(d) / "out" / names[-1]).read_text(encoding="utf-16" if names[0].endswith(".xml") else "utf-8")
            self.assertIn(str(conf.resolve()), text)

    @unittest.skipIf((ROOT / "voice-line.toml").exists(), "a voice-line.toml at the checkout's root is found by default")
    def test_it_needs_the_configuration_file(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_cli("install-service", "--print", cwd=d, home=d)
        self.assertEqual(r.returncode, 78, r.stderr)
        self.assertIn("--config", r.stderr)

    @unittest.skipUnless(sys.platform == "darwin", "plutil is macOS's")
    def test_launchd_accepts_the_agents(self):
        with tempfile.TemporaryDirectory() as d:
            _, files, _ = S.plan(CONF, cli=CLI, platform=P.MacOS(), path=PATH)
            for name, text in files.items():
                (pathlib.Path(d) / name).write_text(text)
                r = subprocess.run(["plutil", "-lint", str(pathlib.Path(d) / name)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
