"""What the client says and suggests when something is in the way."""

import contextlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from commandcase import JsonCase
from helpers import environment, free_port
from test_review_fixes import second_server
from workercase import WorkerCase

from runthere import cli, client, owner, results, security
from runthere.client import Worker

HINT = "This token is from RUNTHERE_TOKEN: unset it to use a saved worker, or set a new one."


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class EnvironmentHostTests(JsonCase):
    def test_selected_worker_and_explicit_override(self):
        self.login("gpu", second_server(self))
        env = {"RUNTHERE_HOST": "gpu", "RUNTHERE_TOKEN": "invalid",
               "RUNTHERE_ADDRESS": "127.0.0.1:9"}
        self.assertEqual(self.ok("token", env=env), self.ok("token", "--host", "gpu"))
        self.assertEqual(self.ok("token", "--host", "box", env=env), self.ok("token"))
        self.ok("run", "--host", "box", "--", "true", env=env)
        self.ok("run", "--", "true", env=env)
        jobs = self.json("jobs", "--json", env=env)["data"]["jobs"]
        gpu_jobs = self.json("jobs", "--host", "gpu", "--json")["data"]["jobs"]
        self.assertEqual(len(jobs), 1)
        self.assertEqual([job["id"] for job in jobs], [job["id"] for job in gpu_jobs])
        self.assertEqual(self.ok("token", env={"RUNTHERE_HOST": ""}), self.ok("token"))

    def test_cancel_all_stays_on_the_selected_worker(self):
        self.login("gpu", second_server(self))
        env = {"RUNTHERE_HOST": "gpu"}
        start = ("run", "-d", "--new", "--", "sleep", "30")
        box = self.ok(*start).strip()
        gpu = self.ok(*start, env=env).strip()
        selected = self.json("cancel", "--all", "--json", env=env)
        self.assertEqual(selected["data"]["cancelled"], [gpu])
        default = self.json("cancel", "--all", "--json")
        self.assertEqual(default["data"]["cancelled"], [box])

    def test_unknown_worker_does_not_fall_back(self):
        env = {"RUNTHERE_HOST": "unknown"}
        result = self.cli("jobs", env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no saved worker called 'unknown'", result.stderr)
        self.ok("jobs", "--host", "box", env=env)

    def test_follow_up_still_names_the_worker_outside_the_session(self):
        self.login("gpu", second_server(self))
        result = self.cli("run", "-d", "--", "true", env={"RUNTHERE_HOST": "gpu"})
        self.assertEqual(result.returncode, 0, result.stderr)
        command = result.stderr.split("Follow it with: ")[1].splitlines()[0]
        self.assertIn("--host gpu", command)
        self.ok(*shlex.split(command)[1:], env={"RUNTHERE_HOST": "box"})

    def test_use_explains_the_override(self):
        result = self.cli("use", "box", env={"RUNTHERE_HOST": "gpu"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("RUNTHERE_HOST", result.stderr)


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

    def test_use_and_hosts_warn_about_the_token_without_changing_stdout(self):
        env = {"RUNTHERE_TOKEN": "testing-only"}
        use = self.cli("use", "box", env=env)
        self.assertEqual(use.returncode, 0, use.stderr)
        self.assertIn("RUNTHERE_TOKEN is set", use.stderr)
        for args in (("hosts",), ("hosts", "--json")):
            with self.subTest(args=args):
                result = self.cli(*args, env=env)
                default = self.cli(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, default.stdout)
                self.assertIn("RUNTHERE_TOKEN is set", result.stderr)
                self.assertNotIn("RUNTHERE_TOKEN", default.stderr)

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
class JobProjectTests(JsonCase):
    def test_jobs_show_local_project_or_null(self):
        self.ok("run", "--", "true")
        jobs = self.json("jobs", "--json")["data"]["jobs"]
        self.assertEqual(jobs[0]["project"], str(self.project.resolve()))

        self.login("gpu", second_server(self))
        self.ok("run", "--host", "gpu", "--", "true")
        for record in (self.root / "home" / "jobs").glob(f"*-{jobs[0]['id']}.json"):
            record.unlink()
        jobs = self.json("jobs", "--json")["data"]["jobs"]
        self.assertEqual({j["worker"]: j["project"] for j in jobs},
                         {"box": None, "gpu": str(self.project.resolve())})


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


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class ResumeCommandTests(JsonCase):
    def test_resume_commands_keep_max_wait(self):
        ran = self.cli("run", "--max-wait", "2", "--", "sleep", "30")
        self.assertEqual(ran.returncode, 75, ran.stderr)
        job = re.search(r"job ([0-9a-f]{12}) is still running", ran.stderr)[1]
        again = f"runthere wait {job} --max-wait 2\n"
        self.assertIn(f"pick the job up with: {again}", ran.stderr)
        self.assertIn(f"Check again with: {again}", ran.stderr)
        waited = self.cli("wait", job, "--max-wait", "0.5")
        self.assertIn(f"Check again with: runthere wait {job} --max-wait 0.5\n", waited.stderr)
        self.ok("cancel", job)

    def test_the_rest_of_a_download_keeps_max_wait(self):
        _, job = self.run_job("echo 1 > a; echo 2 > b")
        release, real = threading.Event(), results.send

        def send(directory, path, offset, write, copy_of):
            if path == "b":
                release.wait(30)
            real(directory, path, offset, write, copy_of)

        with mock.patch.object(results, "send", send):
            try:
                waited = self.cli("wait", job, "--max-wait", "3", "-o", "a", "-o", "b",
                                  "--into", "got")
            finally:
                release.set()
        self.assertEqual(waited.returncode, 75, waited.stderr)
        self.assertIn(f"Get the rest with: runthere wait {job} --max-wait 3 -o a -o b",
                      waited.stderr)


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class LostWhileWaitingTests(WorkerCase):
    """The connection goes while nothing is streamed."""

    def lost(self, *argv) -> dict:
        lost = client.Unreachable("cannot reach it")
        clock = types.SimpleNamespace(sleep=lambda _: None, time=time.time,
                                      monotonic=time.monotonic)
        printed = io.StringIO()
        with mock.patch.object(client.Worker, "job", side_effect=lost), \
                mock.patch.object(cli, "time", clock), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
            cli.main(list(argv))
        # The worker in this process logs to stdout too.
        return json.loads(next(line for line in printed.getvalue().splitlines()
                               if line.startswith("{")))

    def test_the_error_says_how_to_resume(self):
        code = self.server.auth.create_code()
        token, _ = client.pair("127.0.0.1", self.server.server_address[1], code, "test")
        with mock.patch.dict("os.environ", {"RUNTHERE_TOKEN": token}):
            ran = self.lost("run", "--json", "--dir", str(self.project), "-o", "out",
                            "--", "sleep", "30")
            job = ran["job"]["id"]
            self.assertEqual((ran["error"]["type"], ran["next"]),
                             ("unreachable", "runthere check --json"))
            resume = "The job may still be running. Resume with: "
            command = ran["error"]["message"].split(resume)[1]
            self.assertEqual(shlex.split(command), [
                "runthere", "wait", job, "--json", "--max-wait", "90", "-o", "out",
                "--into", str(self.project)])
            waited = self.lost("wait", job, "--json", "--max-wait", "600", "--changed",
                               "--into", str(self.project))
            command = waited["error"]["message"].split(resume)[1]
            self.assertEqual(shlex.split(command), [
                "runthere", "wait", job, "--json", "--max-wait", "600", "--changed",
                "--into", str(self.project)])
        worker = client.Worker(token)
        worker.cancel(job)
        self.wait(worker, job)


if __name__ == "__main__":
    unittest.main()
