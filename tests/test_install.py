"""install.sh, with a fake `uv` and a PATH that holds nothing else it could reach."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "install.sh"
REPOSITORY = "https://github.com/ApoorvSaxena0109/runthere"


@unittest.skipIf(os.name == "nt", "a POSIX shell script")
class InstallScriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def fake(self, name, body="exit 0"):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_script(self, *args, script=None):
        done = subprocess.run(
            [shutil.which("sh"), str(script or SCRIPT), *args], capture_output=True, text=True,
            timeout=30, env={"PATH": str(self.bin), "HOME": str(self.root / "home")})
        log = self.root / "uv.log"
        return done, log.read_text().splitlines() if log.exists() else []

    def uv(self):
        self.fake("uv", f'echo "$@" >> "{self.root}/uv.log"')

    def test_installs_from_the_repository(self):
        self.uv()
        self.fake("git")
        done, ran = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(ran, [f"tool install git+{REPOSITORY}"])
        self.assertIn("uv tool update-shell", done.stdout)  # runthere is not on this PATH
        self.assertFalse((self.root / "home").exists())

    def test_without_git_and_with_a_spec(self):
        self.uv()
        self.assertEqual(self.run_script()[1],
                         [f"tool install {REPOSITORY}/archive/refs/heads/main.tar.gz"])
        self.assertEqual(self.run_script("runthere==0.1.0")[1][-1], "tool install runthere==0.1.0")

    def test_a_mac_git_without_the_developer_tools_is_not_used(self):
        self.uv()
        self.fake("git")
        self.fake("uname", "echo Darwin")
        self.fake("xcode-select", "exit 2")
        self.assertEqual(self.run_script()[1],
                         [f"tool install {REPOSITORY}/archive/refs/heads/main.tar.gz"])

    def test_without_uv_it_stops_and_fetches_nothing(self):
        for name in ("curl", "wget", "pipx"):
            self.fake(name, f'echo {name} >> "{self.root}/uv.log"')
        done, ran = self.run_script()
        self.assertEqual((done.returncode, ran), (1, []))
        self.assertIn("uv is needed", done.stderr)

    def test_the_pipx_way_it_gives_without_uv_needs_no_git(self):
        stderr = self.run_script()[0].stderr
        self.assertIn("pipx install runthere\n", stderr)
        self.assertNotIn("git+", stderr)

    def test_an_option_is_not_a_thing_to_install(self):
        self.uv()
        done, ran = self.run_script("--index-url=http://example.invalid")
        self.assertEqual((done.returncode, ran), (1, []))

    def test_half_of_the_script_installs_nothing(self):
        self.uv()
        text = SCRIPT.read_text()
        half = self.root / "half.sh"
        half.write_text(text[:text.rindex('main "$@"')])
        self.assertEqual(self.run_script(script=half)[1], [])


if __name__ == "__main__":
    unittest.main()
