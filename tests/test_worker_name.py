"""A worker chooses its hostname: it must not become part of a command. Loopback only."""

import contextlib
import io
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import cli, system


class WorkerNameTests(WorkerCase):
    def invoke(self, *argv: str) -> str:
        errors, output = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(list(argv)), 0, errors.getvalue())
        return errors.getvalue()

    def pair_with(self, hostname: str) -> str:
        code = self.server.auth.create_code()
        with mock.patch.object(system.socket, "gethostname", return_value=hostname):
            return self.invoke("pair", "--ip", "127.0.0.1", "--port",
                               str(self.server.server_address[1]), "--code", code)

    def test_shell_characters_never_reach_the_saved_name_or_the_hint(self):
        cli.save_host("first", cli.security.encode_token("10.0.0.1", 1, "0" * 64, "s"))
        said = self.pair_with("box; touch PWNED #")
        self.assertIn("boxtouchPWNED", cli.load_hosts()["hosts"])
        self.assertIn("Switch with: runthere use boxtouchPWNED\n", said)
        self.assertNotIn("; touch", said)

    def test_what_is_kept(self):
        self.assertEqual(cli.plain_name("My-box_2.local"), "My-box_2.local")
        self.assertEqual(cli.plain_name("--all $(id)`x`"), "allidx")
        self.assertEqual(cli.plain_name(";;; "), "worker")
        self.assertEqual(len(cli.plain_name("a" * 500)), 100)
        long = "sjc20-cw715-faa3c8e9-e638-413a-9f8e-4c4b3e667a0a-167937EA3C18.local"  # a CI Mac
        self.assertEqual(cli.plain_name(long), long)
        self.assertIsNone(cli.plain_name(None))
        self.assertIsNone(cli.plain_name(["a"]))


if __name__ == "__main__":
    unittest.main()
