"""Fixes in the client, the listing of results and `setup`."""

import contextlib
import io
import json
import os
import subprocess
import sys
import types
import unittest
from unittest import mock

from helpers import free_port
from test_cli import environment
from test_next import JsonCase
from test_results_cli import ResultCommandCase
from workercase import WorkerCase

from runthere import RunthereError, cli, portable, remote


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class TailTests(ResultCommandCase):
    """--tail N gives the last N lines however long they are."""

    def test_tail_reads_further_back_than_one_chunk(self):
        lines = [f"{n:031d}\n" for n in range(1, 6001)]  # 32 bytes each, 192 KB in all
        _, job = self.run_job("awk 'BEGIN { for (i = 1; i <= 6000; i++) printf \"%031d\\n\", i }'")
        for wanted in (5000, 6000, 7000):
            out = self.ok("logs", job, "--tail", str(wanted))
            self.assertEqual(out, "".join(lines[-wanted:]), wanted)
        self.assertEqual(self.ok("wait", job, "--tail", "3000"), "".join(lines[-3000:]))
        self.assertEqual(self.ok("logs", job, "--tail", "1"), lines[-1])
        self.assertEqual(self.ok("logs", job, "--tail", "0"), "")

    def test_tail_counts_progress_redraws_as_one_line(self):
        # The earlier messages are outside the last log chunk.
        _, job = self.run_job("printf 'discard\\r\\nfirst\\r\\nsecond\\r\\n'; "
                              "awk 'BEGIN { for (i = 1; i <= 2000; i++) printf \"\\r%063d\", i }'; "
                              "printf '\\r\\n'")
        for command in ("logs", "wait"):
            with self.subTest(command=command):
                out = self.ok(command, job, "--tail", "3")
                # The subprocess in ok() translates CRs and CRLFs to newlines.
                rows = out.splitlines()
                self.assertEqual(rows[:3], ["first", "second", ""])
                self.assertEqual(rows[3:], [f"{i:063d}" for i in range(1, 2001)])

    def test_tail_does_not_read_back_through_the_whole_of_a_huge_output(self):
        _, job = self.run_job("head -c 6000000 /dev/zero | tr '\\0' .")
        result = self.cli("wait", job)
        self.assertEqual(result.stdout, "." * cli.TAIL_REACH)
        self.assertIn(f"`runthere logs {job}` prints all of it", result.stderr)
        self.assertEqual(len(self.ok("logs", job)), 6_000_000)

    def test_tail_stops_reading_back_when_the_time_is_up(self):
        worker = types.SimpleNamespace(out_of_time=lambda: True)  # and nothing to read from
        with contextlib.redirect_stderr(io.StringIO()) as said:
            found = cli.reaching_back(worker, "0" * 12, b"end", 1000, 40)
        self.assertEqual(found, b"end")
        self.assertIn("only the last", said.getvalue())

    def test_json_tail_does_not_start_in_the_middle_of_a_line(self):
        # 100 bytes a line: the last 64 KB begin inside one of them
        _, job = self.run_job("awk 'BEGIN { for (i = 1; i <= 1000; i++) printf \"%099d\\n\", i }'")
        reply = json.loads(self.ok("logs", job, "--json", "--tail", "900"))
        found = reply["output_tail"].splitlines()
        self.assertEqual({len(line) for line in found}, {99}, found[0])
        self.assertEqual(int(found[-1]), 1000)
        self.assertEqual(len(found), 655)

    def test_json_tail_keeps_a_single_line_longer_than_a_chunk(self):
        _, job = self.run_job("awk 'BEGIN { for (i = 1; i <= 7000; i++) printf \"0123456789\" }'")
        reply = json.loads(self.ok("logs", job, "--json", "--tail", "900"))
        self.assertGreater(len(reply["output_tail"]), 60_000)

    def test_json_tail_keeps_the_last_drawing_of_a_long_progress_line(self):
        # One line of 128 KB, redrawn with \r, and one more after it
        _, job = self.run_job("awk 'BEGIN { for (i = 1; i <= 2000; i++) printf \"\\r%063d\", i }'; "
                              "printf '\\nsaved\\n'")
        reply = json.loads(self.ok("logs", job, "--json"))
        self.assertEqual(reply["output_tail"], f"{2000:063d}\nsaved\n")

