"""tools/run_tests.py, the runner that CI uses."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import run_tests  # noqa: E402

HUNG = '''import time
import unittest


class Hung(unittest.TestCase):
    def test_never_ends(self):
        print("got this far")
        time.sleep(60)
'''


class RunTests(unittest.TestCase):
    def test_a_hung_file_is_stopped_and_shows_what_it_had(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "test_hung.py")
            path.write_text(HUNG)
            with mock.patch.object(run_tests, "TESTS", Path(folder)):
                name, code, output, seconds = run_tests.run(path, 10)
        self.assertEqual(name, "test_hung.py")
        self.assertNotEqual(code, 0)
        self.assertLess(seconds, 50)
        for part in ("test_never_ends", "got this far", "stopped after 10 s"):
            self.assertIn(part, output)


if __name__ == "__main__":
    unittest.main()
