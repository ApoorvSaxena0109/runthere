"""What the client says and suggests when something is in the way."""

import os
import re
import unittest

from test_next import JsonCase

from runthere import security

HINT = "This token is from RUNTHERE_TOKEN: unset it to use a saved worker, or set a new one."


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class EnvironmentTokenTests(JsonCase):
    def token(self) -> str:
        """A token of this worker that nothing is saved for."""
        secret = self.server.auth.issue("env")[1]
        return security.encode_token("127.0.0.1", self.server.server_address[1],
                                     self.server.fingerprint, secret)

    def revoked(self) -> str:
        before = set(self.server.auth.list_tokens())
        token = self.token()
        for token_id in set(self.server.auth.list_tokens()) - before:
            self.server.auth.revoke(token_id)
        return token

    def test_a_refused_token_is_said_to_come_from_the_variable(self):
        for token, problem in ((self.revoked(), "revoked"), ("rt_damaged", "the token is damaged"),
                               ("not-one", "not a runthere token")):
            env = {"RUNTHERE_TOKEN": token}
            for command in (("run", "--", "true"), ("check",), ("jobs",), ("wait", "0" * 12)):
                result = self.cli(*command, env=env)
                self.assertEqual(result.returncode, 125, result.stderr)
                self.assertIn(problem, result.stderr, command)
                self.assertIn(HINT, result.stderr, command)
            reply = self.json("jobs", "--json", env=env)
            self.assertEqual(reply["error"]["type"], "auth")
            self.assertIn(HINT, reply["error"]["message"])

    def test_a_refused_saved_token_is_not_blamed_on_the_variable(self):
        for token_id in self.server.auth.list_tokens():
            self.server.auth.revoke(token_id)
        result = self.cli("jobs", "--host", "box", env={"RUNTHERE_TOKEN": "rt_damaged"})
        self.assertIn("revoked", result.stderr)
        self.assertNotIn("RUNTHERE_TOKEN", result.stderr)
        result = self.cli("jobs")
        self.assertNotIn("RUNTHERE_TOKEN", result.stderr)

    def test_login_and_pair_say_that_the_variable_still_wins(self):
        env = {"RUNTHERE_TOKEN": self.revoked()}
        said = self.cli("login", "--name", "work", stdin=self.token(), env=env)
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertIn("RUNTHERE_TOKEN is set", said.stderr)

        code = self.server.auth.create_code()
        said = self.cli("pair", "--ip", "127.0.0.1", "--port", str(self.server.server_address[1]),
                        "--code", code, "--name", "box", env=env)
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertIn("RUNTHERE_TOKEN is set", said.stderr)
        # box is the default, but without --host `token` would print the one in the variable.
        self.assertIn("`runthere token --host box`", said.stderr)

        quiet = self.cli("login", "--name", "work", stdin=self.token())
        self.assertNotIn("RUNTHERE_TOKEN", quiet.stderr)


if __name__ == "__main__":
    unittest.main()
