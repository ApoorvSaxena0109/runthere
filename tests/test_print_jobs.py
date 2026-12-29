import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from runthere import cli


class JobsTableTests(unittest.TestCase):
    def test_finished_and_waiting_jobs(self):
        worker = Mock()
        worker.jobs.return_value = [
            dict(id="done", state="succeeded", command=["echo"], created=1,
                 started=10, finished=23, exit_code=0),
            dict(id="next", state="queued", command=["date"], created=2,
                 started=None, finished=None, exit_code=None),
        ]
        for multiple in (False, True):
            config = {"hosts": {"one": {}, "two": {}}}
            for as_json in (False, True):
                args = cli.parse(["jobs", "--json"] if as_json else ["jobs"])
                args.out = SimpleNamespace(data={})
                output = io.StringIO()
                with patch.object(cli, "load_hosts", return_value=config), \
                        patch.object(cli, "several_workers", return_value=multiple), \
                        patch.object(cli, "connect", return_value=worker), \
                        patch.object(cli, "saved_worker", return_value=worker), redirect_stdout(output):
                    self.assertEqual(cli.cmd_jobs(args), 0)
                if as_json:
                    self.assertEqual(output.getvalue(), "")
                    self.assertNotIn("duration", args.out.data["jobs"][0])
                    continue
                lines = output.getvalue().splitlines()
                self.assertIn("EXIT", lines[0])
                for line in lines[1:]:
                    if "succeeded" in line:
                        self.assertEqual(line.split()[-3:], ["0", "13s", "echo"])
                    else:
                        self.assertEqual(line[lines[0].index("EXIT"):lines[0].index("COMMAND")].strip(), "")
