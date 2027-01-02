"""Ctrl+C and --max-wait while the worker is taking a job and has not answered yet."""

import contextlib
import io
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from commandcase import JsonCase
from helpers import environment

from runthere import cli, client

WAITING = "waiting for the worker's answer"
MAY = "the job may have been created; look with `runthere jobs` before running it again"


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class SubmitCase(JsonCase):
    def slow(self, part, name: str):
        """The worker's first call of `part.name` waits until it is released."""
        real = getattr(part, name)
        entered, release = threading.Event(), threading.Event()

        def wrapper(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(60)
            return real(*args, **kwargs)

        patch = mock.patch.object(part, name, wrapper)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(release.set)
        return entered, release

    def jobs_there(self) -> list:
        return list(self.server.jobs.jobs.values())

    def eventually(self, true) -> None:
        deadline = time.monotonic() + 20
        while not true():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)


class CtrlCTests(SubmitCase):
    def start(self, *argv) -> subprocess.Popen:
        process = subprocess.Popen(
            [sys.executable, "-m", "runthere", "run", *argv], cwd=self.project,
            env=environment(self.root / "home", HOME=str(self.user_home)),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait, 30)
        self.addCleanup(process.kill)
        return process

    def ctrl_c(self, process: subprocess.Popen) -> None:
        """Press it once the client is waiting for the network. Python looks for signals just
        before that wait, and one that comes in between is not noticed until the wait ends."""
        time.sleep(0.3)
        process.send_signal(signal.SIGINT)

    def interrupt(self, process: subprocess.Popen, entered: threading.Event) -> None:
        self.assertTrue(entered.wait(30))
        self.ctrl_c(process)
        for line in process.stderr:
            if WAITING in line:
                return
        self.fail("Ctrl+C was not held until the worker answered")

    def finish(self, process: subprocess.Popen) -> tuple:
        out, said = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 130, said)
        return out, said

    def test_the_job_is_cancelled_once_the_worker_answers(self):
        entered, release = self.slow(self.server.blobs, "materialise")
        process = self.start("--json", "--", "sleep", "30")
        self.interrupt(process, entered)
        release.set()
        out, said = self.finish(process)
        reply = json.loads(out)
        self.assertEqual((reply["state"], reply["error"], reply["next"]), ("cancelled", None, None))
        self.assertIn(f"runthere: cancelled job {reply['job']['id']}", said)
        self.eventually(lambda: [job["state"] for job in self.jobs_there()] == ["cancelled"])

    def test_a_second_ctrl_c_gives_up_and_says_the_job_may_exist(self):
        entered, release = self.slow(self.server.blobs, "materialise")
        process = self.start("--json", "--", "true")
        self.interrupt(process, entered)
        self.ctrl_c(process)
        out, said = self.finish(process)
        reply = json.loads(out)
        self.assertIsNone(reply["state"])
        self.assertEqual(reply["error"], {"type": "transfer", "message": MAY})
        self.assertEqual(reply["next"], "runthere jobs --json")
        self.assertIn(MAY, said)

    def test_nothing_is_sent_after_ctrl_c_if_there_was_no_job_yet(self):
        (self.project / "data").write_text("x")
        entered, release = self.slow(self.server.blobs, "missing")
        process = self.start("--json", "--", "true")
        self.interrupt(process, entered)
        release.set()
        out, _ = self.finish(process)
        reply = json.loads(out)
        self.assertEqual((reply["state"], reply["error"], reply["next"]),
                         ("not_submitted", None, None))
        self.assertEqual((self.jobs_there(), self.stored()), ([], []))

    def test_a_job_that_was_already_there_is_left_running(self):
        job = self.json("run", "-d", "--json", "--", "sleep", "30")["job"]["id"]
        entered, release = self.slow(self.server.jobs, "twin")
        process = self.start("--", "sleep", "30")
        self.interrupt(process, entered)
        release.set()
        _, said = self.finish(process)
        self.assertIn(f"stopped watching. To stop the job: runthere cancel {job}", said)
        self.assertIn(self.json("jobs", job, "--json")["state"], ("queued", "running"))
        self.ok("cancel", job)


class UnansweredTests(SubmitCase):
    def test_max_wait_running_out_while_the_worker_takes_the_job(self):
        (self.project / "data").write_text("x")  # so that it is asked for first
        entered, release = self.slow(self.server.blobs, "materialise")
        reply = self.json("run", "--json", "--max-wait", "1", "--", "true")
        self.assertTrue(entered.is_set())
        self.assertEqual((reply["exit_code"], reply["state"], reply["error"]["type"]),
                         (125, None, "transfer"))
        self.assertIn("--max-wait ran out while the worker was taking the job; it may have been "
                      "created, look with `runthere jobs` before running it again",
                      reply["error"]["message"])
        self.assertEqual(shlex.split(reply["next"]), ["runthere", "jobs", "--json"])
        release.set()
        self.eventually(lambda: [job["state"] for job in self.jobs_there()] == ["succeeded"])

    def lose_every_request(self, sent: bool) -> dict:
        lost = client.Unreachable("cannot reach it")
        if sent:
            lost.sent = True
        printed = io.StringIO()
        with mock.patch.object(client.Worker, "post_job", side_effect=lost), \
                mock.patch.object(time, "sleep", lambda _: None), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["run", "--json", "--dir", str(self.project), "--", "true"])
        return json.loads(next(line for line in printed.getvalue().splitlines()
                               if line.startswith("{")))

    def test_a_submission_never_answered_is_not_called_not_submitted(self):
        with mock.patch.dict("os.environ", {"HOME": str(self.user_home)}):
            reply = self.lose_every_request(sent=True)
            self.assertEqual((reply["state"], reply["error"]["type"]), (None, "unreachable"))
            self.assertIn("the job may have been created", reply["error"]["message"])
            reply = self.lose_every_request(sent=False)  # no connection: nothing was sent
            self.assertEqual(reply["state"], "not_submitted")
            self.assertNotIn("may have been created", reply["error"]["message"])


if __name__ == "__main__":
    unittest.main()