@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class CertificateTests(WorkerCase):
    def test_a_reset_is_named_as_a_cause(self):
        worker = self.worker()
        worker.fingerprint = "0" * 64
        with self.assertRaisesRegex(RunthereError, "certificate does not match") as caught:
            worker.status()
        self.assertIn("`runthere worker reset` (then pair again)", str(caught.exception))
        self.assertIn("Find out which before pairing again", str(caught.exception))


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class LeftOutTests(JsonCase):
    def test_links_beyond_the_first_five_are_counted(self):
        for n in range(1, 10):
            os.symlink("nowhere", self.project / f"l{n}")
        result = self.cli("run", "--", "true")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not uploaded (links or special files): l1, l2, l3, l4, l5, and 4 more",
                      result.stderr)

    def test_a_bad_address_in_the_environment_is_a_usage_error(self):
        for address in ("nonsense", "host:abc", "127.0.0.1:", "127.0.0.1:0", "127.0.0.1:99999",
                        "127.0.0.1:" + "9" * 5000):
            reply = self.json("jobs", "--json", env={"RUNTHERE_ADDRESS": address})
            self.assertEqual(reply["error"]["type"], "usage", address[:30])
            self.assertIn("host:port", reply["error"]["message"], address[:30])

    def test_a_skills_folder_that_is_a_file_is_a_usage_error(self):
        (self.project / "plain").write_text("")
        (self.project / "skills").mkdir()
        (self.project / "skills" / "runthere").write_text("")
        for folder in ("plain", "skills"):
            reply = self.json("agent", "install", "--json", "--dir", folder)
            self.assertEqual(reply["error"]["type"], "usage", reply)
            self.assertIn("is not a folder", reply["error"]["message"])


@unittest.skipIf(os.name == "nt", "a closed pipe is reported differently there")
class ClosedStderrTests(JsonCase):
    def closed_stderr(self, *args) -> int:
        """The exit code with nobody reading stderr."""
        read, write = os.pipe()
        os.close(read)
        try:
            return subprocess.run(
                [sys.executable, "-m", "runthere", *args], cwd=self.project,
                env=environment(self.root / "home", HOME=str(self.user_home)),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=write, timeout=60,
            ).returncode
        finally:
            os.close(write)

    def test_a_closed_stderr_exits_as_a_closed_stdout_does(self):
        for command in (("run", "--", "true"), ("run", "--json", "--", "true"),
                        ("jobs", "000000000000")):
            self.assertEqual(self.closed_stderr(*command), 141, command)


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class OutputEncodingTests(JsonCase):
    def test_a_character_the_output_cannot_encode_does_not_fail_jobs(self):
        self.ok("run", "--", "true", "\u4e2d")
        job = json.loads(self.ok("jobs", "--json"))["data"]["jobs"][0]["id"]
        for encoding in ("ascii", "latin-1"):
            for command in (("jobs",), ("jobs", job)):
                result = self.cli(*command, env={"PYTHONIOENCODING": encoding})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("true", result.stdout)


class NoAccountTests(WorkerCase):
    """A user ID with no passwd entry, as in some containers, and no USER set."""

    def run_without_a_name(self, *argv) -> str:
        said = io.StringIO()
        with mock.patch("getpass.getuser", side_effect=KeyError("getpwuid(): uid not found")), \
                contextlib.redirect_stderr(said):
            self.assertEqual(cli.main(list(argv)), 0, said.getvalue())
        return said.getvalue()

    @unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
    def test_pair_serve_and_forget(self):
        code = self.server.auth.create_code()
        self.run_without_a_name("pair", "--ip", "127.0.0.1",
                                "--port", str(self.server.server_address[1]),
                                "--code", code, "--name", "box")
        said = self.run_without_a_name("forget", "box")
        self.assertIn(f"{os.getuid()}@", said)
        with mock.patch("runthere.server.WorkerServer.serve_forever"), \
                mock.patch("signal.signal"):
            said = self.run_without_a_name("serve", "--port", str(free_port()), "--bind", "127.0.0.1",
                                           "--no-code", "--no-keep-awake")
        self.assertIn(f"jobs run as {os.getuid()}", said)

    def test_the_other_ways_of_not_knowing(self):
        for error in (KeyError, OSError, ImportError):
            with mock.patch("getpass.getuser", side_effect=error):
                self.assertTrue(portable.user_name())


class SetupSourceTests(unittest.TestCase):
    """What `setup` installs on the other machine."""

    def command(self, has: set, source=None) -> list:
        args = types.SimpleNamespace(source=source, target="user@host")
        return remote._install_command({"has": has}, args)

    def test_the_release_on_pypi_without_a_pinned_version(self):
        for has in ({"uv"}, {"uv", "git"}):
            self.assertEqual(self.command(has), ["uv", "tool", "install", "runthere"])
        for has in ({"pipx"}, {"pipx", "git"}):
            self.assertEqual(self.command(has), ["pipx", "install", "runthere"])
        main = "git+https://github.com/ApoorvSaxena0109/runthere"
        self.assertEqual(self.command({"uv"}, main), ["uv", "tool", "install", main])


