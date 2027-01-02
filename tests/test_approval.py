"""`serve --approve`: a job runs only after the worker's owner agreed to it."""

import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock

from commandcase import JsonCase
from workercase import WorkerCase

from runthere import cli, limits, mcp
from runthere.limits import Limits

ASKS = {"limits": Limits(approve=True)}


def owner(*argv, answers=()):
    """`runthere worker ...` as its owner types it: (code, what it said)."""
    said = io.StringIO()
    with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said), \
            mock.patch("runthere.owner._ask", side_effect=list(answers)):
        code = cli.main(["worker", *argv])
    return code, said.getvalue()


class ApprovalTests(WorkerCase):
    server_options = ASKS

    def setUp(self):
        super().setUp()
        # The owner's commands look in RUNTHERE_HOME/server.
        (self.root / "home").mkdir()
        (self.root / "home" / "server").symlink_to(self.root / "server")
        serving = mock.patch("runthere.owner.Control.is_serving", return_value=True)
        serving.start()
        self.addCleanup(serving.stop)
        self.client = self.worker()
        self.trace = self.root / "ran"

    def send(self, client=None) -> str:
        return (client or self.client).submit(
            self.project, ["sh", "-c", f"echo ran >> {self.trace}"], new=True).job["id"]

    def state(self, job_id: str) -> str:
        return self.client.job(job_id)["state"]

    def test_nothing_runs_before_the_yes(self):
        job_id = self.send()
        time.sleep(0.6)
        self.assertEqual(self.state(job_id), "queued")
        self.assertFalse(self.trace.exists())
        code, said = owner("approve", job_id)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.wait(self.client, job_id)["state"], "succeeded")
        self.assertEqual(self.trace.read_text(), "ran\n")
        events = [entry["event"] for entry in self.server.control.read_log(50)[0]]
        self.assertLess(events.index("approve"), events.index("started"))

    def test_the_yes_is_for_one_job(self):
        first, second = self.send(), self.send()
        owner("approve", first)
        self.wait(self.client, first)
        time.sleep(0.4)
        self.assertEqual(self.state(second), "queued")

    def test_all_of_them(self):
        ids = [self.send(), self.send(self.worker())]
        code, said = owner("approve", "--all")
        self.assertEqual(code, 0, said)
        for job_id in ids:
            self.assertIn(job_id, said)
            deadline = time.monotonic() + 20
            while self.server.jobs.jobs[job_id]["state"] != "succeeded":
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)

    def test_asked_one_by_one(self):
        run, refuse, later = self.send(), self.send(), self.send()
        code, said = owner("approve", answers=["y", "n", ""])
        self.assertEqual(code, 0, said)
        self.assertIn("sh -c", said)  # what is asked about
        self.assertEqual(self.wait(self.client, run)["state"], "succeeded")
        self.assertEqual(self.wait(self.client, refuse)["state"], "cancelled")
        self.assertEqual(self.state(later), "queued")
        self.assertIn("cancelled by the worker's owner", self.output(refuse))

    def output(self, job_id: str) -> str:
        return self.client.read_log(job_id, 0, 0)[0].decode()

    def test_what_is_not_a_waiting_job_is_named(self):
        done = self.send()
        owner("approve", done)
        self.wait(self.client, done)
        for job_id, why in ((done, "already"), ("0" * 12, "no job"), ("../../x", "not a job ID")):
            code, said = owner("approve", job_id)
            self.assertEqual(code, 125, said)
            self.assertIn(why, said)
        self.assertEqual(owner("approve")[1].strip(), "No job waits for your approval.")

    def test_a_job_cannot_approve(self):
        job_id = self.send()
        with mock.patch.dict(os.environ, {"RUNTHERE_JOB_ID": "a" * 12}):
            code, said = owner("approve", job_id)
        self.assertEqual(code, 125)
        self.assertIn("Only the owner", said)
        self.assertEqual(self.state(job_id), "queued")

    def test_cancelling_and_revoking_end_the_wait(self):
        mine, theirs = self.send(), self.send(self.worker())
        self.assertEqual(self.client.cancel(mine)["state"], "cancelled")
        self.server.auth.revoke(self.server.jobs.jobs[theirs]["token_id"])
        deadline = time.monotonic() + 10
        while self.server.jobs.jobs[theirs]["state"] == "queued" and time.monotonic() < deadline:
            time.sleep(0.05)
        for job_id in (mine, theirs):
            self.server.jobs.approve(job_id)  # a yes that comes too late
        time.sleep(0.4)
        self.assertEqual({self.server.jobs.jobs[job_id]["state"] for job_id in (mine, theirs)},
                         {"cancelled"})
        self.assertFalse(self.trace.exists())

    def test_a_waiting_job_does_not_keep_the_computer_awake(self):
        job_id = self.send()
        deadline = time.monotonic() + 10  # the upload counts until its reply is sent
        while self.server._has_work():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        self.server.jobs.approve(job_id)
        self.wait(self.client, job_id)

    def test_one_that_waits_does_not_hold_up_one_that_may_run(self):
        self.send()
        second = self.send()
        owner("approve", second)
        self.assertEqual(self.wait(self.client, second)["state"], "succeeded")

    def test_the_client_is_told_and_cannot_say_yes(self):
        job_id = self.send()
        self.assertEqual(self.client.job(job_id)["waits_for"], "approval")
        self.client.deadline = time.monotonic() + 3
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            cli.await_job(self.client, job_id)
        self.client.deadline = None
        self.assertIn("its owner has to approve it", errors.getvalue())
        self.assertIn(f"runthere worker approve {job_id}", errors.getvalue())
        owner("approve", job_id)
        self.assertNotIn("waits_for", self.wait(self.client, job_id))

    def test_the_owner_sees_it_in_the_status(self):
        job_id = self.send()
        said = owner("status")[1]
        self.assertIn("1 job waits for your approval: runthere worker approve", said)
        jobs = json.loads(owner("status", "--json")[1])["data"]["jobs"]
        self.assertEqual([(job["id"], job["waits_for"]) for job in jobs], [(job_id, "approval")])

    def test_a_record_that_says_it_was_not_approved_is_never_run(self):
        job_id = self.send()
        with self.server.jobs.pending_condition:  # as if something had queued it all the same
            job = self.server.jobs.jobs[job_id]
            self.server.jobs.pending.setdefault(job["token_id"], []).append(job_id)
            self.server.jobs._ready(job["token_id"])
        time.sleep(0.5)
        self.assertEqual(self.state(job_id), "queued")
        self.assertFalse(self.trace.exists())


