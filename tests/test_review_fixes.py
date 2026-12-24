"""One test for each problem a code review found. Loopback only."""

import argparse
import contextlib
import io
import os
import shlex
import sys
import time
import unittest
from unittest import mock

import test_windows as windows
from test_next import JsonCase
from test_results_cli import ResultCommandCase
from workercase import WorkerCase

from runthere import RunthereError, download, portable, remote, report, system, workspace
from runthere.jobs import FINISHED


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class QueueTests(WorkerCase):
    def settle(self, job_id: str, states=FINISHED) -> dict:
        """The worker's own record, which a revoked token can no longer ask for."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.server.jobs.jobs[job_id]
            if job["state"] in states:
                return job
            time.sleep(0.05)
        self.fail(f"job stayed {job['state']}")

    def test_a_program_name_that_is_not_utf8_fails_and_the_queue_goes_on(self):
        worker = self.worker()
        bad = worker.submit(self.project, ["\udcff"]).job
        job = self.settle(bad["id"])
        self.assertEqual((job["state"], job["exit_code"]), ("failed", 127))
        fine = worker.submit(self.project, ["true"]).job
        self.assertEqual(self.settle(fine["id"])["state"], "succeeded")

    def test_a_queued_job_of_a_revoked_token_is_cancelled_at_once(self):
        first, second = self.worker(), self.worker()
        running = first.submit(self.project, ["sleep", "30"]).job
        self.settle(running["id"], {"running"})
        queued = second.submit(self.project, ["true"]).job
        self.server.auth.revoke(self.server.jobs.jobs[queued["id"]]["token_id"])
        self.assertEqual(self.settle(queued["id"])["state"], "cancelled")
        self.assertEqual(self.server.jobs.jobs[running["id"]]["state"], "running")
        first.cancel(running["id"])
        self.settle(running["id"])

    @unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
    def test_a_failed_preparation_gives_the_earlier_job_its_folder_back(self):
        worker = self.worker()
        first = worker.submit(self.project, ["sh", "-c", "echo 1 > built"],
                              keep_workspace=True).job
        self.settle(first["id"])
        with mock.patch.object(workspace, "_merge", side_effect=OSError("disk full")):
            second = worker.submit(self.project, ["true"], keep_workspace=True).job
            self.assertEqual(self.settle(second["id"])["state"], "failed")
        self.assertTrue((self.work(first["id"]) / "built").is_file())
        third = worker.submit(self.project, ["cat", "built"], keep_workspace=True).job
        self.assertEqual(self.settle(third["id"])["state"], "succeeded")


class ProgramTests(unittest.TestCase):
    """On Windows `shutil.which` looks in the current folder first."""

    def test_ssh_and_tailscale_are_looked_for_by_the_careful_finder(self):
        with mock.patch.object(portable, "find_program", return_value=None), \
                mock.patch("shutil.which", return_value="./planted"), \
                mock.patch("subprocess.run") as ran:
            with self.assertRaisesRegex(RunthereError, "no `ssh`"):
                remote.Ssh("me@box")
            system.local_addresses()
        ran.assert_not_called()

    def test_the_serve_to_start_by_hand_keeps_docker(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            remote._later(argparse.Namespace(target="me@box", docker="python:3"))
        self.assertIn("runthere serve --docker python:3", said.getvalue())


class MacNameTests(unittest.TestCase):
    def test_a_name_in_other_capitals_or_accent_form_was_uploaded(self):
        for sent, named in (("Data.txt", "data.txt"), ("caf\u00e9", "cafe\u0301")):
            with self.subTest(named=named), mock.patch.object(sys, "platform", "darwin"):
                case = windows.DownloadTests("fetch")
                case.setUp()
                try:
                    (case.out / named).write_bytes(b"mine")
                    time.sleep(0.2)
                    found = download.download(
                        windows.FakeWorker({named: b"new"}), "0" * 12, case.out, paths=[named],
                        submitted=time.time(), uploaded={sent: windows.digest_of(b"mine")})
                    self.assertEqual(found.conflicts, [(named, "changed here too")])
                finally:
                    case.doCleanups()


class SuggestionTests(unittest.TestCase):
    def test_the_same_run_again_keeps_workspace_and_tail(self):
        args = argparse.Namespace(json=True, max_wait=5, dir=".", env=[], timeout=None,
                                  no_queue=False, detach=False, workspace=True, tail=7,
                                  output=[], changed=False, command=["--", "true"])
        words = shlex.split(report._run_command(args, None))
        self.assertIn("--workspace", words)
        self.assertEqual(words[words.index("--tail") + 1], "7")


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class ExitSeventyFiveTests(JsonCase):
    def test_a_job_that_exits_75_is_not_waited_for_again(self):
        reply = self.json("run", "--json", "--", "sh", "-c", "exit 75")
        self.assertEqual((reply["exit_code"], reply["state"]), (75, "failed"))
        self.assertIsNone(reply["next"])


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class CommandTests(ResultCommandCase):
    def test_after_a_failed_job_the_download_suggested_names_files(self):
        result, job = self.run_job("echo 1 > made; exit 3")
        self.assertIn(f"runthere pull {job} PATH", result.stderr)
        self.assertNotIn("--changed", result.stderr)

    def test_following_logs_starts_at_the_tail_asked_for(self):
        _, job = self.run_job("echo one; echo two; echo three")
        self.assertEqual(self.ok("logs", job, "-f", "--tail", "2"), "two\nthree\n")


if __name__ == "__main__":
    unittest.main()
