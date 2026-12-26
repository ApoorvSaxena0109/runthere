"""Mistakes a new user makes: each is named plainly, never answered with a
traceback, and never taken to mean something else."""

import json
import os
import unittest
from unittest import mock

from runthere import cli, security
from runthere.client import Worker, pair
from runthere.store import home, server_dir
from test_first_run import Command
from workercase import WorkerCase

USAGE, ERROR = 2, 125


class NumberTests(Command):
    def refused(self, *argv):
        # The parser refuses the value, so nothing is started, written or sent.
        with mock.patch.object(cli, "run_command", side_effect=AssertionError("it was run")):
            code, out, err = self.run_command(*argv)
        self.assertEqual((code, out), (USAGE, ""), err)
        self.assertNotIn("Traceback", err)

    def test_a_port_must_exist(self):
        for argv in (("serve", "--port", "99999"), ("serve", "--port", "0"),
                     ("pair", "--port", "-1"), ("tunnel", "a@b", "--port", "70000"),
                     ("new-token", "--port", "99999")):
            with self.subTest(argv=argv):
                self.refused(*argv)

    def test_a_token_lifetime_is_not_negative(self):
        # A negative number of days used to mean that the token never expired.
        for argv in (("new-token", "--token-days", "-1"), ("new-token", "--token-days", "nan"),
                     ("code", "--token-days", "-1"), ("serve", "--token-days", "inf")):
            with self.subTest(argv=argv):
                self.refused(*argv)

    def test_other_numbers_that_could_not_work(self):
        for argv in (("serve", "--slots", "0"), ("serve", "--max-upload-mb", "0"),
                     ("serve", "--keep-days", "-1"), ("code", "--code-ttl", "0"),
                     ("run", "--timeout", "0", "--", "true"),
                     ("run", "--timeout", "-5", "--", "true"),
                     ("wait", "0" * 12, "--tail", "-1"), ("logs", "0" * 12, "--tail", "-3")):
            with self.subTest(argv=argv):
                self.refused(*argv)

    def test_what_can_work_is_still_accepted(self):
        for argv in (["new-token", "--token-days", "0"], ["new-token", "--token-days", "0.5"],
                     ["serve", "--port", "65535", "--slots", "2", "--keep-days", "0.5"],
                     ["logs", "0" * 12, "--tail", "0"]):
            with self.subTest(argv=argv):
                cli.parse(argv)