class WithoutApproval(WorkerCase):
    def test_jobs_run_at_once(self):
        worker = self.worker()
        job = worker.submit(self.project, ["true"]).job
        self.assertNotIn("waits_for", job)
        self.assertEqual(self.wait(worker, job["id"])["state"], "succeeded")


class AgentTests(JsonCase):
    server_options = ASKS

    def test_json_and_mcp_say_what_it_waits_for(self):
        reply = self.json("run", "--json", "--max-wait", "4", "--", "true")
        self.assertEqual((reply["exit_code"], reply["state"]), (75, "queued"))
        self.assertEqual(reply["job"]["waits_for"], "approval")
        info, failed = mcp._annotate(mcp.TOOLS["runthere_run"], {}, reply, 75)
        self.assertFalse(failed)
        self.assertEqual(info["outcome"], "waits_for_approval")
        self.assertIn("Tell the user", info["note"])
        self.assertIn(f"runthere worker approve {reply['job']['id']}", info["note"])
        self.assertEqual(info["next_tool"]["name"], "runthere_wait")
        self.assertIn("each job needs its owner's approval", self.cli("check").stdout)


class OptionTests(unittest.TestCase):
    def test_serve_and_the_service_take_it(self):
        args = cli.parse(["serve", "--approve"])
        self.assertTrue(limits.from_args(args).approve)
        self.assertIn("--approve", cli.service_command(args))
        self.assertIn("each job needs your approval", limits.from_args(args).summary())
        self.assertFalse(limits.from_args(cli.parse(["serve"])).approve)
        self.assertEqual(limits.given(cli.parse(["service", "install", "--approve"])),
                         {"approve": True})


if __name__ == "__main__":
    unittest.main()
