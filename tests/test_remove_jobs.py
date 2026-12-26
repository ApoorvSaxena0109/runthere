import unittest
from unittest.mock import Mock, call, patch

from runthere import RunthereError, cli, report


class RemoveJobs(unittest.TestCase):
    def test_continue_after_failure(self):
        args = cli.parse(["rm", "first", "busy", "last", "--json"])
        args.out = report.Outcome("rm")
        worker = Mock()
        worker.remove.side_effect = [None, RunthereError("still running", "busy"), None]
        with patch.object(cli, "connect_for", return_value=(worker, None)), \
                patch.object(cli, "load_hosts", return_value={"hosts": {}}), \
                patch.object(cli.records, "forget") as forget, patch.object(cli, "say"):
            self.assertNotEqual(cli.run_command(args), 0)
        self.assertEqual(forget.call_args_list, [call("first"), call("last")])
        self.assertEqual(args.out.data["removed"], ["first", "last"])
        self.assertEqual(args.out.data["failed"], [{"id": "busy", "message": "still running"}])

    def test_single_removed_id_is_a_string(self):
        args = cli.parse(["rm", "--json", "solo"])
        args.out = report.Outcome("rm")
        with patch.object(cli, "remove_job") as remove:
            self.assertEqual(cli.run_command(args), 0)
        remove.assert_called_once_with(args, "solo")
        self.assertEqual(args.out.data, {"removed": "solo"})
