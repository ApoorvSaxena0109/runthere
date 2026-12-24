"""A worker may lose power. What its records say is there has to be on the disk."""

import json
import os
import threading
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import download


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


class NeverStartedTests(WorkerCase):
    server_options = {"slots": 0}  # the job stays queued

    def test_no_job_that_never_started_offers_files(self):
        (self.project / "data.txt").write_text("good\n")
        worker = self.worker()
        job_id = worker.submit(self.project, ["true"]).job["id"]
        jobs = self.server.jobs
        for state in ("lost", "cancelled"):  # cancelled while the upload was being flushed
            jobs._update(jobs.jobs[job_id], state=state, started=None, finished=time.time())
            (self.work(job_id) / "data.txt").write_text("")  # as a power cut can leave it
            report = download.download(worker, job_id, self.project, paths=["data.txt"])
            self.assertEqual((report.written, report.unmatched), ([], ["data.txt"]))
            self.assertEqual((self.project / "data.txt").read_text(), "good\n")
            self.assertEqual(download.changes(worker, job_id), ([], [], []))


class StopTests(WorkerCase):
    def test_stopping_the_worker_does_not_wait_for_a_disk_that_is_slow(self):
        real, held, release = os.fsync, threading.Event(), threading.Event()
        self.addCleanup(release.set)
        jobs = self.server.jobs

        def fsync(opened):
            for path in jobs.root.glob("*/output.log"):  # the disk hangs on the results
                if os.fstat(opened).st_ino == path.stat().st_ino:
                    held.set()
                    release.wait(30)
            real(opened)

        with mock.patch("os.fsync", fsync):
            worker = self.worker()
            job_id = worker.submit(self.project, ["true"]).job["id"]
            self.assertTrue(held.wait(20))
            began = time.monotonic()
            jobs.shutdown()
            self.assertLess(time.monotonic() - began, 10)
        record = json.loads((jobs.root / job_id / "job.json").read_text())
        self.assertEqual(record["state"], "succeeded")


if __name__ == "__main__":
    unittest.main()
