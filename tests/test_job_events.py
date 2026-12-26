import unittest
from unittest.mock import Mock, patch

from runthere.owner import note_job_state


class JobEventTests(unittest.TestCase):
    @patch("runthere.owner.time.strftime", return_value="12:30:01")
    @patch("builtins.print")
    def test_start_and_finish(self, output, clock):
        control = Mock()
        job = {"id": "abc", "started": 10, "finished": 11.25, "exit_code": 0}
        note_job_state(control, job, {"state": "running"})
        output.assert_called_once_with("[12:30:01] job abc started", flush=True)
        note_job_state(control, job, {"state": "succeeded"})
        output.assert_called_with("[12:30:01] job abc succeeded (exit 0, run time 1.2s)", flush=True)

    def test_closed_terminal_keeps_log(self):
        control = Mock()
        with patch("builtins.print", side_effect=BrokenPipeError):
            note_job_state(control, {"id": "abc"}, {"state": "cancelled"})
        control.log.assert_called_once_with("finished", job="abc", token=None, state="cancelled",
                                            exit_code=None, seconds=None)
