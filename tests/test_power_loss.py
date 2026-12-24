"""A worker may lose power. What its records say is there has to be on the disk."""

import json
import os
import time
import unittest
from unittest import mock

from workercase import WorkerCase


class FlushTests(WorkerCase):
    """The job record is flushed by itself; the job's files need a flush too."""

    def test_the_upload_and_the_results_are_flushed(self):
        (self.project / "data.txt").write_text("kept\n")
        real, seen = os.fsync, []  # the file, and the job's state on disk at that moment
        jobs = self.root / "server" / "jobs"

        def fsync(opened):
            states = [json.loads(path.read_text())["state"] for path in jobs.glob("*/job.json")]
            seen.append((os.fstat(opened).st_ino, states[0] if states else None))
            real(opened)

        with mock.patch("os.fsync", fsync), \
                mock.patch("os.sync", side_effect=AssertionError("the whole machine"), create=True):
            worker = self.worker()
            sent = worker.submit(
                self.project, ["sh", "-c", "echo made > out.txt; mkdir node_modules; "
                               "echo left out of the list > node_modules/x"])
            job_id = sent.job["id"]
            self.assertEqual(self.wait(worker, job_id)["state"], "succeeded")

            def flushed(path, state) -> bool:
                return (os.stat(path).st_ino, state) in seen

            # The record of that is flushed too: `wait` can only just have seen it.
            directory, work = jobs / job_id, self.work(job_id)
            deadline = time.monotonic() + 5
            while not flushed(directory, "succeeded") and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertTrue(flushed(directory, "succeeded"))
        # The upload, before the job could be run or lost.
        for path in (work / "data.txt", work, directory / "files.json", directory, jobs):
            self.assertTrue(flushed(path, "uploading"), path)
        # The results, before the job was recorded as finished, also those in no list.
        for path in (work / "out.txt", work / "node_modules" / "x", work / "node_modules",
                     directory / "output.log", directory / "changes.json"):
            self.assertTrue(flushed(path, "running"), path)


if __name__ == "__main__":
    unittest.main()
