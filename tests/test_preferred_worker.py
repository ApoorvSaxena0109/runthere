import io
import unittest
from contextlib import nullcontext, redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

from runthere import cli


class ForgetTests(unittest.TestCase):
    def test_announce_only_a_changed_default(self):
        for removed, default in [("one", "two"), ("two", "one")]:
            with self.subTest(removed=removed):
                config = {"hosts": {"one": {}, "two": {}}, "default": "one"}
                output = io.StringIO()
                with patch.object(cli, "changing_hosts", return_value=nullcontext(config)):
                    with redirect_stderr(output):
                        cli.cmd_forget(SimpleNamespace(name=removed))
                self.assertEqual(config["default"], default)
                if removed == "one":
                    self.assertIn("Default worker is now 'two'", output.getvalue())
                else:
                    self.assertNotIn("Default worker", output.getvalue())
