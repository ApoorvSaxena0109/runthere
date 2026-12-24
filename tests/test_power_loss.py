"""A worker may lose power. What its records say is there has to be on the disk."""

import json
import time
import unittest
from unittest import mock

from workercase import WorkerCase


class FlushTests(WorkerCase):
    """The job record is flushed by itself; the job's files need a flush of the disk."""

    def test_the_upload_and_the_results_are_flushed(self):
        (self.project / "data.txt").write_text("kept\n")
        seen = []  # at each flush: the job's state on disk, its upload and its result

        def flush():
            for record in (self.root / "server" / "jobs").glob("*/job.json"):
                work = record.parent / "work"
                seen.append((json.loads(record.read_text())["state"],
                             (work / "data.txt").is_file(), (work / "out.txt").is_file()))

        with mock.patch("runthere.store.os.sync", flush, create=True):
            worker = self.worker()
            sent = worker.submit(self.project, ["sh", "-c", "echo made > out.txt"])
            self.assertEqual(self.wait(worker, sent.job["id"])["state"], "succeeded")
            # The record of that is flushed too: `wait` can only just have seen it.
            deadline = time.monotonic() + 5
            while seen[-1][0] != "succeeded" and time.monotonic() < deadline:
                time.sleep(0.02)
        # The upload, before the job could be run or lost.
        self.assertEqual(seen[0], ("uploading", True, False))
        # The result, before the job was recorded as finished.
        self.assertIn(("running", True, True), seen)
        self.assertEqual(seen[-1], ("succeeded", True, True))


if __name__ == "__main__":
    unittest.main()
