"""`runthere run`, `wait`, `pull` and `jobs` as a person uses them to get results."""

import json
import os
import re
import shlex
import subprocess
import sys
import threading
import unittest
from unittest import mock

from helpers import free_port
from test_cli import environment
from workercase import WorkerCase

from runthere import cli, security
from runthere.server import WorkerServer


class ResultCommandCase(WorkerCase):
    def setUp(self):
        super().setUp()
        self.user_home = self.root / "user"
        self.user_home.mkdir()
        self.login("box", self.server)

    def login(self, name, server):
        secret = server.auth.issue(name)[1]
        token = security.encode_token("127.0.0.1", server.server_address[1], server.fingerprint,
                                      secret)
        self.ok("login", "--name", name, stdin=token)

    def cli(self, *args, stdin="", cwd=None, env=None):
        return subprocess.run(
            [sys.executable, "-m", "runthere", *args], cwd=cwd or self.project, input=stdin,
            env=environment(self.root / "home", HOME=str(self.user_home), **(env or {})),
            capture_output=True, text=True, timeout=60,
        )

    def ok(self, *args, **kwargs) -> str:
        result = self.cli(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def run_job(self, script, *options):
        """`runthere run` to the end; the result and the job ID."""
        result = self.cli("run", *options, "--", "sh", "-c", script)
        found = re.search(r"job ([0-9a-f]{12}) on", result.stderr)
        self.assertTrue(found, result.stderr)
        return result, found[1]


class JobOutputTests(ResultCommandCase):
    def test_status_starts_on_a_new_line_without_changing_stdout(self):
        result, job = self.run_job("printf 'no newline'")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "no newline")
        self.assertIn(f"\n\nrunthere: job {job} succeeded", result.stderr)

        waited = self.cli("wait", job)
        self.assertEqual(waited.stdout, "no newline")
        self.assertTrue(waited.stderr.startswith(f"\nrunthere: job {job} succeeded"), waited.stderr)

    def test_a_message_after_the_tail_starts_on_a_new_line(self):
        result = self.cli("run", "--tail", "5", "--", "sh", "-c", "echo x > made; printf 'no newline'")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "no newline")
        self.assertIn("succeeded\n\nrunthere: ", result.stderr)


class NamedOutputTests(ResultCommandCase):
    def test_named_folder_with_no_files_is_reported(self):
        result, job = self.run_job("mkdir -p outdir/sub; mkdir outdir2; : > outdir2/zero",
                                   "-o", "outdir", "-o", "outdir2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no files to download in:\n  outdir\n", result.stderr)
        self.assertFalse((self.project / "outdir").exists())
        self.assertEqual((self.project / "outdir2" / "zero").read_bytes(), b"")
        data = json.loads(self.ok("pull", job, "outdir", "outdir2", "--json"))["data"]
        self.assertEqual(data["no_files"], ["outdir"])


