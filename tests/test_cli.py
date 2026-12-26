"""Drive the real `runthere` command against a real `runthere serve` process."""

import contextlib
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import runthere
from runthere import cli, report, security
from runthere.cli import load_hosts, save_host

PACKAGE_PARENT = str(Path(runthere.__file__).resolve().parents[1])


def environment(home: Path, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("RUNTHERE_")}
    env.update({"RUNTHERE_HOME": str(home), "PYTHONPATH": PACKAGE_PARENT, **extra})
    return env


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class PairingCodeDisplayTests(unittest.TestCase):
    def test_pairing_code_lifetime_keeps_remainder_seconds(self):
        for ttl, duration in ((30, "30 seconds"), (60, "1 minute"),
                              (150, "2 minutes 30 seconds"), (179, "2 minutes 59 seconds"),
                              (600, "10 minutes")):
            with self.subTest(ttl=ttl), contextlib.redirect_stderr(io.StringIO()) as output:
                cli.print_code("ABCD-EFGH", ttl, "stay valid")
            self.assertIn(f"Works once, for {duration}.", output.getvalue())


class ReportInputTests(unittest.TestCase):
    def test_non_mapping_changes_do_not_break_empty_result_detection(self):
        for changes in (None, [], "unexpected"):
            self.assertFalse(report.nothing_to_list("failed", {"changes": changes}, []))

        changes = {"added": [], "modified": [], "unlisted": []}
        self.assertTrue(report.nothing_to_list("failed", {"changes": changes}, []))


class CliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.worker_home = self.root / "worker"
        self.client_home = self.root / "client"
        self.project = self.root / "project"
        self.project.mkdir()

        self.port = free_port()
        log = self.root / "serve.log"
        with open(log, "w") as out:
            server = subprocess.Popen(
                [sys.executable, "-m", "runthere", "serve", "--bind", "127.0.0.1",
                 "--port", str(self.port), "--no-keep-awake", "--allow-battery"],
                env=environment(self.worker_home), stdout=out, stderr=subprocess.STDOUT,
            )
        self.addCleanup(server.wait, 15)
        self.addCleanup(server.terminate)
        deadline = time.monotonic() + 20
        while "Waiting for jobs" not in log.read_text():
            if server.poll() is not None or time.monotonic() > deadline:
                self.fail(f"server did not start: {log.read_text()}")
            time.sleep(0.05)
        self.code = re.search(r"Pairing code:\s+(\S+)", log.read_text())[1]

    def cli(self, *args, home=None, stdin="", env=None):
        return subprocess.run(
            [sys.executable, "-m", "runthere", *args], cwd=self.project, input=stdin,
            env=environment(home or self.client_home, **(env or {})),
            capture_output=True, text=True, timeout=60,
        )

    def ok(self, *args, **kwargs) -> str:
        result = self.cli(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def jobs(self) -> list:
        return json.loads(self.ok("jobs", "--json"))["data"]["jobs"]

    def pair(self) -> str:
        """Pair, check that no token was printed, and return the saved one."""
        said = self.cli("pair", "--ip", "127.0.0.1", "--port", str(self.port), "--code", self.code)
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertNotIn("rt_", said.stdout + said.stderr)
        self.assertIn("`runthere token` prints it", said.stderr)
        return self.ok("token").strip()

    def test_serve_started_while_paused_says_so(self):
        home, log = self.root / "paused", self.root / "paused.log"
        subprocess.run([sys.executable, "-m", "runthere", "worker", "pause"], check=True,
                       env=environment(home), capture_output=True, timeout=60)
        with open(log, "w") as out:
            server = subprocess.Popen(
                [sys.executable, "-m", "runthere", "serve", "--bind", "127.0.0.1",
                 "--port", str(free_port()), "--no-keep-awake", "--no-code"],
                env=environment(home), stdout=out, stderr=subprocess.STDOUT,
            )
        self.addCleanup(server.wait, 15)
        self.addCleanup(server.terminate)
        deadline = time.monotonic() + 20
        while "Waiting for jobs" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("runthere worker resume", log.read_text())

    def test_pair_status_and_run(self):
        token = self.pair()
        self.assertTrue(token.startswith("rt_"))
        self.assertIn(f"127.0.0.1:{self.port}", self.ok("hosts"))
        self.assertIn("CPU", self.ok("status"))
        self.assertEqual(json.loads(self.ok("status", "--json"))["data"]["there"]["slots"], 1)

        result = self.cli("run", "--", "sh", "-c", "echo hello; exit 3")
        self.assertEqual((result.returncode, result.stdout), (3, "hello\n"))
        self.assertEqual(self.jobs()[0]["exit_code"], 3)

    def test_tokens_json(self):
        def listed(secret=None):
            output = self.ok("tokens", "--json", home=self.worker_home)
            if secret:
                self.assertNotIn(secret, output)
            reply = json.loads(output)
            self.assertTrue(reply["ok"])
            return reply["data"]["tokens"]

        self.assertEqual(listed(), [])
        token = self.ok("new-token", "--name", "agent", home=self.worker_home)
        rows = listed(security.decode_token(token)["secret"])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(set(row), {"id", "state", "created", "expires", "renews_until",
                                    "how", "last_used", "last_from", "label"})
        self.assertEqual((row["state"], row["how"], row["label"]), ("active", "new-token", "agent"))
        self.assertIn(row["id"], self.ok("tokens", home=self.worker_home))

    def test_token_created_on_the_worker(self):
        token = self.ok("new-token", "--name", "agent", home=self.worker_home)
        self.assertRegex(token, r"^rt_[\w-]+\n$")
        self.assertEqual(security.decode_token(token)["port"], self.port)
        self.assertIn("agent", self.ok("tokens", home=self.worker_home))

        # As an environment variable, with nothing saved on the client.
        self.ok("status", env={"RUNTHERE_TOKEN": token.strip()})
        # Piped into login.
        self.ok("login", stdin=token)
        self.ok("status")

        self.ok("revoke", "--all", home=self.worker_home)
        refused = self.cli("status")
        self.assertEqual(refused.returncode, 125)
        self.assertIn("revoked", refused.stderr)

    def test_detach_wait_and_results(self):
        self.pair()
        job = self.ok("run", "-d", "--", "sh", "-c",
                      "sleep 2; echo 42 > answer.txt; echo finished").strip()
        early = self.cli("wait", job, "--max-wait", "0.2")
        self.assertEqual(early.returncode, 75, early.stderr)
        done = self.cli("wait", job, "-o", "answer.txt", "--into", "got")
        self.assertEqual((done.returncode, done.stdout), (0, "finished\n"), done.stderr)
        self.assertEqual((self.project / "got" / "answer.txt").read_text(), "42\n")

    def test_run_stops_watching_after_max_wait(self):
        self.pair()
        result = self.cli("run", "--max-wait", "0.5", "-o", "a.txt", "-o", "b c", "--", "sleep", "30")
        self.assertEqual(result.returncode, 75, result.stderr)
        job = re.search(r"job (\w{12}) is still running", result.stderr)[1]
        self.assertIn(f"runthere wait {job} --max-wait 0.5 -o a.txt -o 'b c'\n", result.stderr)
        self.ok("cancel", job)
        self.assertEqual(self.cli("wait", job).returncode, 130)
        self.ok("rm", job)
        self.assertEqual(self.jobs(), [])

    def start_run(self, *command):
        """Start `runthere run` in the background and return it with the job ID."""
        process = subprocess.Popen(
            [sys.executable, "-m", "runthere", "run", "--", *command], cwd=self.project,
            env=environment(self.client_home), stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        self.addCleanup(process.stderr.close)
        for line in process.stderr:
            found = re.search(r"job (\w{12}) on", line)
            if found:
                return process, found[1]
        self.fail("the job was never submitted")

    def state(self, job_id: str) -> str:
        return next(j["state"] for j in self.jobs() if j["id"] == job_id)

    def test_ctrl_c_cancels_the_job(self):
        self.pair()
        process, job = self.start_run("sleep", "30")
        time.sleep(1)
        process.send_signal(signal.SIGINT)
        self.assertEqual(process.wait(30), 130)
        self.assertEqual(self.cli("wait", job).returncode, 130)
        self.assertEqual(self.state(job), "cancelled")

    def test_a_killed_client_leaves_the_job_running(self):
        self.pair()
        process, job = self.start_run("sh", "-c", "sleep 2; echo survived")
        process.kill()
        process.wait(30)
        done = self.cli("wait", job)
        self.assertEqual((done.returncode, done.stdout), (0, "survived\n"), done.stderr)

    def test_a_rerun_uploads_nothing_new(self):
        self.pair()
        (self.project / "data.txt").write_text("some data\n")
        for sent in ("1 of 1 files (1 KB sent)", "0 of 1 files (0 KB sent)"):
            result = self.cli("run", "--", "cat", "data.txt")
            self.assertEqual((result.returncode, result.stdout), (0, "some data\n"), result.stderr)
            self.assertIn(f"uploaded project/: {sent}", result.stderr)

    def test_the_same_run_attaches_unless_new(self):
        self.pair()
        first = self.ok("run", "-d", "--", "sleep", "30").strip()
        again = self.cli("run", "-d", "--", "sleep", "30")
        self.assertEqual(again.stdout.strip(), first, again.stderr)
        self.assertIn("Use --new", again.stderr)

        busy = self.cli("run", "--no-queue", "--", "true")
        self.assertEqual(busy.returncode, 125)
        self.assertIn("busy", busy.stderr)
        self.assertNotIn("uploaded", busy.stderr)

        second = self.ok("run", "-d", "--new", "--", "sleep", "30").strip()
        self.assertNotEqual(second, first)
        for job in (second, first):
            self.ok("cancel", job)

    def test_run_json_says_when_it_attached_to_an_existing_job(self):
        self.pair()
        first = json.loads(self.ok("run", "--json", "-d", "--", "sleep", "30"))
        second = json.loads(self.ok("run", "--json", "-d", "--", "sleep", "30"))
        self.assertFalse(first["data"]["attached"])
        self.assertTrue(second["data"]["attached"])
        self.assertEqual(first["job"]["id"], second["job"]["id"])
        self.ok("cancel", first["job"]["id"])

    def test_ctrl_c_leaves_a_job_it_only_attached_to(self):
        self.pair()
        job = self.ok("run", "-d", "--", "sleep", "30").strip()
        process, attached = self.start_run("sleep", "30")
        self.assertEqual(attached, job)
        time.sleep(1)
        process.send_signal(signal.SIGINT)
        self.assertEqual(process.wait(30), 130)
        self.assertIn(self.state(job), ("queued", "running"))
        self.ok("cancel", job)

    def test_long_output_tail_and_closed_pipe(self):
        self.pair()
        result = self.cli("run", "--", "sh", "-c", "seq 1 60000")
        self.assertEqual(result.stdout, "".join(f"{n}\n" for n in range(1, 60001)))
        job = self.jobs()[0]["id"]
        self.assertEqual(self.ok("logs", job, "--tail", "3"), "59998\n59999\n60000\n")
        self.assertEqual(self.ok("logs", job), result.stdout)

        reader = subprocess.Popen(
            [sys.executable, "-m", "runthere", "logs", job], cwd=self.project,
            env=environment(self.client_home), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        reader.stdout.read(10)
        reader.stdout.close()
        errors = reader.stderr.read()
        reader.stderr.close()
        self.assertEqual(reader.wait(30), 141, errors)
        self.assertNotIn(b"Traceback", errors)

    def test_runthere_problems_exit_125(self):
        for args in (["status"], ["run", "--", "true"], ["pair"], ["login"]):
            result = self.cli(*args)
            self.assertEqual(result.returncode, 125, f"{args}: {result.stderr}")
            self.assertNotIn("Traceback", result.stderr)


class SavedWorkerTests(unittest.TestCase):
    def test_a_second_machine_with_the_same_name_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            previous = os.environ.get("RUNTHERE_HOME")
            os.environ["RUNTHERE_HOME"] = temporary
            try:
                first = security.encode_token("10.0.0.1", 7722, "aa" * 32, "one")
                renewed = security.encode_token("10.0.0.9", 7722, "aa" * 32, "two")
                other = security.encode_token("10.0.0.2", 7722, "bb" * 32, "three")
                self.assertEqual(save_host("laptop", first), "laptop")
                self.assertEqual(save_host("laptop", renewed), "laptop")
                self.assertEqual(save_host("laptop", other), "laptop-2")
                self.assertEqual(load_hosts()["default"], "laptop")
                self.assertEqual(len(load_hosts()["hosts"]), 2)
            finally:
                if previous is None:
                    del os.environ["RUNTHERE_HOME"]
                else:
                    os.environ["RUNTHERE_HOME"] = previous


class HostListTests(unittest.TestCase):
    def test_a_long_name_stays_apart_from_its_address(self):
        name = "a" * 40
        config = {"default": name, "hosts": {name: {}}}
        out = io.StringIO()
        with mock.patch.object(cli, "load_hosts", return_value=config), \
                mock.patch.object(cli.reach, "saved", return_value=[("10.0.0.1", 7722)]), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["hosts"]), 0)
        self.assertEqual(out.getvalue(), f"* {name} 10.0.0.1:7722\n")


class MistypedCommandTests(unittest.TestCase):
    def refused(self, word):
        with mock.patch("sys.stderr"), self.assertRaises(cli.UsageExit) as caught:
            cli.parse([word])
        return str(caught.exception)

    def test_a_near_miss_names_the_command_that_was_meant(self):
        for word, meant in (("log", "logs"), ("job", "jobs"), ("statsu", "status")):
            with self.subTest(word=word):
                self.assertIn(f"Did you mean 'runthere {meant}'?", self.refused(word))

    def test_an_unrelated_word_gets_no_suggestion(self):
        err = self.refused("banana")
        self.assertIn("'banana' is not a runthere command.", err)
        self.assertNotIn("Did you mean", err)
        self.assertIn("runthere run -- PROGRAM ARGS", err)


class PullArgumentTests(unittest.TestCase):
    def test_paths_are_optional_with_changed_and_help_says_so(self):
        args = cli.parse(["pull", "job-id", "--changed"])
        self.assertEqual(args.paths, [])

        help_text = io.StringIO()
        with contextlib.redirect_stdout(help_text), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["pull", "--help"])
        self.assertIn("omit with --changed", help_text.getvalue())

    def test_pull_without_a_job_id_does_not_require_a_path(self):
        error_text = io.StringIO()
        with contextlib.redirect_stderr(error_text), self.assertRaises(cli.UsageExit) as caught:
            cli.parse(["pull"])
        message = str(caught.exception)
        self.assertIn("job_id", message)
        self.assertNotIn("path", message)


class HelpCommandTests(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "runthere", *args],
            capture_output=True, text=True, timeout=30,
        )

    def test_help_matches_dash_dash_help(self):
        self.assertEqual(self._run_cli("help").stdout, self._run_cli("--help").stdout)
        self.assertEqual(self._run_cli("help").returncode, 0)
        self.assertEqual(self._run_cli("help", "run").stdout, self._run_cli("run", "--help").stdout)
        self.assertEqual(self._run_cli("help", "run").returncode, 0)

    def test_help_rejects_unknown_command(self):
        result = self._run_cli("help", "nonsense")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not a runthere command", result.stderr)

    def test_run_dash_dash_help_still_runs_program_named_help(self):
        args = cli.parse(["run", "--", "help"])
        self.assertEqual(args.command_name, "run")
        self.assertEqual(args.command, ["--", "help"])


if __name__ == "__main__":
    unittest.main()
