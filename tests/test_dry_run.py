"""`run --dry-run`: what would be uploaded, without a worker."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runthere import cli
from runthere.client import Worker


class DryRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        (self.project / "node_modules").mkdir(parents=True)
        (self.project / "node_modules" / "x.js").write_text("x")
        (self.project / "small.txt").write_text("a")
        (self.project / "big.bin").write_bytes(b"b" * 5000)
        (self.project / ".env").write_text("secret")
        self.home = {"RUNTHERE_HOME": str(self.root / "home")}
        for patch in (mock.patch.dict(os.environ, self.home),
                      # Nothing may reach a worker, so nothing can make a job.
                      mock.patch.object(Worker, "_connect", side_effect=AssertionError("sent"))):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("RUNTHERE_TOKEN", None)

    def run_cli(self, *args) -> tuple:
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = cli.main(["run", "--dry-run", *args])
        return code, out.getvalue(), err.getvalue()

    def test_it_lists_the_largest_first_and_what_is_left_out(self):
        code, out, err = self.run_cli("--dir", str(self.project))
        self.assertEqual(code, 0, err)
        self.assertLess(out.index("big.bin"), out.index("small.txt"))
        self.assertIn("2 file(s), 5 KB in total", out)
        ignored = out.split("not uploaded (ignore rules):")[1]
        self.assertIn(".env", ignored)
        self.assertIn("node_modules/", ignored)
        self.assertNotIn("x.js", out)
        self.assertIn("nothing was sent", err)

    @unittest.skipIf(os.name == "nt", "links need rights on Windows")
    def test_links_are_named(self):
        (self.project / "link").symlink_to("small.txt")
        out = self.run_cli("--dir", str(self.project), "--", "true")[1]
        self.assertIn("link", out.split("not uploaded (links or special files):")[1])

    def test_json_is_one_object_with_no_job(self):
        for extra in (["--max-wait", "90", "--", "true"], []):
            code, out, err = self.run_cli("--json", "--dir", str(self.project), *extra)
            reply = json.loads(out)
            self.assertEqual((code, reply["ok"], reply["state"], reply["job"], reply["next"]),
                             (0, True, "not_submitted", None, None), err)
            self.assertEqual(reply["data"]["files"], [{"path": "big.bin", "bytes": 5000},
                                                      {"path": "small.txt", "bytes": 1}])
            self.assertEqual((reply["data"]["bytes"], reply["data"]["files_total"]), (5001, 2))
            self.assertEqual(reply["data"]["project"]["left_out_total"], 2)

    def test_it_refuses_the_folders_run_refuses(self):
        for folder in (Path.home(), Path(self.project.anchor), self.project / "small.txt"):
            code, out, err = self.run_cli("--dir", str(folder))
            self.assertEqual((code, out), (125, ""), err)


if __name__ == "__main__":
    unittest.main()
