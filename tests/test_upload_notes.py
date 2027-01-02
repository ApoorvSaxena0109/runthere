"""What `run` says about the files it sends: names that look like secrets before they
leave, and what makes a large project large."""

import contextlib
import io
import os
from unittest import mock

from commandcase import JsonCase, ResultCommandCase

from runthere import cli, upload


class SecretWarning(ResultCommandCase):
    def test_it_comes_before_the_files_are_sent(self):
        (self.project / "api_key.txt").write_text("k")
        result = self.cli("run", "--", "true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("looks like a secret"), 1, result.stderr)
        self.assertIn("api_key.txt", result.stderr)
        self.assertLess(result.stderr.index("looks like a secret"),
                        result.stderr.index("runthere: uploaded"))

    def test_a_dry_run_warns_too(self):
        (self.project / "prod.env").write_text("A=1")
        result = self.cli("run", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("the name looks like a secret: prod.env", result.stderr)


class LargeProject(ResultCommandCase):
    max_upload_mb = 1

    def setUp(self):
        super().setUp()
        for name, size in (("target/debug/app", 900_000), ("target/b", 300_000),
                           ("video.mp4", 200_000), ("src/main.rs", 10)):
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * size)

    def test_the_refusal_names_what_takes_the_room(self):
        result = self.cli("run", "--", "true")
        self.assertEqual(result.returncode, 125)
        self.assertIn("over the worker's 1 MB limit", result.stderr)
        self.assertIn("The largest: target/ (1.1 MB), video.mp4 (196 KB), src/ (1 KB).",
                      result.stderr)
        self.assertIn(".runthereignore", result.stderr)

    def test_only_the_largest_few_are_named(self):
        for number in range(6):
            (self.project / f"small{number}").write_bytes(b"y")
        found = upload.Project(self.project).largest()
        self.assertEqual([name for name, _ in found], ["target/", "video.mp4", "src/"])


class LargeUpload(ResultCommandCase):
    def test_a_large_upload_says_what_was_large(self):
        (self.project / "data").mkdir()
        (self.project / "data" / "set.bin").write_bytes(b"x" * 100_000)
        with mock.patch.object(cli, "LARGE_UPLOAD", 50_000):
            self.assertIn("data/ (98 KB)", self.sent_notes())
        (self.project / "data" / "set.bin").write_bytes(b"y" * 100_000)
        self.assertNotIn("data/", self.sent_notes())

    def sent_notes(self) -> str:
        """What `run` says, in this process, so that the limit can be lowered."""
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home"),
                                          "HOME": str(self.user_home)}), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["run", "--dir", str(self.project), "--", "true"])
        self.assertEqual(code, 0, err.getvalue())
        return err.getvalue()


class ReplacedFile(JsonCase):
    def test_it_is_named(self):
        (self.project / ".runthereignore").write_text("dist/\n")
        (self.project / "dist").mkdir()
        self.old("dist/app", "built here")
        result = self.cli("run", "-o", "dist/app", "--", "sh", "-c", "mkdir -p dist; echo new > dist/app")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("replaced files that were here and not uploaded:", result.stderr)
        self.assertIn("dist/app", result.stderr.split("replaced files")[1])
