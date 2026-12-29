"""Saying why a queued job is not starting."""

import contextlib
import io
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import Unreachable, cli, limits
from runthere.client import Worker


class HeldTests(WorkerCase):
    def setUp(self):
        super().setUp()
        self.client = self.worker()
        self.client.submit(self.project, ["sleep", "30"])
        self.job = self.client.submit(self.project, ["true"], new=True).job["id"]

    def watched(self, watch, seconds: float = 3) -> str:
        self.client.deadline = time.monotonic() + seconds
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            watch()
        self.client.deadline = None
        return errors.getvalue()

    def watches(self) -> tuple:
        return (lambda: cli.follow(self.client, self.job, "again"),
                lambda: cli.await_job(self.client, self.job))

    def test_a_paused_worker_is_named(self):
        self.server.control.pause()
        for watch in self.watches():
            said = self.watched(watch)
            self.assertIn(f"job {self.job} is queued; the worker's owner has paused it", said)
            self.assertEqual(said.count("is queued"), 1)

    def test_battery_is_named(self):
        self.server.jobs.limits = limits.Limits(allow_battery=False)
        with mock.patch.object(self.server.jobs.power, "on_battery", return_value=True):
            for watch in self.watches():
                self.assertIn("is queued; the worker is on battery power", self.watched(watch))

    def test_a_pause_that_comes_later_is_said_once(self):
        with mock.patch.object(cli, "HELD_SECONDS", 0.1):
            real = Worker.status
            asked = []

            def status(worker):
                asked.append(True)
                if len(asked) == 2:
                    self.server.control.pause()
                return real(worker)

            with mock.patch.object(Worker, "status", status):
                said = self.watched(self.watches()[1], 5)
        self.assertEqual(said.count("is queued; waiting for the worker to start it"), 1)
        self.assertEqual(said.count("has paused it"), 1)

    def test_an_older_worker_or_a_failed_status_gets_the_plain_line(self):
        for answer in ({"return_value": {}}, {"side_effect": Unreachable("cannot reach x")},
                       {"return_value": None}):
            with mock.patch.object(Worker, "status", **answer):
                self.assertIn("is queued; waiting for the worker to start it",
                              self.watched(self.watches()[0]))

    def test_a_status_that_hangs_does_not_pass_the_deadline(self):
        with mock.patch.object(Worker, "status", lambda worker: time.sleep(20)):
            began = time.monotonic()
            self.client.deadline = began + 1
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                cli.say_queued(self.client, self.job, 0.0)
        self.assertLess(time.monotonic() - began, 2)
        self.assertIn("waiting for the worker to start it", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
