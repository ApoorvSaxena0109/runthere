"""Progress on a terminal, mistyped pairing codes, `pull -o` and leftover processes."""

import io
import unittest
from contextlib import redirect_stderr
from unittest import mock

from workercase import WorkerCase

from runthere import cli, workspace


class Terminal(io.StringIO):
    def isatty(self):
        return True


class MeterTests(unittest.TestCase):
    def test_nothing_is_written_when_stderr_is_not_a_terminal(self):
        with redirect_stderr(io.StringIO()) as said:
            cli.meter("uploaded", 10, 20)
            cli.clear_meter()
        self.assertEqual(said.getvalue(), "")

    def test_the_line_is_rewritten_and_cleared_before_a_message(self):
        with redirect_stderr(Terminal()) as said:
            cli.meter("downloaded", 10, 20)
            cli.say("done")
        line = said.getvalue()
        self.assertTrue(line.startswith("\rrunthere: downloaded"), line)
        self.assertTrue(line.endswith("\rdone\n"), line)


class ParseTests(unittest.TestCase):
    def test_pull_takes_output_as_run_does(self):
        args = cli.parse(["pull", "0123456789ab", "-o", "a.txt", "-o", "b"])
        self.assertEqual(args.paths, ["a.txt", "b"])

    def test_a_code_of_the_wrong_shape_is_not_sent(self):
        for code in ("abc", "ABCD-EFG0", "ABCD-EFGH-J"):
            with self.subTest(code=code), mock.patch.object(cli, "pair_and_save") as paired, \
                    redirect_stderr(io.StringIO()) as said:
                self.assertNotEqual(cli.main(["pair", "--ip", "127.0.0.1", "--code", code]), 0)
            paired.assert_not_called()
            self.assertIn("that is not a pairing code", said.getvalue())


@unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
class LeftRunningTests(WorkerCase):
    def output(self, command):
        client = self.worker()
        job = client.submit(self.project, command).job
        self.wait(client, job["id"])
        return (self.server.jobs.directory(job["id"]) / "output.log").read_text()

    def test_a_job_that_leaves_a_process_behind_is_told(self):
        self.assertIn("processes the job left running were stopped",
                      self.output(["sh", "-c", "sleep 30 & echo ok"]))

    def test_a_job_that_leaves_nothing_behind_is_not(self):
        self.assertNotIn("left running", self.output(["sh", "-c", "echo ok"]))


if __name__ == "__main__":
    unittest.main()
