import unittest

from runthere.cli import exit_status, outcome


class SignalMessageTests(unittest.TestCase):
    def test_failed_signal(self):
        # The worker's numbers, whatever this computer calls them.
        self.assertEqual(outcome("failed", -11), "failed (killed by SIGSEGV, exit 139)")
        self.assertEqual(outcome("failed", -9), "failed (killed by SIGKILL, exit 137)")
        self.assertEqual(outcome("failed", -7), "failed (killed by signal 7, exit 135)")
        self.assertEqual(exit_status("failed", -9), 137)

    def test_unknown_and_regular_exit(self):
        self.assertEqual(outcome("failed", -999), "failed (killed by signal 999, exit 1127)")
        self.assertEqual(outcome("failed", 7), "failed (exit 7)")
        self.assertEqual(outcome("cancelled", -9), "cancelled")
