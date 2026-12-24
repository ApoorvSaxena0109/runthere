"""The install commands in the notes that release.yml writes, run with a fake `gh`."""

import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml"
REPOSITORY = "https://github.com/ApoorvSaxena0109/runthere"


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "needs a POSIX shell")
@unittest.skipUnless(WORKFLOW.is_file(), "the workflows are not part of the source archive")
class ReleaseNotesTests(unittest.TestCase):
    def release(self, version):
        """Run the step that creates the release. Returns the install commands and gh's words."""
        text = WORKFLOW.read_text(encoding="utf-8")
        step = text[text.index("- name: Create the release"):text.index("\n  pypi:\n")]
        script = textwrap.dedent(step.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            gh = root / "gh"
            gh.write_text('#!/bin/sh\ncase $1 in\n  api) echo "$BUILT" ;;\n'
                          '  *) printf \'%s\\n\' "$@" > args ;;\nesac\n')
            gh.chmod(0o755)
            done = subprocess.run(
                [shutil.which("bash"), "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                cwd=root, capture_output=True, text=True, timeout=30,
                env={"PATH": f"{root}{os.pathsep}{os.defpath}", "BUILT": "abc",
                     "CHANGES": "- Fixed.", "GH_REPO": "ApoorvSaxena0109/runthere",
                     "GITHUB_SERVER_URL": "https://github.com",
                     "GITHUB_REPOSITORY": "ApoorvSaxena0109/runthere",
                     "GITHUB_REF_NAME": f"v{version}"})
            self.assertEqual(done.returncode, 0, done.stderr)
            notes = (root / "notes.md").read_text(encoding="utf-8")
            args = (root / "args").read_text(encoding="utf-8").splitlines()
        return [line.strip() for line in notes.splitlines() if line.startswith("    ")], args

    def test_a_release_is_installed_by_name_so_that_it_can_be_upgraded(self):
        for version in ("0.2.0", "0.2.0.post1"):
            commands, args = self.release(version)
            self.assertEqual(commands, ["pipx install runthere", "uv tool install runthere",
                                        "brew install ApoorvSaxena0109/tap/runthere"])
            self.assertNotIn("--prerelease", args)

    def test_a_prerelease_is_installed_from_its_wheel(self):
        wheel = f"{REPOSITORY}/releases/download/v0.2.0rc1/runthere-0.2.0rc1-py3-none-any.whl"
        commands, args = self.release("0.2.0rc1")
        self.assertEqual(commands, [f"pipx install {wheel}", f"uv tool install {wheel}"])
        self.assertIn("--prerelease", args)


if __name__ == "__main__":
    unittest.main()