class ChangedTests(ResultCommandCase):
    def test_run_with_changed(self):
        (self.project / "code").write_text("old\n")
        result, _ = self.run_job("echo new > code; mkdir out; echo 1 > out/a", "--changed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.project / "code").read_text(), "new\n")
        self.assertEqual((self.project / "out" / "a").read_text(), "1\n")
        self.assertIn("downloaded 2 file(s)", result.stderr)

    def test_a_failed_job_writes_nothing_with_changed(self):
        result, job = self.run_job("echo partial > out; exit 3", "--changed")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertFalse((self.project / "out").exists())
        self.assertIn("out", result.stderr)
        self.assertIn("did not succeed", result.stderr)
        waited = self.cli("wait", job, "--changed")
        self.assertEqual(waited.returncode, 3, waited.stderr)
        self.assertEqual(self.cli("pull", job, "--changed").returncode, 125)
        self.assertFalse((self.project / "out").exists())
        # Naming the file still fetches it.
        self.ok("pull", job, "out")
        self.assertEqual((self.project / "out").read_text(), "partial\n")

    def test_home_and_root_are_refused(self):
        _, job = self.run_job("echo r > out")
        for command in (("pull", job, "--changed"), ("wait", job, "--changed")):
            for into in (str(self.user_home), "/"):
                result = self.cli(*command, "--into", into)
                self.assertEqual(result.returncode, 125, result.stderr)
                self.assertIn("home or root", result.stderr)
        self.assertEqual(list(self.user_home.iterdir()), [])

    def test_nothing_to_pull_is_a_usage_error(self):
        _, job = self.run_job("true")
        result = self.cli("pull", job)
        self.assertEqual(result.returncode, 125)
        self.assertIn("--changed", result.stderr)

    def test_the_run_says_what_was_left_on_the_worker(self):
        self.server.keep_days = 1
        result, job = self.run_job("echo r > out")
        self.assertIn(f"runthere pull {job} --changed", result.stderr)
        waited = self.cli("wait", job)
        self.assertEqual(waited.returncode, 0, waited.stderr)
        self.assertIn("after 1 day.", waited.stderr)
        self.assertFalse((self.project / "out").exists())
        result, _ = self.run_job("true")
        self.assertNotIn("--changed", result.stderr)
        self.assertNotIn("after 1 day.", result.stderr)


class ExitCodeTests(ResultCommandCase):
    def test_a_conflict_or_a_missing_output_fails_a_successful_job(self):
        (self.project / ".runthereignore").write_text("out\n")
        (self.project / "out").write_text("mine\n")
        result, job = self.run_job("echo theirs > out", "--changed")
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertEqual((self.project / "out").read_text(), "mine\n")
        self.assertIn(f"runthere pull {job} out --into ", result.stderr)

        self.suggested(result)
        self.assertEqual((self.root / f"project-{job}" / "out").read_text(), "theirs\n")

        result, _ = self.run_job("echo theirs2 > other", "-o", "no-such-file")
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertIn("no-such-file", result.stderr)

    def suggested(self, result):
        """Run the command the conflict message offers, exactly as printed."""
        command = re.search(r"somewhere else with: (runthere .*)", result.stderr)[1]
        self.ok(*shlex.split(command)[1:])

    def test_the_suggested_command_works_for_awkward_names(self):
        (self.project / ".runthereignore").write_text("-x\na b\n")
        for name in ("-x", "a b"):
            (self.project / name).write_text("mine\n")
        result, job = self.run_job("echo theirs > ./-x; echo theirs > 'a b'", "--changed")
        self.assertEqual(result.returncode, 125, result.stderr)
        self.suggested(result)
        for name in ("-x", "a b"):
            self.assertEqual((self.root / f"project-{job}" / name).read_text(), "theirs\n")

    def test_pull_takes_paths_before_or_after_options(self):
        _, job = self.run_job("echo a > a; echo b > b")
        self.ok("pull", job, "--into", "one", "a", "b")
        self.ok("pull", job, "a", "--into", "two", "b")
        for folder in ("one", "two"):
            self.assertEqual(sorted(p.name for p in (self.project / folder).iterdir()), ["a", "b"])
        unknown = self.cli("pull", job, "a", "--nonsense")
        self.assertEqual(unknown.returncode, 2, unknown.stderr)
        self.assertEqual(self.cli("jobs", job, "extra").returncode, 2)

    def test_a_failed_job_keeps_its_own_code(self):
        result, job = self.run_job("exit 3", "-o", "no-such-file")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn(f"job {job} failed (exit 3)", result.stderr)
        self.assertIn("no-such-file", result.stderr)
        self.assertNotIn("See what the job changed", result.stderr)  # it changed nothing

    def test_a_failed_job_that_changed_something_is_pointed_to(self):
        result, job = self.run_job("echo x > log; exit 3", "-o", "no-such-file")
        self.assertIn(f"See what the job changed: runthere jobs {job}", result.stderr)

    def test_version_control_cannot_be_named(self):
        result = self.cli("run", "-o", ".git/config", "--", "true")
        self.assertEqual(result.returncode, 125)
        self.assertIn(".git", result.stderr)
        self.assertNotIn("uploaded", result.stderr)


class JobRecordTests(ResultCommandCase):
    def test_wait_and_pull_go_back_to_the_project(self):
        sub = self.root / "other"
        sub.mkdir()
        result, job = self.run_job("echo r > out", "--dir", str(self.project))
        record = json.loads((self.root / "home" / "jobs" / f"box-{job}.json").read_text())
        self.assertEqual((record["root"], record["host"]), (str(self.project), "box"))
        self.ok("pull", job, "out", cwd=sub)
        self.assertEqual((self.project / "out").read_text(), "r\n")
        (self.project / "out").unlink()
        self.ok("wait", job, "--changed", cwd=sub)
        self.assertEqual((self.project / "out").read_text(), "r\n")
        self.assertEqual(list(sub.iterdir()), [])

    def test_without_a_record(self):
        _, job = self.run_job("echo r > out")
        (self.root / "home" / "jobs" / f"box-{job}.json").unlink()
        for command in (("pull", job, "--changed"), ("wait", job, "--changed")):
            result = self.cli(*command)
            self.assertEqual(result.returncode, 125)
            self.assertIn("--into", result.stderr)
        there = self.root / "there"
        there.mkdir()
        self.ok("pull", job, "out", cwd=there)
        self.assertEqual((there / "out").read_text(), "r\n")

    def hint(self, result) -> str:
        return re.search(r"Follow it with: (runthere wait .*)", result.stderr)[1]

    def test_attaching_from_another_copy_says_where_results_go(self):
        copy = self.root / "copy"
        copy.mkdir()
        first = self.cli("run", "-d", "--changed", "--", "sleep", "30")
        second = self.cli("run", "-d", "--changed", "--", "sleep", "30", cwd=copy)
        self.assertEqual(first.stdout, second.stdout, second.stderr)
        self.assertNotIn("--into", self.hint(first))
        self.assertIn(f"--changed --into {copy}", self.hint(second))
        self.ok("cancel", first.stdout.strip())

    def test_a_record_that_cannot_be_saved_leaves_into_in_the_hint(self):
        (self.root / "home" / "jobs").write_text("a file where the folder should be")
        result = self.cli("run", "-d", "--changed", "--", "true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"--changed --into {self.project}", self.hint(result))

    def test_rm_forgets_the_record(self):
        _, job = self.run_job("true")
        self.ok("rm", job)
        self.assertEqual(list((self.root / "home" / "jobs").iterdir()), [])

    def test_jobs_with_an_id_shows_what_changed(self):
        (self.project / "gone").write_text("x")
        _, job = self.run_job("echo r > out; rm gone")
        text = self.ok("jobs", job)
        for expected in (job, "succeeded", "added     out", "deleted   gone"):
            self.assertIn(expected, text)
        shown = json.loads(self.ok("jobs", job, "--json"))
        self.assertEqual(shown["job"]["id"], job)
        self.assertEqual([f["path"] for f in shown["data"]["files"]], ["out"])
        self.assertEqual(shown["data"]["deleted"], ["gone"])
        self.assertEqual(self.cli("jobs", "nonsense").returncode, 125)


class SeveralWorkerTests(ResultCommandCase):
    def setUp(self):
        super().setUp()
        (self.root / "server2").mkdir()
        self.second = WorkerServer(("127.0.0.1", 0), self.root / "server2", max_upload_mb=8)
        threading.Thread(target=self.second.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.second.server_close)
        self.addCleanup(self.second.shutdown)
        self.login("gpu", self.second)

    def test_a_job_id_finds_its_worker(self):
        result = self.cli("run", "--host", "gpu", "--max-wait", "0.5", "--", "sleep", "30")
        job = re.search(r"job (\w{12}) is still running", result.stderr)[1]
        self.assertIn(f"runthere wait {job} --host gpu --max-wait 0.5\n", result.stderr)
        # No --host: the record says which machine, though "box" is the default.
        self.assertIn(job, self.ok("jobs", job))
        self.ok("logs", job)
        self.ok("cancel", job)
        self.assertEqual(self.cli("wait", job).returncode, 130)
        self.ok("rm", job)

    def test_an_unknown_job_names_the_other_workers(self):
        for command in ("wait", "logs", "cancel", "rm", "jobs"):
            result = self.cli(command, "0" * 12)
            self.assertEqual(result.returncode, 125, result.stderr)
            self.assertIn("--host", result.stderr, command)
            self.assertIn("gpu", result.stderr, command)

    def test_a_job_of_a_forgotten_worker_names_that_worker(self):
        _, job = self.run_job("true", "--host", "gpu")
        self.ok("forget", "gpu")
        for command, *options in (["wait"], ["logs"], ["pull", "--changed"], ["cancel"], ["rm"],
                                  ["jobs"]):
            result = self.cli(command, job, *options)
            self.assertEqual(result.returncode, 125, result.stderr)
            self.assertIn("was sent to 'gpu', which is no longer saved", result.stderr, command)
            self.assertIn("Pair with that worker again", result.stderr, command)
        self.login("renamed", self.second)
        self.assertIn("--host NAME (renamed)", self.cli("wait", job).stderr)
        # A worker the user names is the one to ask, whatever the record says.
        self.assertNotIn("was sent to", self.cli("wait", job, "--host", "box").stderr)

    def test_with_a_token_in_the_environment_every_saved_worker_is_a_choice(self):
        _, job = self.run_job("true", "--host", "gpu")
        self.ok("forget", "gpu")
        self.login("renamed", self.second)
        self.ok("use", "renamed")
        token = security.encode_token("127.0.0.1", self.server.server_address[1],
                                      self.server.fingerprint, self.server.auth.issue("env")[1])
        said = self.cli("wait", job, env={"RUNTHERE_TOKEN": token}).stderr
        self.assertIn("renamed", said)

    def test_jobs_lists_every_worker(self):
        _, first = self.run_job("true")
        _, second = self.run_job("true", "--host", "gpu")
        port = free_port()  # nobody listens there
        token = security.encode_token("127.0.0.1", port, "00" * 32, "secret")
        hosts = self.root / "home" / "hosts.json"
        config = json.loads(hosts.read_text())
        config["hosts"]["asleep"] = {"token": token}
        hosts.write_text(json.dumps(config))

        result = self.cli("jobs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, rf"box +{first}")
        self.assertRegex(result.stdout, rf"gpu +{second}")
        self.assertIn("asleep", result.stderr)
        payload = json.loads(self.ok("jobs", "--json"))["data"]
        listed = payload["jobs"]
        self.assertEqual({(j["worker"], j["id"]) for j in listed},
                         {("box", first), ("gpu", second)})
        skipped = payload["skipped_workers"]
        self.assertEqual([w["name"] for w in skipped], ["asleep"])
        self.assertTrue(skipped[0]["error"])
        only = self.ok("jobs", "--host", "gpu")
        self.assertIn(second, only)
        self.assertNotIn(first, only)

    def test_jobs_filters_before_limiting_across_workers(self):
        _, first = self.run_job("true", "--host", "box")
        _, second = self.run_job("false", "--host", "gpu")
        elsewhere = self.root / "other-project"
        elsewhere.mkdir()
        self.ok("run", "--host", "box", "--", "true", cwd=elsewhere)
        filters = ("--here", "--state", "failed", "--state", "succeeded", "-n", "1")
        rows = self.ok("jobs", *filters).splitlines()[1:]
        self.assertEqual([row.split()[:2] for row in rows], [["gpu", second]])
        data = json.loads(self.ok("jobs", *filters, "--json"))["data"]
        self.assertEqual(data["jobs_total"], 2)
        self.assertEqual([j["id"] for j in data["jobs"]], [second])
        self.assertEqual(data["jobs"][0]["project"], str(self.project.resolve()))
        self.assertIn(first, self.ok("jobs", "--here", "--host", "box"))
        for args in (("-n", "0"), ("--state", "unknown"), (first, "--here")):
            self.assertEqual(self.cli("jobs", *args).returncode, 2)

    def test_jobs_lists_aliases_once_under_the_default_name(self):
        # Duplicates would fill the 20 places in JSON and hide some real jobs.
        ids = [self.run_job(f"echo {n}")[1] for n in range(11)]
        config = json.loads((self.root / "home" / "hosts.json").read_text())
        self.ok("login", "--name", "alias", stdin=config["hosts"]["box"]["token"])
        self.ok("use", "alias")
        # Another token for the very same worker has its own jobs.
        self.login("other", self.server)
        _, other = self.run_job("true", "--host", "other")
        expected = [("alias", job) for job in ids] + [("other", other)]

        with self.subTest(output="table"):
            rows = self.ok("jobs").splitlines()[1:]
            self.assertEqual([tuple(row.split()[:2]) for row in rows], expected)
        with self.subTest(output="json"):
            payload = json.loads(self.ok("jobs", "--json"))["data"]
            self.assertEqual(payload["jobs_total"], len(expected))
            self.assertEqual([(j["worker"], j["id"]) for j in payload["jobs"]], expected)

    def test_jobs_keeps_same_job_id_on_different_workers(self):
        _, first = self.run_job("echo first")
        # Deliberately make the second worker generate the same ID as the first.
        with mock.patch("runthere.jobs.secrets") as generator:
            generator.token_hex.return_value = first
            _, second = self.run_job("echo second", "--host", "gpu")
        self.assertEqual(first, second)
        self.assertNotEqual(self.server.fingerprint, self.second.fingerprint)

        rows = self.ok("jobs").splitlines()[1:]
        self.assertEqual([tuple(row.split()[:2]) for row in rows],
                         [("box", first), ("gpu", second)])
        payload = json.loads(self.ok("jobs", "--json"))["data"]
        self.assertEqual(payload["jobs_total"], 2)
        self.assertEqual([(j["worker"], j["id"]) for j in payload["jobs"]],
                         [("box", first), ("gpu", second)])

    def test_jobs_exits_125_when_no_worker_answers(self):
        port = free_port()  # nobody listens there
        token = security.encode_token("127.0.0.1", port, "00" * 32, "secret")
        (self.root / "home" / "hosts.json").unlink()  # leave only the one that is asleep
        with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")}):
            cli.save_host("asleep", token)  # `login` would refuse a worker that is not there

        plain = self.cli("jobs")
        self.assertEqual(plain.returncode, 125, plain.stderr)
        self.assertIn("asleep", plain.stderr)

        as_json = self.cli("jobs", "--json")
        self.assertEqual(as_json.returncode, 125, as_json.stderr)
        reply = json.loads(as_json.stdout)
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["exit_code"], 125)


if __name__ == "__main__":
    unittest.main()
