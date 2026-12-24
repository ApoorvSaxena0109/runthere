"""What a person or an agent is told on the way to a first job, and when a step fails."""

import contextlib
import fcntl
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from runthere import RunthereError, security
from runthere.cli import main, save_host
from runthere.client import Worker, pair
from runthere.store import server_dir
from workercase import WorkerCase

FIRST_JOB = "mkdir -p ~/runthere-test && cd ~/runthere-test && runthere run -- uname -n"


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Command(unittest.TestCase):
    """The command line in this process, on a machine where nothing is set up."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNTHERE_")}
        env.update({"HOME": str(self.root / "user"), "RUNTHERE_HOME": str(self.root / "home")})
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        (self.root / "user").mkdir()

    def run_command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exc:  # --help
                code = exc.code
        return code, out.getvalue(), err.getvalue()


class StartingOutTests(Command):
    def test_bare_command_says_where_to_start(self):
        code, _, err = self.run_command()
        self.assertEqual(code, 2)
        for text in ("Start here:", "runthere serve", "runthere pair --ip <address>",
                     "runthere run -- <command>", "new-token"):
            self.assertIn(text, err)

    def test_help_says_where_to_start(self):
        code, out, _ = self.run_command("--help")
        self.assertEqual(code, 0)
        self.assertIn("Start here:\n  runthere serve ", out)

    def test_unpaired_commands_say_how_to_pair(self):
        for argv in (("check",), ("jobs",), ("run", "--", "true")):
            code, _, err = self.run_command(*argv)
            self.assertEqual(code, 125, argv)
            self.assertIn("not paired", err)
            self.assertIn("`runthere serve`", err)
            self.assertIn("a coding agent should ask its user", err)

    def test_unpaired_run_from_home_says_to_pair_first(self):
        previous = os.getcwd()
        os.chdir(self.root / "user")
        self.addCleanup(os.chdir, previous)
        code, _, err = self.run_command("run", "--", "uname", "-n")
        self.assertEqual(code, 125)
        self.assertIn("not paired", err)

    def test_unpaired_json_is_an_auth_error_that_ends(self):
        for argv, following in ((("check", "--json"), None),
                                (("run", "--json", "--", "true"), "runthere check --json")):
            code, out, _ = self.run_command(*argv)
            reply = json.loads(out)
            self.assertEqual((code, reply["error"]["type"], reply["next"]),
                             (125, "auth", following))

    def test_run_from_home_offers_a_first_job(self):
        save_host("box", security.encode_token("127.0.0.1", unused_port(), "0" * 64, "s"))
        code, _, err = self.run_command("run", "--dir", str(self.root / "user"), "--", "true")
        self.assertEqual(code, 125)
        self.assertIn(FIRST_JOB, err)

    def test_pair_without_input_sends_the_person_to_a_terminal(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            code, _, err = self.run_command("pair")
        self.assertEqual(code, 125)
        self.assertIn("in your own terminal", err)
        self.assertNotIn("as options", err)

    def test_forget_says_how_to_withdraw_the_access(self):
        save_host("box", security.encode_token("127.0.0.1", 1, "0" * 64, "s"))
        code, _, err = self.run_command("forget", "box")
        self.assertEqual(code, 0)
        self.assertIn("runthere tokens", err)
        self.assertIn("runthere revoke <ID>", err)

    def test_a_second_serve_points_to_code(self):
        lock = open(server_dir() / "serve.lock", "a")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, _, err = self.run_command("serve", "--bind", "127.0.0.1", "--no-keep-awake")
        self.assertEqual(code, 125)
        self.assertIn("runthere code", err)

    def test_a_taken_port_suggests_another(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            port = taken.getsockname()[1]
            code, _, err = self.run_command("serve", "--bind", "127.0.0.1", "--port", str(port),
                                            "--no-keep-awake")
        self.assertEqual(code, 125)
        self.assertIn(f"runthere serve --port {port + 1}", err)

    def test_an_unreachable_worker_mentions_its_firewall(self):
        port = unused_port()
        worker = Worker(security.encode_token("127.0.0.1", port, "0" * 64, "s"))
        with self.assertRaisesRegex(RunthereError, f"firewall allows TCP port {port}"):
            worker.status()

    def test_errors_say_where_to_look_next(self):
        for argv, hint in ((("use", "nope"), "see `runthere hosts`"),
                           (("forget", "nope"), "see `runthere hosts`"),
                           (("revoke", "nope"), "see `runthere tokens`"),
                           (("login", "nope"), "`runthere new-token` on the worker makes one"),
                           (("wait", "nope"), "see `runthere jobs`"),
                           (("run", "--"), "runthere run -- python3 train.py")):
            code, _, err = self.run_command(*argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn(hint, err, argv)

    def test_an_unreachable_worker_is_named_without_an_error_number(self):
        with self.assertRaises(RunthereError) as refused:
            pair("127.0.0.1", 1, "AAAA-AAAA", "guess")
        self.assertIn("cannot reach 127.0.0.1:1", str(refused.exception))
        self.assertNotRegex(str(refused.exception), r"Errno|WinError")


class ServeTextTests(unittest.TestCase):
    def hints(self, bind, addresses, port=7722):
        from runthere.cli import serve_hints

        return "\n".join(serve_hints(bind, addresses, port))

    def test_on_a_network(self):
        text = self.hints("0.0.0.0", ["192.168.1.42"])
        self.assertIn("(install runthere there first):  runthere pair --ip 192.168.1.42", text)
        self.assertIn("allow TCP port 7722", text)
        self.assertNotIn("another", text)
        self.assertNotIn("--port", text)

    def test_several_addresses_and_another_port(self):
        text = self.hints("0.0.0.0", ["192.168.1.42", "100.64.0.1"], 7799)
        self.assertIn("runthere pair --ip 192.168.1.42 --port 7799", text)
        self.assertIn("another one listed above", text)

    def test_loopback_lists_the_tunnel_before_pairing(self):
        text = self.hints("127.0.0.1", ["127.0.0.1"], 7799)
        tunnel = text.index("runthere tunnel user@that-machine --port 7799")
        self.assertLess(tunnel, text.index("runthere pair --ip 127.0.0.1 --port 7799"))

    def test_wsl_names_the_address_that_works_from_windows(self):
        from runthere.cli import serve_hints

        text = "\n".join(serve_hints("0.0.0.0", ["172.22.0.2"], 7799, wsl=True))
        self.assertIn("use --ip 127.0.0.1 --port 7799", text)
        self.assertNotIn("WSL", self.hints("0.0.0.0", ["172.22.0.2"]))

    def test_without_a_network_no_address_is_offered(self):
        text = self.hints("0.0.0.0", ["127.0.0.1"])
        self.assertIn("No network address was found", text)
        self.assertNotIn("pair --ip", text)


class WorkerMessageTests(WorkerCase):
    def test_pairing_prints_a_first_job_to_try(self):
        code = self.server.auth.create_code()
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            status = main(["pair", "--ip", "127.0.0.1", "--port",
                           str(self.server.server_address[1]), "--code", code])
        self.assertEqual(status, 0, err.getvalue())
        self.assertIn(FIRST_JOB, err.getvalue())
        self.assertIn("runthere agent install", err.getvalue())

    def test_a_wrong_code_says_what_to_do(self):
        self.server.auth.create_code()
        port = self.server.server_address[1]
        for _ in range(4):
            with self.assertRaisesRegex(RunthereError, "run `runthere pair` again"):
                pair("127.0.0.1", port, "AAAA-AAAA", "guess")
        with self.assertRaisesRegex(RunthereError, "Run `runthere code` on the worker"):
            pair("127.0.0.1", port, "AAAA-AAAA", "guess")

    def test_a_command_the_worker_lacks_is_named(self):
        worker = self.worker()
        (self.root / "empty").mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "empty")}):
            job = worker.submit(self.project, ["python", "train.py"]).job
            self.assertEqual(self.wait(worker, job["id"])["exit_code"], 127)
        log = worker.read_log(job["id"], 0)[0].decode()
        self.assertIn("'python' was not found on the worker (try python3)", log)

    def test_an_unknown_job_is_named(self):
        with self.assertRaisesRegex(RunthereError, "job 000000000000 not found on this worker"):
            self.worker().job("000000000000")


if __name__ == "__main__":
    unittest.main()
