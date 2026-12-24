"""What the client says and suggests when something is in the way."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_cli import environment, free_port
from test_next import JsonCase
from test_review_fixes import second_server

from runthere import owner, security
from runthere.client import Worker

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


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class CodeTests(unittest.TestCase):
    def code(self, home: Path) -> str:
        result = subprocess.run([sys.executable, "-m", "runthere", "code"],
                                env=environment(home), capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Pairing code:", result.stderr)
        return result.stderr

    def test_a_code_with_nothing_serving_says_so(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertIn("`runthere serve` is not running here", self.code(Path(home)))

    def test_nothing_is_added_while_serving(self):
        with tempfile.TemporaryDirectory() as home:
            server = Path(home) / "server"
            server.mkdir()
            with open(server / "serve.lock", "a") as instance:
                self.assertTrue(owner.acquire_serve_lock(instance))
                self.assertNotIn("not running", self.code(Path(home)))


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class LostJobTests(JsonCase):
    def test_a_lost_job_says_why_and_what_next(self):
        job = self.json("run", "-d", "--json", "--", "true")["job"]["id"]
        self.wait(self.saved(), job)
        self.server.jobs.jobs[job].update(state="lost", exit_code=None)  # as after a restart
        result = self.cli("wait", job)
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn(f"job {job} lost (`serve` stopped or the worker restarted before it "
                      "finished; run it again if that is safe)", result.stderr)
        reply = self.json("wait", job, "--json")
        self.assertEqual((reply["state"], reply["error"], reply["next"]), ("lost", None, None))

    def saved(self) -> Worker:
        hosts = json.loads((self.root / "home" / "hosts.json").read_text())["hosts"]
        return Worker(hosts["box"]["token"])


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class AddressOverrideHintTests(JsonCase):
    def test_suggested_commands_keep_the_address_override(self):
        self.login("gpu", second_server(self))
        self.ok("address", "box", f"127.0.0.1:{free_port()}")
        env = {"RUNTHERE_ADDRESS": f"127.0.0.1:{self.server.server_address[1]}"}

        reply = self.json("run", "--json", "--max-wait", "4", "--", "sh", "-c",
                          "sleep 6; echo finished", env=env)
        job = reply["job"]["id"]
        self.assertEqual(reply["exit_code"], 75, reply["error"])
        while reply["next"]:
            words = shlex.split(reply["next"])
            self.assertNotIn("--host", words)
            reply = self.json(*words[1:], env=env)
        self.assertEqual((reply["exit_code"], reply["output_tail"]), (0, "finished\n"),
                         reply["error"])

        said = self.cli("run", "-d", "--", "true", env=env)
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertNotIn("--host", said.stderr.split("Follow it with: ")[1])
        # A worker that was named stays named.
        named = self.json("jobs", job, "--json", "--host", "box", env=env)
        self.assertEqual(named["next"], "runthere check --json --host box")
        other = self.cli("run", "-d", "--host", "gpu", "--", "true", env=env)
        self.assertIn("--host gpu", other.stderr.split("Follow it with: ")[1])


if __name__ == "__main__":
    unittest.main()
