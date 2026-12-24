"""What is said about a job that could not start or was lost."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from workercase import WorkerCase

from runthere import workspace
from runthere.jobs import JobManager


class Case(WorkerCase):
    def setUp(self):
        super().setUp()
        self.client = self.worker()

    def script(self, name, data):
        path = self.project / name
        path.write_bytes(data)
        path.chmod(0o755)

    def output(self, job_id) -> str:
        return (self.server.jobs.directory(job_id) / "output.log").read_text()

    def said(self, command, **options) -> str:
        job = self.client.submit(self.project, command, **options).job
        job = self.wait(self.client, job["id"])
        self.assertEqual((job["state"], job["exit_code"]), ("failed", 127))
        return self.output(job["id"])


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class NotStartedTests(Case):
    def test_a_missing_interpreter_is_named(self):
        self.script("tool", b"#!/nonexistent/python3 -u\nprint(1)\n")
        said = self.said(["./tool"])
        self.assertIn("'./tool' is there, but could not start", said)
        self.assertIn("interpreter '/nonexistent/python3', which is not on the worker", said)
        self.assertNotIn("'./tool' was not found", said)

    def test_windows_line_endings_are_mentioned(self):
        self.script("build.sh", b"#!/bin/sh\r\necho hi\r\n")
        said = self.said(["./build.sh"])
        self.assertIn("interpreter '/bin/sh'", said)
        self.assertIn("Windows line ending (CR LF)", said)

    def test_the_same_in_a_workspace(self):
        self.script("tool", b"#!/nonexistent/sh\n")
        self.assertIn("'./tool' is there", self.said(["./tool"], keep_workspace=True))

    def test_a_program_that_is_missing_is_still_not_found(self):
        self.assertIn("'./absent' was not found on the worker", self.said(["./absent"]))


class LostTests(unittest.TestCase):
    def test_a_job_lost_to_a_restart_says_so_in_its_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            ids = {"a" * 12: ("queued", None), "b" * 12: ("running", time.time())}
            for job_id, (state, started) in ids.items():
                folder = root / "server" / "jobs" / job_id
                folder.mkdir(parents=True)
                (folder / "output.log").write_text("")
                (folder / "job.json").write_text(json.dumps({
                    "id": job_id, "token_id": "t", "command": ["true"], "state": state,
                    "created": time.time(), "started": started, "finished": None,
                    "exit_code": None, "timeout": None}))
            jobs = JobManager(root / "server" / "jobs", root / "server" / "cache")
            jobs.shutdown()
            for job_id, ending in (("a" * 12, "it never started"), ("b" * 12, "it had started")):
                self.assertEqual(jobs.jobs[job_id]["state"], "lost")
                self.assertEqual(
                    (jobs.directory(job_id) / "output.log").read_text(),
                    f"runthere: the worker stopped or restarted before this job finished; "
                    f"{ending}\n")


if __name__ == "__main__":
    unittest.main()
