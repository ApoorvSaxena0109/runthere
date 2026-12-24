"""`serve`, the server and the command line use the service and awake modules."""

import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import cli, owner, service


class Recorder:
    def __init__(self):
        self.busy, self.closed = [], False

    def update(self, busy):
        self.busy.append(busy)

    def close(self):
        self.closed = True


class KeeperWiringTests(WorkerCase):
    def seen(self, value: bool) -> bool:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.server.keeper.busy[-1:] == [value]:
                return True
            time.sleep(0.05)
        return False

    def test_busy_while_a_job_runs_and_closed_at_the_end(self):
        self.server.keeper = keeper = Recorder()
        worker = self.worker()
        self.assertTrue(self.seen(False))
        job = worker.submit(self.project, ["sleep", "2"], {}).job
        self.assertTrue(self.seen(True))
        self.wait(worker, job["id"])
        self.assertTrue(self.seen(False))
        self.server.shutdown()
        self.server.server_close()
        self.assertTrue(keeper.closed)


    def test_a_paused_worker_with_waiting_jobs_may_sleep(self):
        self.server.keeper = Recorder()
        worker = self.worker()
        self.wait(worker, worker.submit(self.project, ["true"], {}).job["id"])
        self.server.control.flags.mkdir(exist_ok=True)
        with mock.patch.object(self.server.jobs, "waiting_and_running", return_value=(1, 0)):
            self.assertTrue(self.server._has_work())
            self.server.control.pause()
            self.assertFalse(self.server._has_work())


class ParserTests(unittest.TestCase):
    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def test_service_commands(self):
        for argv in (["service", "install"], ["service", "status"], ["service", "remove"]):
            self.assertTrue(callable(self.parse(*argv).handler))

    def test_serve_sleep_options(self):
        args = self.parse("serve", "--stay-awake")
        self.assertEqual((args.stay_awake, args.no_keep_awake), (True, False))
        with mock.patch("sys.stderr"), self.assertRaises(cli.UsageExit):
            self.parse("serve", "--stay-awake", "--no-keep-awake")

    def test_status_as_json_has_the_usual_envelope(self):
        found = {"installed": False}
        out = io.StringIO()
        with mock.patch.object(service, "gather_status", return_value=found), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["service", "status", "--json"]), 0)
        reply = json.loads(out.getvalue())
        self.assertEqual((reply["command"], reply["data"], reply["next"]),
                         ("service", found, None))

    def test_worker_status_looks_where_the_service_writes(self):
        for platform, backend in (("linux", service.Systemd), ("darwin", service.Launchd)):
            for extra in ({}, {"XDG_CONFIG_HOME": "/nowhere/config"}):
                environ = {"HOME": "/nowhere/home", **extra}
                host = service.Host(platform=platform, environ=environ, uid=1000,
                                    run=lambda argv, **_: service.Result(1))  # no manager
                with mock.patch.dict(os.environ, environ, clear=True), \
                        mock.patch("pathlib.Path.is_file", return_value=True):
                    self.assertEqual(owner.service_file(platform), backend(host).path("worker"))

    def test_the_hint_keeps_what_serve_was_asked_to_do(self):
        args = self.parse("serve", "--docker", "img", "--docker-gpus", "--slots", "2", "--stay-awake")
        self.assertEqual(cli.service_command(args), "runthere service install --docker img "
                                                    "--docker-gpus --slots 2 --stay-awake")


if __name__ == "__main__":
    unittest.main()
