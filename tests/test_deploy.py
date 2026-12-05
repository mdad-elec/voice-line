"""The install scripts and the macOS notes (the service files themselves: tests/test_service.py)."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class Install_scripts(unittest.TestCase):
    """deploy/linux/install.sh and deploy/macos/install.sh write the one configuration file (init-config), the key and this
    system's service files (install-service), and start or load nothing (every systemctl start / launchctl line is
    advice they print)."""

    def test_each_uses_the_one_configuration_and_the_service_command(self):
        for system in ("linux", "macos"):
            path = ROOT / "deploy" / system / "install.sh"
            text = path.read_text()
            for command in ("init-config", "make-key", "install-service"):
                self.assertIn(command, text, system)
            for line in text.splitlines():
                if not line.lstrip().startswith(("#", "echo")):
                    self.assertNotRegex(line.split("#")[0], r"\b(launchctl|systemctl --user (start|enable))\b", system)
            self.assertNotRegex(text, r"\b(L|LAB|J)_[A-Z_]+=", system)
            self.assertNotRegex(text, r"/(home|Users)/[a-z]", system)
            self.assertTrue(path.stat().st_mode & 0o100, system)


class MacOS_readme(unittest.TestCase):
    def test_the_readme_names_no_personal_place(self):
        text = (ROOT / "deploy" / "macos" / "README.md").read_text()
        self.assertNotRegex(text, r"/Users/[a-z]")
        self.assertNotRegex(text, r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b(?<!127\.0\.0\.1)")


if __name__ == "__main__":
    unittest.main()
