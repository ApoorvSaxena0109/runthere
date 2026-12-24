"""Saying that a job waits, that a link is slow and that a file cannot be read."""

import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest import mock

from workercase import WorkerCase

from runthere import Unreachable, check, cli, download


class QueuedTests(WorkerCase):
    def queued(self) -> tuple:
        worker = self.worker()
        worker.submit(self.project, ["sleep", "3"])
        return worker, worker.submit(self.project, ["true"], new=True).job["id"]

    def test_following_a_queued_job_says_that_it_waits(self):
        for watch in (lambda worker, job: cli.follow(worker, job, "again"), cli.await_job):
            worker, job_id = self.queued()
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                watch(worker, job_id)
            self.assertEqual(errors.getvalue().count(f"job {job_id} is queued"), 1)
            self.wait(worker, job_id)


class SlowLinkTests(unittest.TestCase):
    def test_a_slow_link_is_measured_with_the_small_probe_only(self):
        worker = mock.Mock()
        worker.echo.side_effect = [0.3, 4.0]
        link = check._link(worker)
        self.assertEqual([len(call.args[0]) for call in worker.echo.call_args_list],
                         [0, check.PROBE_BYTES])
        self.assertEqual(link["mb_per_s"], 0.06)

    def test_a_probe_that_gets_nowhere_does_not_call_the_worker_unreachable(self):
        worker = mock.Mock()
        with mock.patch.object(check, "_there", return_value={"max_upload_bytes": 1}), \
                mock.patch.object(check, "_link", side_effect=Unreachable("cannot reach x")), \
                mock.patch.object(check, "_project", return_value=None):
            data = check.detail(worker, "box", Path.cwd())
        self.assertIsNone(data["link"])
        self.assertIn("slow or unsteady", data["link_note"])
        self.assertNotIn("cannot reach", data["link_note"])


@unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs permissions that bind")
class UnreadableTests(WorkerCase):
    def test_a_file_the_worker_may_not_read_is_named_as_such(self):
        worker = self.worker()
        (self.project / "make.sh").write_text(
            "mkdir d; echo y > d/in; echo z > locked; chmod 000 locked d")
        job_id = worker.submit(self.project, ["sh", "make.sh"]).job["id"]
        self.wait(worker, job_id)
        changed = download.download(worker, job_id, self.project, changed=True)
        self.assertEqual((changed.unreadable, changed.unmatched), (["locked"], []))
        self.assertFalse(changed.complete)
        named = download.download(worker, job_id, self.project,
                                  paths=["locked", "d", "d/in", "absent"])
        self.assertEqual(named.unreadable, ["d", "d/in", "locked"])
        self.assertEqual(named.unmatched, ["absent"])
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            cli.tell(named, job_id, None, [], False, {})
        self.assertIn("the worker cannot read these (permissions)", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
