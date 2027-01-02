"""`runthere cancel` with several job IDs, and with --all."""

import json
import unittest
from unittest.mock import Mock, call, patch

from commandcase import ResultCommandCase

from runthere import RunthereError, cli, report


class CancelSeveral(unittest.TestCase):
    def cancel(self, worker, *argv):
        args = cli.parse(["cancel", *argv])
        args.out = report.Outcome("cancel")
        with (
            patch.object(cli, "connect", return_value=worker),
            patch.object(cli, "connect_for", return_value=(worker, None)),
            patch.object(cli, "load_hosts", return_value={"hosts": {}, "default": None}),
            patch.object(cli, "CANCEL_SECONDS", 0),
            patch.object(cli, "say") as say,
        ):
            code = cli.run_command(args)
        return code, args.out, [line.args[0] for line in say.call_args_list]

    def test_one_failure_does_not_stop_the_others(self):
        worker = Mock()
        worker.cancel.side_effect = [{"state": "cancelled"}, RunthereError("no such job"),
                                     {"state": "succeeded"}]
        code, out, said = self.cancel(worker, "first", "missing", "ended")
        self.assertEqual(code, 125)
        self.assertEqual(out.data, {"cancelled": ["first"], "finished": ["ended"], "stopping": [],
                                    "failed": [{"id": "missing", "message": "no such job"}]})
        self.assertIn("Cancelled first.", said)
        self.assertIn("runthere: missing: no such job", said)

    def test_all_asks_every_unfinished_job_queued_ones_first(self):
        worker = Mock()
        worker.jobs.return_value = [
            {"id": "running", "state": "running"},
            {"id": "done", "state": "succeeded"},
            {"id": "queued", "state": "queued"},
        ]
        worker.cancel.return_value = {"state": "cancelled"}
        code, out, _ = self.cancel(worker, "--all")
        self.assertEqual(code, 0)
        self.assertEqual(worker.cancel.call_args_list, [call("queued"), call("running")])
        self.assertEqual(out.data["cancelled"], ["queued", "running"])

    def test_all_with_nothing_to_cancel(self):
        worker = Mock()
        worker.jobs.return_value = [{"id": "done", "state": "succeeded"}]
        code, out, said = self.cancel(worker, "--all")
        self.assertEqual((code, said), (0, ["You have no unfinished jobs on this worker."]))
        worker.cancel.assert_not_called()
        self.assertEqual(out.data, {"cancelled": [], "finished": [], "stopping": [], "failed": []})

    def test_a_job_that_ended_before_the_cancel_reached_it_is_not_called_cancelled(self):
        for ids in (["first"], ["first", "second"]):
            worker = Mock()
            worker.cancel.return_value = {"state": "running"}
            with patch.object(cli, "await_job", return_value={"state": "succeeded", "exit_code": 0}), \
                    patch.object(cli, "set_job"):
                code, out, said = self.cancel(worker, *ids)
            self.assertEqual(code, 0)
            self.assertEqual(said, [f"Job {name} finished (succeeded) before it could be cancelled."
                                    for name in ids])
            if len(ids) > 1:
                self.assertEqual((out.data["cancelled"], out.data["finished"]), ([], ids))

    def test_a_job_that_is_still_stopping_is_reported_as_that(self):
        worker = Mock()
        worker.cancel.return_value = {"state": "running"}
        with patch.object(cli, "await_job", side_effect=lambda worker, job_id, job: job):
            code, out, said = self.cancel(worker, "one", "two", "one")
        self.assertEqual(code, 0)
        self.assertEqual(out.data["stopping"], ["one", "two"])
        self.assertIn("Cancel requested for one; it is still stopping.", said)

    def test_ids_and_all_are_one_or_the_other(self):
        for argv in (["cancel", "--all", "job"], ["cancel"]):
            with patch("sys.stderr"), self.assertRaises(cli.UsageExit):
                cli.parse(argv)


class CancelOnAWorker(ResultCommandCase):
    def start(self) -> str:
        return self.ok("run", "-d", "--new", "--", "sleep", "30").strip()

    def test_several_ids_and_all(self):
        jobs = [self.start() for _ in range(4)]
        result = self.cli("cancel", jobs[0], "0" * 12, jobs[1], "--json")
        self.assertEqual(result.returncode, 125, result.stderr)
        data = json.loads(result.stdout)["data"]
        self.assertEqual(data["cancelled"], jobs[:2])
        self.assertEqual([entry["id"] for entry in data["failed"]], ["0" * 12])

        data = json.loads(self.ok("cancel", "--all", "--json"))["data"]
        self.assertEqual(sorted(data["cancelled"]), sorted(jobs[2:]))
        self.assertIn("no unfinished jobs", self.cli("cancel", "--all").stderr)

        data = json.loads(self.ok("cancel", *jobs[:2], "--json"))["data"]
        self.assertEqual(data["finished"] + data["cancelled"], jobs[:2])


if __name__ == "__main__":
    unittest.main()
