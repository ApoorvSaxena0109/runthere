"""Fixes in the client, the listing of results and `setup`."""

import json
import os
import unittest

from test_results_cli import ResultCommandCase


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class TailTests(ResultCommandCase):
    """--tail N gives the last N lines however long they are."""

    def test_tail_reads_further_back_than_one_chunk(self):
        lines = [f"{n:031d}\n" for n in range(1, 6001)]  # 32 bytes each, 192 KB in all
        _, job = self.run_job("awk 'BEGIN { for (i = 1; i <= 6000; i++) printf \"%031d\\n\", i }'")
        for wanted in (5000, 6000, 7000):
            out = self.ok("logs", job, "--tail", str(wanted))
            self.assertEqual(out, "".join(lines[-wanted:]), wanted)
        self.assertEqual(self.ok("wait", job, "--tail", "3000"), "".join(lines[-3000:]))
        self.assertEqual(self.ok("logs", job, "--tail", "1"), lines[-1])
        self.assertEqual(self.ok("logs", job, "--tail", "0"), "")

    def test_json_tail_does_not_start_in_the_middle_of_a_line(self):
        # 100 bytes a line: the last 64 KB begin inside one of them
        _, job = self.run_job("awk 'BEGIN { for (i = 1; i <= 1000; i++) printf \"%099d\\n\", i }'")
        reply = json.loads(self.ok("logs", job, "--json", "--tail", "900"))
        found = reply["output_tail"].splitlines()
        self.assertEqual({len(line) for line in found}, {99}, found[0])
        self.assertEqual(int(found[-1]), 1000)
        self.assertEqual(len(found), 655)

    def test_json_tail_keeps_a_single_line_longer_than_a_chunk(self):
        _, job = self.run_job("awk 'BEGIN { for (i = 1; i <= 7000; i++) printf \"0123456789\" }'")
        reply = json.loads(self.ok("logs", job, "--json", "--tail", "900"))
        self.assertGreater(len(reply["output_tail"]), 60_000)


if __name__ == "__main__":
    unittest.main()