class WordTests(Command):
    def test_empty_host_and_into_are_usage_errors(self):
        for command, option, rest in (
            ("run", "--host", ["--", "true"]),
            ("jobs", "--host", []),
            ("pull", "--into", ["0" * 12, "res.txt"]),
            ("wait", "--into", ["0" * 12, "--output", "res.txt"]),
        ):
            for flags in ([], ["--json"]):
                with self.subTest(command=command, flags=flags), \
                        mock.patch.object(cli, "run_command", return_value=0) as run:
                    code, out, err = self.run_command(command, *flags, option, "", *rest)
                    run.assert_not_called()
                    self.assertEqual(code, USAGE, err)
                    self.assertIn(option, err)
                    if flags:
                        self.assertEqual(json.loads(out)["error"]["type"], "usage")
                    else:
                        self.assertEqual(out, "")

    def test_run_before_the_separator_after_short_form_options_is_refused(self):
        for options in (("--host", "box"), ("--json",), ("--max-wait", "90")):
            with self.subTest(options=options), \
                    mock.patch.object(cli, "run_command", return_value=0) as run:
                code, out, err = self.run_command(*options, "run", "--", "uname", "-n")
                self.assertEqual(code, USAGE, err)
                self.assertIn("put 'run' before its options", err)
                self.assertIn("-- run", err)
                run.assert_not_called()  # no project is uploaded
                if "--json" in options:
                    reply = json.loads(out)
                    self.assertEqual(reply["error"]["type"], "usage")
                else:
                    self.assertEqual(out, "")

    def test_short_form_keeps_option_values_and_programs_named_run(self):
        for options, host, program in (
            (("--host", "box"), "box", ["uname", "-n"]),
            (("--host", "run"), "run", ["uname", "-n"]),
            (("--host=run",), "run", ["uname", "-n"]),
            (("--host", "box"), "box", ["run", "--help"]),
        ):
            with self.subTest(options=options, program=program), \
                    mock.patch.object(cli, "run_command", return_value=0) as run:
                code, _, err = self.run_command(*options, "--", *program)
                self.assertEqual(code, 0, err)
                args, = run.call_args.args
                self.assertEqual(args.host, host)
                self.assertEqual(args.command, ["--", *program])

    def test_a_variable_that_cannot_be_set_is_named(self):
        for given in ("BAD KEY=1", "=1", "A-B=1"):
            with self.subTest(given=given):
                with self.assertRaisesRegex(Exception, "not a variable name"):
                    cli.parse_env([given])

    def test_an_empty_command_is_refused(self):
        code, _, err = self.run_command("run", "--", "")
        self.assertEqual(code, ERROR)
        self.assertIn("nothing to run", err)

    def test_new_token_splits_a_port_given_with_the_address(self):
        code, out, err = self.run_command("new-token", "--ip", "127.0.0.1:47821")
        self.assertEqual(code, 0, err)
        self.assertIn("for 127.0.0.1:47821;", err)
        self.assertNotIn("47821:47821", err)
        token = next(line for line in out.splitlines() if line.startswith("rt_"))
        self.assertEqual((security.decode_token(token)["host"],
                          security.decode_token(token)["port"]), ("127.0.0.1", 47821))

    def test_an_address_with_a_space_is_refused_plainly(self):
        code, _, err = self.run_command("pair", "--ip", "not a host", "--code", "AAAA-AAAA")
        self.assertEqual(code, ERROR)
        self.assertIn("not an address", err)
        self.assertNotIn("Traceback", err)

    def test_a_damaged_list_of_workers_is_named(self):
        home().mkdir(parents=True)
        for content in ("{bad", "[]", '{"default": "a", "hosts": {"a": {}}}'):
            (home() / "hosts.json").write_text(content)
            with self.subTest(content=content):
                code, _, err = self.run_command("hosts")
                self.assertEqual(code, ERROR)
                self.assertIn("hosts.json is damaged", err)

    def test_a_fault_in_runthere_does_not_look_like_the_job_failing(self):
        with mock.patch.object(cli, "cmd_hosts", side_effect=ZeroDivisionError("oops")):
            code, out, err = self.run_command("hosts", "--json")
        self.assertEqual(code, ERROR)
        self.assertEqual(json.loads(out)["error"]["type"], "internal")
        self.assertIn("ZeroDivisionError", err)


class AddressTests(Command, WorkerCase):
    """What `serve` prints is often copied with more around it."""

    def setUp(self):
        WorkerCase.setUp(self)
        patch = mock.patch.dict(os.environ, {"HOME": str(self.root / "user")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_pair_takes_the_port_and_scheme_written_into_the_address(self):
        port = self.server.server_address[1]
        for address in (f"127.0.0.1:{port}", f"https://127.0.0.1:{port}/"):
            with self.subTest(address=address):
                code = self.server.auth.create_code()
                status, _, err = self.run_command("pair", "--ip", address, "--code", code,
                                                  "--name", "w")
                self.assertEqual(status, 0, err)

    def test_cancelling_a_finished_job_says_so(self):
        worker = self.worker()
        cli.save_host("w", cli.security.encode_token(worker.host, worker.port,
                                                     worker.fingerprint, worker.secret))
        job = worker.submit(self.project, ["true"], {}, None, False, False).job
        self.wait(worker, job["id"])
        code, _, err = self.run_command("cancel", job["id"])
        self.assertEqual(code, 0, err)
        self.assertIn("had already finished (succeeded)", err)


if __name__ == "__main__":
    unittest.main()
