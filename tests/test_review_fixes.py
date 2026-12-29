"""One test for each problem a code review found. Loopback only."""

import argparse
import contextlib
import io
import json
import os
import re
import shlex
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import test_windows as windows
from commandcase import JsonCase, ResultCommandCase
from helpers import free_port
from workercase import WorkerCase

from runthere import (RunthereError, cli, download, hosts, portable, records, remote, report,
                      security, system, workspace)
from runthere.jobs import FINISHED
from runthere.server import WorkerServer


def second_server(case) -> WorkerServer:
    """Another machine, with a certificate of its own."""
    (case.root / "server2").mkdir()
    server = WorkerServer(("127.0.0.1", 0), case.root / "server2", max_upload_mb=8)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    case.addCleanup(server.server_close)
    case.addCleanup(server.shutdown)
    return server


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class QueueTests(WorkerCase):
    def settle(self, job_id: str, states=FINISHED) -> dict:
        """The worker's own record, which a revoked token can no longer ask for."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.server.jobs.jobs[job_id]
            if job["state"] in states:
                return job
            time.sleep(0.05)
        self.fail(f"job stayed {job['state']}")

    def test_a_program_name_that_is_not_utf8_fails_and_the_queue_goes_on(self):
        worker = self.worker()
        bad = worker.submit(self.project, ["\udcff"]).job
        job = self.settle(bad["id"])
        self.assertEqual((job["state"], job["exit_code"]), ("failed", 127))
        fine = worker.submit(self.project, ["true"]).job
        self.assertEqual(self.settle(fine["id"])["state"], "succeeded")

    def test_a_queued_job_of_a_revoked_token_is_cancelled_at_once(self):
        first, second = self.worker(), self.worker()
        running = first.submit(self.project, ["sleep", "30"]).job
        self.settle(running["id"], {"running"})
        queued = second.submit(self.project, ["true"]).job
        self.server.auth.revoke(self.server.jobs.jobs[queued["id"]]["token_id"])
        self.assertEqual(self.settle(queued["id"])["state"], "cancelled")
        self.assertEqual(self.server.jobs.jobs[running["id"]]["state"], "running")
        first.cancel(running["id"])
        self.settle(running["id"])

    @unittest.skipUnless(workspace.supported(), "the worker needs Linux or macOS")
    def test_a_failed_preparation_gives_the_earlier_job_its_folder_back(self):
        worker = self.worker()
        first = worker.submit(self.project, ["sh", "-c", "echo 1 > built"],
                              keep_workspace=True).job
        self.settle(first["id"])
        with mock.patch.object(workspace, "_merge", side_effect=OSError("disk full")):
            second = worker.submit(self.project, ["true"], keep_workspace=True).job
            self.assertEqual(self.settle(second["id"])["state"], "failed")
        self.assertTrue((self.work(first["id"]) / "built").is_file())
        third = worker.submit(self.project, ["cat", "built"], keep_workspace=True).job
        self.assertEqual(self.settle(third["id"])["state"], "succeeded")


class ProgramTests(unittest.TestCase):
    """On Windows `shutil.which` looks in the current folder first."""

    def test_ssh_and_tailscale_are_looked_for_by_the_careful_finder(self):
        with mock.patch.object(portable, "find_program", return_value=None), \
                mock.patch("shutil.which", return_value="./planted"), \
                mock.patch("subprocess.run") as ran:
            with self.assertRaisesRegex(RunthereError, "no `ssh`"):
                remote.Ssh("me@box")
            system.local_addresses()
        ran.assert_not_called()

    def test_the_serve_to_start_by_hand_keeps_docker(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            remote._later(argparse.Namespace(target="me@box", docker="python:3"))
        self.assertIn("runthere serve --docker python:3", said.getvalue())


@unittest.skipIf(os.name == "nt", "Windows name matching takes precedence over the simulated macOS platform")
class MacNameTests(unittest.TestCase):
    def test_a_name_in_other_capitals_or_accent_form_was_uploaded(self):
        for sent, named in (("Data.txt", "data.txt"), ("caf\u00e9", "cafe\u0301")):
            with self.subTest(named=named), mock.patch.object(sys, "platform", "darwin"):
                case = windows.DownloadTests("fetch")
                case.setUp()
                try:
                    (case.out / named).write_bytes(b"mine")
                    time.sleep(0.2)
                    found = download.download(
                        windows.FakeWorker({named: b"new"}), "0" * 12, case.out, paths=[named],
                        submitted=time.time(), uploaded={sent: windows.digest_of(b"mine")})
                    self.assertEqual(found.conflicts, [(named, "changed here too")])
                finally:
                    case.doCleanups()


class SuggestionTests(unittest.TestCase):
    def test_the_same_run_again_keeps_workspace_and_tail(self):
        args = argparse.Namespace(json=True, max_wait=5, dir=".", env=[], timeout=None,
                                  no_queue=False, detach=False, workspace=True, tail=7,
                                  output=[], changed=False, command=["--", "true"],
                                  env_file=None)
        words = shlex.split(report._run_command(args, None))
        self.assertIn("--workspace", words)
        self.assertEqual(words[words.index("--tail") + 1], "7")

    def test_an_interrupted_run_keeps_its_absolute_env_file_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "project vars.env")
            args = argparse.Namespace(json=True, max_wait=5, dir=".", env=[], timeout=None,
                                      no_queue=False, detach=False, workspace=False, tail=None,
                                      output=[], changed=False, command=["--", "true"],
                                      env_file=path)
            suggestion = report._run_command(args, None)
            words = shlex.split(suggestion)
            suggested_path = words[words.index("--env-file") + 1]
            self.assertTrue(os.path.isabs(suggested_path))
            self.assertEqual(os.path.normcase(os.path.realpath(suggested_path)),
                             os.path.normcase(os.path.realpath(path)))


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class ExitSeventyFiveTests(JsonCase):
    def test_a_job_that_exits_75_is_not_waited_for_again(self):
        reply = self.json("run", "--json", "--", "sh", "-c", "exit 75")
        self.assertEqual((reply["exit_code"], reply["state"]), (75, "failed"))
        self.assertIsNone(reply["next"])


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class CommandTests(ResultCommandCase):
    def test_after_a_failed_job_the_download_suggested_names_files(self):
        result, job = self.run_job("echo 1 > made; exit 3")
        self.assertIn(f"runthere pull {job} PATH", result.stderr)
        self.assertNotIn("--changed", result.stderr)

    def test_following_logs_starts_at_the_tail_asked_for(self):
        _, job = self.run_job("echo one; echo two; echo three")
        self.assertEqual(self.ok("logs", job, "-f", "--tail", "2"), "two\nthree\n")

@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class ReplacedWorkerTests(WorkerCase):
    def pair_as_box(self, server) -> str:
        said = io.StringIO()
        words = ["pair", "--ip", "127.0.0.1", "--port", str(server.server_address[1]),
                 "--code", server.auth.create_code(), "--name", "box"]
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            self.assertEqual(cli.main(words), 0, said.getvalue())
        return said.getvalue()

    def test_a_name_saved_with_another_certificate_is_said(self):
        other = second_server(self)
        first = self.pair_as_box(self.server)
        self.assertNotIn("revoke", first)
        token_id = re.search(r"Paired\. Token (\w+):", first)[1]
        second = self.pair_as_box(other)
        # It may as well be the same machine after `worker reset`, so neither is claimed.
        for expected in ("'box' was saved with another certificate",
                         f"127.0.0.1:{self.server.server_address[1]}",
                         "If that was a different machine", "stays valid",
                         f"`runthere revoke {token_id}`",
                         "After `runthere worker reset` there is nothing to revoke"):
            self.assertIn(expected, second)
        self.assertNotIn("rt_", second)
        self.assertNotIn("revoke", self.pair_as_box(other))  # the same machine again

    def pair_again(self, server) -> str:
        """As the certificate error leads to: `pair` with what `serve` shows, and no name."""
        said = io.StringIO()
        words = ["pair", "--ip", "127.0.0.1", "--port", str(server.server_address[1]),
                 "--code", server.auth.create_code()]
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            self.assertEqual(cli.main(words), 0, said.getvalue())
        return said.getvalue()

    def reset(self) -> None:
        """What a client sees after `worker reset`: another certificate at the same address."""
        with hosts.changing_hosts() as config:
            entry = config["hosts"]["box"]
            details = security.decode_token(entry["token"])
            entry["token"] = security.encode_token(details["host"], details["port"], "00" * 32,
                                                   details["secret"])

    def test_the_certificate_error_names_the_worker_and_the_command(self):
        self.pair_as_box(self.server)
        self.reset()
        config = hosts.load_hosts()
        with self.assertRaisesRegex(RunthereError, "certificate does not match") as caught:
            cli.saved_worker(config, "box").status()
        message = str(caught.exception)
        self.assertEqual(caught.exception.kind, "certificate")
        self.assertIn("Find out which before pairing again", message)
        self.assertIn("To pair the saved worker 'box' again after that: "
                      "`runthere pair --name box`", message)

    def test_a_pairing_next_to_a_dead_entry_says_how_to_replace_it(self):
        self.pair_as_box(self.server)
        self.reset()
        said = self.pair_again(self.server)
        name = next(name for name in hosts.load_hosts()["hosts"] if name != "box")
        self.assertIn("'box' is saved at this address with another certificate", said)
        self.assertIn(f"`runthere use {name}`, then `runthere forget box`", said)
        self.assertIn(f"runthere run --host {name} -- uname -n", said)
        self.assertEqual(hosts.load_hosts()["default"], "box")  # never replaced unasked
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["use", name]), 0)
            self.assertEqual(cli.main(["forget", "box"]), 0)
        config = hosts.load_hosts()
        self.assertEqual((list(config["hosts"]), config["default"]), ([name], name))
        cli.saved_worker(config, name).status()

    def test_a_worker_at_another_address_is_not_called_left_behind(self):
        self.pair_as_box(self.server)
        said = self.pair_again(second_server(self))
        self.assertNotIn("saved at this address", said)

    def test_without_the_token_id_the_command_that_lists_them_is_named(self):
        old = security.encode_token("10.0.0.1", 7722, "aa" * 32, "old-secret")
        new = security.encode_token("10.0.0.2", 7722, "bb" * 32, "new-secret")
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            cli.save_host("box", old, replace=True)
            self.assertEqual(said.getvalue(), "")
            cli.save_host("box", new, replace=True)
        for expected in ("10.0.0.1:7722", "`runthere tokens`", "`runthere revoke <ID>`"):
            self.assertIn(expected, said.getvalue())
        for secret in (old, new, "old-secret", "new-secret"):
            self.assertNotIn(secret, said.getvalue())


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class WhichWorkerTests(JsonCase):
    def test_with_one_worker_the_line_is_as_it_was_and_json_names_it(self):
        result = self.cli("run", "--", "true")
        self.assertRegex(result.stderr,
                         r"(?m)^runthere: job [0-9a-f]{12} on 127\.0\.0\.1: true$")
        done = self.json("run", "--json", "--", "true")
        sent = self.json("run", "--detach", "--json", "--", "true")
        waited = self.json("wait", sent["job"]["id"], "--json")
        self.assertEqual([r["job"]["worker"] for r in (done, sent, waited)], ["box"] * 3)

    def test_a_worker_from_the_environment_that_is_not_saved_has_no_name(self):
        other = second_server(self)
        token = security.encode_token("127.0.0.1", other.server_address[1], other.fingerprint,
                                      other.auth.issue("env")[1])
        done = self.json("run", "--json", "--", "true", env={"RUNTHERE_TOKEN": token})
        self.assertIsNone(done["job"]["worker"])

    def test_with_several_workers_each_job_says_which(self):
        self.login("gpu", second_server(self))
        for options, name in (([], "box"), (["--host", "gpu"], "gpu")):
            result = self.cli("run", *options, "--", "true")
            self.assertRegex(result.stderr, rf"(?m)^runthere: job [0-9a-f]{{12}} on {name} "
                                            r"\(127\.0\.0\.1\): true$")
            done = self.json("run", "--json", *options, "--", "true")
            sent = self.json("run", "-d", "--json", *options, "--", "true")
            waited = self.json("wait", sent["job"]["id"], "--json")  # found by its record
            self.assertEqual([r["job"]["worker"] for r in (done, sent, waited)], [name] * 3)

    def wait_while(self, change: tuple, *words: str) -> dict:
        """`wait --json`, with the saved workers changed while it is waiting."""
        real = cli.await_job

        def meanwhile(*args, **kwargs):
            self.ok(*change)
            return real(*args, **kwargs)

        out = io.StringIO()
        with mock.patch.object(cli, "await_job", meanwhile), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(io.StringIO()):
            cli.main(["wait", *words, "--json"])
        return json.loads(out.getvalue())

    def test_a_worker_forgotten_during_a_wait_still_gives_its_results(self):
        self.login("gpu", second_server(self))
        sent = self.json("run", "-d", "--json", "--host", "gpu", "--", "sh", "-c", "echo 1 > out")
        reply = self.wait_while(("forget", "gpu"), sent["job"]["id"], "--host", "gpu", "-o", "out")
        self.assertEqual((reply["exit_code"], reply["downloaded"]), (0, ["out"]), reply["error"])
        self.assertEqual(reply["job"]["worker"], "gpu")

    def test_the_default_changed_during_a_wait_does_not_rename_the_worker(self):
        self.login("gpu", second_server(self))
        job = self.json("run", "-d", "--json", "--", "true")["job"]["id"]
        records.forget(job)  # as for a job sent from another computer
        self.assertEqual(self.wait_while(("use", "gpu"), job)["job"]["worker"], "box")


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class AddressOverrideTests(ResultCommandCase):
    SAID = "The saved address was replaced by RUNTHERE_ADDRESS."

    def test_an_error_at_the_overriding_address_names_the_variable(self):
        other = second_server(self)
        closed = f"127.0.0.1:{free_port()}"
        for address, problem in ((closed, "cannot reach"),
                                 (f"127.0.0.1:{other.server_address[1]}", "certificate")):
            result = self.cli("run", "--", "true", env={"RUNTHERE_ADDRESS": address})
            self.assertEqual(result.returncode, 125, result.stderr)
            self.assertIn(problem, result.stderr)
            self.assertIn(self.SAID, result.stderr)
        self.login("gpu", other)
        result = self.cli("check", env={"RUNTHERE_ADDRESS": closed})
        self.assertRegex(result.stdout, r"box +unreachable: .*" + re.escape(self.SAID))
        self.assertEqual(result.stdout.count("RUNTHERE_ADDRESS"), 1)  # not for `gpu`


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class OverviewLimitTests(ResultCommandCase):
    def test_an_overview_has_the_limits_of_each_worker(self):
        self.login("gpu", second_server(self))
        workers = json.loads(self.ok("check", "--json"))["data"]["workers"]
        there = json.loads(self.ok("check", "--host", "gpu", "--json"))["data"]["there"]
        self.assertEqual([w.get("limits") for w in workers], [there["limits"]] * 2)


class VisibleValueTests(unittest.TestCase):
    def said(self, item: str) -> str:
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            cli.parse_env([item])
        return errors.getvalue()

    def test_a_url_with_a_password_and_a_pat_are_pointed_out(self):
        for item in ("DATABASE_URL=postgres://user:hunter2@db/app",
                     "CACHE=redis://:hunter2@cache:6379/0",
                     "PIP_INDEX_URL=https://me:hunter2@pypi.example/simple",
                     "GH_PAT=hunter2", "PAT=hunter2", "azure_pat_ci=hunter2"):
            with self.subTest(item=item):
                said = self.said(item)
                self.assertIn("visible to other users", said)
                self.assertNotIn("hunter2", said)
        for item in ("PATH=/usr/bin", "PYTHONPATH=src", "PATTERN=a", "COMPAT=1",
                     "URL=https://example.org:8080/a@b", "URL=ssh://git@example.org/x",
                     "URL=http://[::1]:80/", "TO=a:b@example.org"):
            with self.subTest(item=item):
                self.assertEqual(self.said(item), "")

    def test_a_long_value_does_not_hold_up_the_command(self):
        started = time.monotonic()
        self.assertEqual(self.said("DATA=" + "a" * 100_000), "")
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()