class HelpTests(unittest.TestCase):
    def test_pull_changed_says_it_needs_a_job_that_succeeded(self):
        commands = cli.build_parser().commands
        said = " ".join(commands["pull"].format_help().split())
        self.assertIn("added or modified, if it succeeded", said)


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class NotWrittenTests(JsonCase):
    def test_a_file_that_could_not_be_written_is_not_said_to_differ(self):
        _, job = self.run_job("mkdir dist; echo r > dist/out")
        (self.project / "plain").write_text("a file, not a folder\n")
        command = ("pull", job, "dist", "--into", "plain/sub")
        reply = self.json(*command, "--json")
        self.assertEqual(reply["error"], {
            "type": "conflict",
            "message": "1 file(s) were not written; see conflicts[].reason"})
        self.assertTrue(reply["conflicts"][0]["reason"])
        said = self.cli(*command).stderr
        self.assertIn("runthere: NOT written:\n  dist/out: ", said)
        self.assertNotIn("differ", said)


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
@unittest.skipIf(getattr(os, "getuid", lambda: 1)() == 0, "root can read anything")
class UnlistedTests(JsonCase):
    """What the worker cannot list is mentioned, though the job's outcome is its own."""

    SCRIPT = "mkdir out closed; echo ok > out/good; echo r > closed/result; chmod 000 closed"
    NOTE = "1 item(s) could not be listed"

    def tearDown(self):
        for folder in (self.root / "server").rglob("closed"):
            os.chmod(folder, 0o755)

    def test_after_run_wait_pull_and_in_jobs(self):
        result, job = self.run_job(self.SCRIPT, "--changed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.NOTE, result.stderr)
        for command in (("wait", job), ("wait", job, "--changed"), ("pull", job, "--changed"),
                        ("jobs", job)):
            said = self.cli(*command)
            self.assertEqual(said.returncode, 0, said.stderr)
            self.assertIn(self.NOTE, said.stderr, command)

    def test_after_a_run_that_downloads_nothing(self):
        result, _ = self.run_job(self.SCRIPT)
        self.assertIn(self.NOTE, result.stderr)

    def test_jobs_does_not_say_that_nothing_changed(self):
        _, job = self.run_job("mkdir closed; echo r > closed/result; chmod 000 closed")
        said = self.cli("jobs", job)
        self.assertNotIn("changed no files", said.stdout)
        self.assertIn(self.NOTE, said.stderr)

    def test_nothing_is_said_when_all_was_listed(self):
        result, job = self.run_job("echo r > out", "--changed")
        self.assertNotIn("could not be listed", result.stderr + self.cli("jobs", job).stderr)


@unittest.skipIf(os.name == "nt", "the worker needs Linux or macOS")
class LinkResultTests(JsonCase):
    """Links and special files that a job made are not followed, and are named."""

    SCRIPT = ("mkdir dist; echo lib > dist/lib.1; ln -s lib.1 dist/lib; mkfifo dist/pipe; "
              "ln -s dist latest; ln -s dist/lib.1 one; ln -s nowhere node_modules")

    def test_a_folder_names_the_links_in_it(self):
        result, job = self.run_job(self.SCRIPT, "-o", "dist")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not downloaded (links or special files): dist/lib, dist/pipe\n",
                      result.stderr)
        self.assertFalse(os.path.lexists(self.project / "dist" / "lib"))

    def test_changed_names_every_link_but_the_ignored_ones(self):
        result, job = self.run_job(self.SCRIPT, "--changed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not downloaded (links or special files): latest, one, dist/lib, "
                      "dist/pipe\n", result.stderr)
        listed = self.cli("jobs", job)
        self.assertIn("links or special files", listed.stderr)
        self.assertEqual(self.json("jobs", job, "--json")["data"]["links"],
                         ["dist/lib", "dist/pipe", "latest", "one"])

    def test_asking_for_a_link_says_that_it_is_one(self):
        _, job = self.run_job(self.SCRIPT)
        for path in ("latest", "one", "latest/lib.1", "dist/pipe"):
            result = self.cli("pull", job, path)
            self.assertEqual(result.returncode, 125, result.stderr)
            self.assertIn("these are or lie behind links or special files", result.stderr)
            self.assertIn(f"\n  {path}\n", result.stderr)
            self.assertNotIn("nothing in the job matches", result.stderr)
            reply = self.json("pull", job, path, "--json")
            self.assertEqual(reply["error"]["type"], "not_found")
            self.assertIn("not downloaded", reply["error"]["message"])
        absent = self.cli("pull", job, "dist/absent")
        self.assertIn("nothing in the job matches", absent.stderr)
        self.assertNotIn("links or special", absent.stderr)
        with self.assertRaisesRegex(RunthereError, "link or special file"):
            with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")}):
                cli.connect(types.SimpleNamespace(host=None)).pull(job, "one", self.project)

    def test_a_file_replaced_by_a_link_is_not_called_deleted(self):
        (self.project / "cfg").write_text("mine\n")
        script = "echo new > other; rm cfg; ln -s other cfg"
        result, job = self.run_job(script, "--changed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not downloaded (links or special files): cfg\n", result.stderr)
        self.assertNotIn("deleted by the job", result.stderr)
        named = self.cli("pull", job, "cfg")
        self.assertEqual(named.returncode, 125, named.stderr)
        self.assertNotIn("deleted by the job", named.stderr)
        self.assertEqual((self.project / "cfg").read_text(), "mine\n")
        shown = self.json("jobs", job, "--json")
        self.assertEqual((shown["data"]["deleted"], shown["job"]["changes"]["deleted"]), ([], 0))
        # A 0.1.0 client reads no `links`: it still has to be told that the file is gone.
        with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")}):
            worker = cli.connect(types.SimpleNamespace(host=None))
        reply = worker.files(job, {"changed": True})
        self.assertEqual((reply["deleted"], reply["links"]), (["cfg"], ["cfg"]))


if __name__ == "__main__":
    unittest.main()
