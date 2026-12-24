"""Pairing again from the same computer reaches its earlier jobs. Loopback only."""

import unittest

from test_identity import OTHER, IdentityCase

from runthere import RunthereError


class EarlierJobTests(IdentityCase):
    def run_job(self, worker) -> str:
        (self.project / "make.sh").write_text("echo made > result")
        job = worker.submit(self.project, ["sh", "make.sh"]).job
        self.wait(worker, job["id"])
        return job["id"]

    def ids(self, worker) -> list:
        return [job["id"] for job in worker.jobs()]

    def test_results_output_and_removal_after_pairing_again(self):
        first, old = self.pair()
        job_id = self.run_job(first)
        self.age(old["token_id"], days_ago=1)
        second, _ = self.pair()
        self.assertEqual(self.ids(second), [job_id])
        self.assertEqual(second.job(job_id)["state"], "succeeded")
        second.read_log(job_id, 0, wait=0)
        (self.project / "result").unlink(missing_ok=True)
        self.assertEqual(second.pull(job_id, "result", self.project), ["result"])
        second.remove(job_id)
        self.assertEqual(self.ids(second), [])

    def test_no_other_computer_and_no_token_without_identity(self):
        first, _ = self.pair()
        job_id = self.run_job(first)
        for secret in (OTHER, None):
            stranger, _ = self.pair(secret)
            self.assertEqual(self.ids(stranger), [])
            with self.assertRaisesRegex(RunthereError, "not found"):
                stranger.job(job_id)

    def test_an_older_token_does_not_reach_later_jobs(self):
        first, _ = self.pair()
        second, _ = self.pair()
        job_id = self.run_job(second)
        self.assertEqual(self.ids(first), [])
        with self.assertRaisesRegex(RunthereError, "not found"):
            first.cancel(job_id)

    def test_revoking_takes_the_jobs_out_of_reach(self):
        first, old = self.pair()
        job_id = self.run_job(first)
        second, _ = self.pair()
        self.assertEqual(self.ids(second), [job_id])
        self.server.auth.revoke(old["token_id"])
        self.assertEqual(self.ids(second), [])
        with self.assertRaisesRegex(RunthereError, "not found"):
            second.job(job_id)


if __name__ == "__main__":
    unittest.main()
