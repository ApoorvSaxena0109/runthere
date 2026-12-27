import unittest
from unittest.mock import Mock, call, patch

from runthere import RunthereError, cli, report


class RemoveJobs(unittest.TestCase):
    def test_finished_removes_only_terminal_jobs_and_reports_count(self):
        args = cli.parse(["rm", "--finished", "--json"])
        args.out = report.Outcome("rm")
        worker = Mock()
        worker.jobs.return_value = [
            {"id": "done", "state": "succeeded"},
            {"id": "queued", "state": "queued"},
            {"id": "running", "state": "running"},
            {"id": "failed", "state": "failed"},
        ]
        with (
            patch.object(cli, "connect", return_value=worker),
            patch.object(cli, "remove_job") as remove,
            patch.object(cli, "say") as say,
        ):
            self.assertEqual(cli.run_command(args), 0)
        self.assertEqual(
            remove.call_args_list, [call(args, "done"), call(args, "failed")]
        )
        self.assertEqual(args.out.data, {"removed": ["done", "failed"], "failed": []})
        say.assert_called_once_with("Removed 2 finished job(s).")

    def test_finished_with_no_jobs_reports_zero(self):
        args = cli.parse(["rm", "--finished", "--json"])
        args.out = report.Outcome("rm")
        worker = Mock()
        worker.jobs.return_value = [{"id": "running", "state": "running"}]
        with (
            patch.object(cli, "connect", return_value=worker),
            patch.object(cli, "remove_job") as remove,
            patch.object(cli, "say") as say,
        ):
            self.assertEqual(cli.run_command(args), 0)
        remove.assert_not_called()
        self.assertEqual(args.out.data, {"removed": [], "failed": []})
        say.assert_called_once_with("Removed 0 finished job(s).")

    def test_finished_does_not_mask_a_removal_failure(self):
        args = cli.parse(["rm", "--finished", "--json"])
        args.out = report.Outcome("rm")
        worker = Mock()
        worker.jobs.return_value = [{"id": "done", "state": "succeeded"}]
        failure = RunthereError("still running", "busy")
        with (
            patch.object(cli, "connect", return_value=worker),
            patch.object(cli, "remove_job", side_effect=failure),
            patch.object(cli, "say"),
        ):
            self.assertNotEqual(cli.run_command(args), 0)
        self.assertEqual(args.out.data["removed"], [])
        self.assertEqual(
            args.out.data["failed"], [{"id": "done", "message": "still running"}]
        )

    def test_finished_cannot_be_combined_with_ids(self):
        args = cli.parse(["rm", "--finished", "job"])
        args.out = report.Outcome("rm")
        with patch.object(cli, "connect") as connect:
            self.assertNotEqual(cli.run_command(args), 0)
        connect.assert_not_called()

    def test_continue_after_failure(self):
        args = cli.parse(["rm", "first", "busy", "last", "--json"])
        args.out = report.Outcome("rm")
        worker = Mock()
        worker.remove.side_effect = [None, RunthereError("still running", "busy"), None]
        with (
            patch.object(cli, "connect_for", return_value=(worker, None)),
            patch.object(cli, "load_hosts", return_value={"hosts": {}}),
            patch.object(cli.records, "forget") as forget,
            patch.object(cli, "say"),
        ):
            self.assertNotEqual(cli.run_command(args), 0)
        self.assertEqual(forget.call_args_list, [call("first"), call("last")])
        self.assertEqual(args.out.data["removed"], ["first", "last"])
        self.assertEqual(
            args.out.data["failed"], [{"id": "busy", "message": "still running"}]
        )

    def test_single_removed_id_is_a_string(self):
        args = cli.parse(["rm", "--json", "solo"])
        args.out = report.Outcome("rm")
        with patch.object(cli, "remove_job") as remove:
            self.assertEqual(cli.run_command(args), 0)
        remove.assert_called_once_with(args, "solo")
        self.assertEqual(args.out.data, {"removed": "solo"})
