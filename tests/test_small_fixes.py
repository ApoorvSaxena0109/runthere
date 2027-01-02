"""Small fixes found in review: pairing input checks, names of codes that stopped working,
an atomic certificate, secret-looking names, log generations and a leaked descriptor."""

from __future__ import annotations

import contextlib
import io
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from runthere import RunthereError, cli, download, limits, manifest, owner, route, security
from runthere.auth import WorkerAuth

FINGERPRINT = "ab" * 32


def invoke(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)


class PairInput(Home):
    def test_an_empty_address_list_is_a_usage_error_not_a_crash(self):
        for given in (",", " , ", ",,"):
            code, _, err = invoke("pair", "--ip", given, "--code", "ABCD-EFGH")
            self.assertNotEqual(code, 0)
            self.assertNotIn("Traceback", err)
            self.assertNotIn("internal error", err)
            self.assertIn("IP address", err)

    def test_an_unusable_name_is_refused_before_anything_is_asked(self):
        with mock.patch.object(cli, "ask", side_effect=AssertionError("asked")):
            code, _, err = invoke("pair", "--ip", "127.0.0.1", "--name=-x")
        self.assertNotEqual(code, 0)
        self.assertIn("not a usable name", err)

    def test_usable_names_pass_and_unusable_ones_do_not(self):
        for name in ("build-box", "mac_1", "box.local", "A", "my pc", "é"):
            cli.check_host_name(name)
        for name in ("", " ", "-x", "a\nb", "x" * 101):
            with self.assertRaises(RunthereError):
                cli.check_host_name(name)

    def test_an_address_that_cannot_be_one_is_not_blamed_on_tailscale(self):
        code, _, err = invoke("pair", "--ip", "999.1.1.1", "--code", "ABCD-EFGH")
        self.assertNotEqual(code, 0)
        self.assertIn("not a valid IP address", err)
        self.assertNotIn("Tailscale", err)

    def test_the_address_is_tried_before_the_code_is_asked_for(self):
        asked = []
        with mock.patch.object(cli, "ask", side_effect=lambda text: asked.append(text) or "x"):
            code, _, err = invoke("pair", "--ip", "127.0.0.1", "--port", "9")
        self.assertNotEqual(code, 0)
        self.assertEqual(asked, [], "the code must not be asked for a worker that is not there")
        self.assertIn("cannot reach the worker at 127.0.0.1 port 9", err)

    def test_invalid_address_rules(self):
        for host in ("127.0.0.1", "::1", "[::1]", "worker.local", "my-box", "100.64.0.1"):
            self.assertFalse(route.invalid_address(host), host)
        for host in ("999.1.1.1", "", "a b", "1.2.3", "bad_name", "-x", "x" * 300):
            self.assertTrue(route.invalid_address(host), host)

    def test_advice_does_not_end_with_a_question_mark_and_a_dot(self):
        for state in ("refused", "silent", "other"):
            text = route.advice("10.1.2.3", 7722, True, probe=lambda h, p, s=state: s)
            self.assertNotIn("?.", text)
            self.assertNotIn("..", text)


class CodeEnds(Home):
    def setUp(self):
        super().setUp()
        self.auth = WorkerAuth(self.root)

    def redeem(self, code, label="c"):
        nonce = secrets.token_hex(16)
        proof = security.pairing_proof("client", code, FINGERPRINT, nonce)
        return self.auth.redeem(proof, nonce, FINGERPRINT, label)

    def test_a_used_code_says_it_was_used(self):
        code = self.auth.create_code()
        self.redeem(code)
        with self.assertRaisesRegex(RunthereError, "already used .* ago; run `runthere code`"):
            self.redeem(code)

    def test_a_cancelled_code_says_so(self):
        code = self.auth.create_code()
        wrong = "ZZZZ-ZZZZ" if code != "ZZZZZZZZ" else "YYYY-YYYY"
        for _ in range(10):
            with self.assertRaises(RunthereError):
                self.redeem(wrong)
        with self.assertRaisesRegex(RunthereError, "cancelled .*too many wrong tries"):
            self.redeem(code)

    def test_an_expired_code_says_how_long_ago(self):
        code = self.auth.create_code(ttl=1)
        with mock.patch("time.time", return_value=time.time() + 200):
            with self.assertRaisesRegex(RunthereError, "expired 3 minutes ago"):
                self.redeem(code)

    def test_no_code_at_all_keeps_the_old_words(self):
        with self.assertRaisesRegex(RunthereError, "no active pairing code"):
            self.redeem("ABCDEFGH")

    def test_a_new_code_forgets_how_the_last_one_ended(self):
        first = self.auth.create_code()
        self.redeem(first)
        self.auth.create_code(ttl=1)
        with mock.patch("time.time", return_value=time.time() + 5):
            with self.assertRaisesRegex(RunthereError, "expired"):
                self.redeem(first)


class Certificate(Home):
    def test_a_half_written_certificate_is_named_not_a_traceback(self):
        folder = self.root / "w"
        folder.mkdir()
        cert, _, first = security.ensure_certificate(folder)
        cert.write_bytes(cert.read_bytes()[:80])
        with self.assertRaisesRegex(RunthereError, "cert.pem is damaged"):
            security.ensure_certificate(folder)

    def test_a_certificate_that_does_not_match_the_key_is_refused(self):
        one, two = self.root / "one", self.root / "two"
        one.mkdir(), two.mkdir()
        security.ensure_certificate(one)
        cert_two, _, _ = security.ensure_certificate(two)
        (one / "cert.pem").write_bytes(cert_two.read_bytes())
        with self.assertRaisesRegex(RunthereError, "do not belong together"):
            security.ensure_certificate(one)

    def test_creating_leaves_no_temporary_file_and_a_private_key(self):
        folder = self.root / "w"
        folder.mkdir()
        _, key, _ = security.ensure_certificate(folder)
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["cert.pem", "key.pem"])
        if os.name == "posix":
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    def test_same_fingerprint_on_every_start(self):
        folder = self.root / "w"
        folder.mkdir()
        self.assertEqual(security.ensure_certificate(folder)[2],
                         security.ensure_certificate(folder)[2])


class SecretNames(unittest.TestCase):
    def test_more_secret_names_are_left_out_by_default(self):
        for name in (".git-credentials", ".pgpass", "release.jks", "app.keystore"):
            self.assertTrue(manifest._left_out(name, list(manifest.DEFAULT_IGNORES)), name)

    def left_out(self, path: str) -> bool:
        """Whether a scan that meets the path's folders first would leave it out."""
        parts = path.split("/")
        return any(manifest._left_out("/".join(parts[:end]), list(manifest.DEFAULT_IGNORES))
                   for end in range(1, len(parts) + 1))

    def test_the_logins_that_tools_keep_are_left_out_wherever_they_are(self):
        for name in (".envrc", "_netrc", ".vault-token", ".terraformrc", ".s3cfg", ".boto",
                     ".my.cnf", ".htpasswd", ".databrickscfg", ".dockercfg", "kubeconfig",
                     "passwords.kdbx", "AuthKey_ABC123.p8", ".kube/config", ".docker/config.json",
                     ".config/gcloud/application_default_credentials.json",
                     ".cargo/credentials", ".cargo/credentials.toml", ".gem/credentials",
                     ".gnupg/private-keys-v1.d/x", ".terraform.d/credentials.tfrc.json"):
            for path in (name, f"deploy/home/{name}"):
                self.assertTrue(self.left_out(path), path)

    def test_what_a_project_keeps_beside_them_is_still_sent(self):
        for path in (".cargo/config.toml", ".docker/Dockerfile", ".kube/deployment.yaml",
                     ".config/nextest.toml", "config", "config.json", "docker/config.json",
                     "src/kubeconfig.go", "credentials/README.md", "main.tf"):
            self.assertFalse(self.left_out(path), path)

    def test_folders_that_tools_rebuild_are_left_out(self):
        for path in (".tox/py312/bin/python", ".nox/tests", ".gradle/8.5", ".terraform/providers",
                     "notebooks/.ipynb_checkpoints/a.ipynb", ".direnv/python", ".jj/repo"):
            self.assertTrue(self.left_out(path), path)

    def test_keys_are_not_brought_back_unless_named_either(self):
        for path in ("release.jks", "a/app.keystore", "x.kdbx", "AuthKey_A.p8", "_netrc", "kubeconfig"):
            self.assertTrue(download._protected(path.split("/")), path)

    def test_the_guide_lists_every_name(self):
        guide = (Path(__file__).resolve().parents[1] / "docs" / "getting-started.md").read_text("utf-8")
        listed = guide.split("Never sent:")[1].split("Add your own patterns")[0]
        for pattern in manifest.DEFAULT_IGNORES:
            self.assertIn(f"`{pattern[3:] if pattern.startswith('**/') else pattern}`", listed)

    def test_a_mac_leaves_them_out_whatever_the_case(self):
        with mock.patch.object(manifest.sys, "platform", "darwin"):
            for name in (".ENV", "SERVER.PEM", "ID_RSA", ".SSH", ".Aws", "Release.JKS"):
                self.assertTrue(manifest._left_out(name, list(manifest.DEFAULT_IGNORES)), name)

    def test_ordinary_names_are_still_sent(self):
        for name in ("README.md", "src/keyboard.py", "environment.yml", "Makefile", "env.py"):
            self.assertFalse(manifest._left_out(name, list(manifest.DEFAULT_IGNORES)), name)

    def test_names_that_look_secret_but_are_sent_are_listed(self):
        found = cli.secret_looking(["a.py", "sub/api_key.txt", "credentials.json",
                                    "config/secrets.json", "Password.txt", "tokenizer.py", "prod.env",
                                    "env.py"])
        self.assertEqual(found, ["Password.txt", "credentials.json", "prod.env",
                                 "config/secrets.json", "sub/api_key.txt"])

    def test_the_skipped_list_is_never_cut_short_when_it_fits(self):
        names = [f"f{n}" for n in range(20)]
        text = cli.left_out_text(names)
        self.assertNotIn("more", text)
        self.assertEqual(len(text.split(", ")), 20)
        self.assertIn("and 1 more", cli.left_out_text(names + ["x"], most=20))


class Leaks(Home):
    def test_a_keeper_that_cannot_open_its_log_closes_the_pipe(self):
        reading, writing = os.pipe()
        self.addCleanup(os.close, writing)
        with self.assertRaises(OSError):
            limits.LogKeeper(reading, self.root / "missing" / "x.log", 1)
        with self.assertRaises(OSError):
            os.fstat(reading)


class LogGenerations(Home):
    def test_three_older_generations_are_kept_and_read(self):
        directory = self.root / "o"
        directory.mkdir()
        control = owner.Control(directory)
        line = "x" * 200
        with mock.patch.object(owner, "LOG_BYTES", 1000):
            for number in range(40):
                control.log("test", reason=f"{number:03d} {line}")
        names = sorted(path.name for path in directory.iterdir() if path.name.startswith("events.log"))
        self.assertEqual(names, ["events.log", "events.log.1", "events.log.2", "events.log.3"])
        entries, _ = control.read_log(1000)
        details = [str(entry.get("reason") or "") for entry in entries]
        numbers = [int(text[:3]) for text in details if text[:3].isdigit()]
        self.assertEqual(numbers, sorted(numbers))
        self.assertEqual(numbers[-1], 39)
        self.assertGreaterEqual(len(numbers), 9)  # four files of about three lines each


class CodeInheritsServe(Home):
    """`runthere code` grants what `serve` was started with, unless told otherwise."""

    def args(self, **given):
        import argparse

        base = dict(code_ttl=None, token_days=None, max_days=None, no_renew=None)
        return argparse.Namespace(**{**base, **given})

    def running(self, **pairing):
        return {"pairing": pairing}

    def test_the_serve_values_are_the_defaults(self):
        args = self.args()
        cli.inherited_code_options(args, self.running(code_ttl=120, token_days=7, max_days=30,
                                                      renew=False))
        self.assertEqual((args.code_ttl, args.token_days, args.max_days, args.no_renew),
                         (120, 7, 30, True))

    def test_an_explicit_option_wins(self):
        args = self.args(token_days=90, no_renew=False)
        cli.inherited_code_options(args, self.running(token_days=7, renew=False))
        self.assertEqual(args.token_days, 90)
        self.assertFalse(args.no_renew)

    def test_without_a_running_server_the_usual_values_apply(self):
        for running in (None, {}, {"pairing": None}):
            args = self.args()
            cli.inherited_code_options(args, running)
            self.assertEqual((args.code_ttl, args.token_days, args.max_days, args.no_renew),
                             (600, cli.access.DEFAULT_TOKEN_DAYS, cli.access.DEFAULT_MAX_DAYS,
                              False))

    def test_running_json_round_trip_and_damage(self):
        control = owner.Control(self.root)
        control.mark_running("0.0.0.0", 7722, "", {"code_ttl": 90, "token_days": 7,
                                                   "max_days": 60, "renew": False})
        self.assertEqual(control.running_info()["pairing"],
                         {"code_ttl": 90, "token_days": 7, "max_days": 60, "renew": False})
        for bad in ("x", ["a"], {"token_days": "7", "max_days": -1, "renew": "no"}, {}):
            control._write(control.running_path, {"pid": 1, "pairing": bad})
            self.assertIsNone(control.running_info()["pairing"])

    def test_the_code_command_parser_leaves_options_unset(self):
        parsed = cli.build_parser().parse_args(["code"])
        self.assertIsNone(parsed.token_days)
        self.assertIsNone(parsed.no_renew)
        parsed = cli.build_parser().parse_args(["code", "--no-renew", "--token-days", "3"])
        self.assertTrue(parsed.no_renew)
        self.assertEqual(parsed.token_days, 3)
        self.assertEqual(cli.build_parser().parse_args(["serve"]).token_days,
                         cli.access.DEFAULT_TOKEN_DAYS)


class Progress(unittest.TestCase):
    """A pipe hears of a long transfer, but a short one stays quiet."""

    def setUp(self):
        cli.plain_times.clear()
        self.addCleanup(cli.plain_times.clear)
        self.err = io.StringIO()  # not a terminal: isatty() is False
        patch = mock.patch.object(cli.sys, "stderr", self.err)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_short_transfer_says_nothing_to_a_pipe(self):
        for done in (1, 2, 3):
            cli.meter("uploaded", done << 20, None)
        self.assertEqual(self.err.getvalue(), "")

    def test_a_long_one_says_so_now_and_then(self):
        clock = [100.0]
        with mock.patch.object(cli.time, "monotonic", lambda: clock[0]):
            cli.meter("uploaded", 1 << 20, None)  # the start
            for seconds, done in ((5, 2), (11, 3), (12, 4), (20, 5), (27, 6)):
                clock[0] = 100.0 + seconds
                cli.meter("uploaded", done << 20, 100 << 20)
        lines = self.err.getvalue().splitlines()
        self.assertEqual(lines, ["runthere: uploaded 3.0 MB of 100.0 MB ...",
                                 "runthere: uploaded 6.0 MB of 100.0 MB ..."])

    def test_a_new_transfer_starts_the_clock_again(self):
        clock = [0.0]
        with mock.patch.object(cli.time, "monotonic", lambda: clock[0]):
            cli.meter("uploaded", 1, None)
            clock[0] = 50.0
            cli.meter("uploaded", 2 << 20, None)
            self.assertEqual(len(self.err.getvalue().splitlines()), 1)
            cli.plain_times.clear()  # what `transferring` does on entry
            clock[0] = 51.0
            cli.meter("downloaded", 1 << 20, None)
        self.assertEqual(len(self.err.getvalue().splitlines()), 1)


class JobsList(Home):
    def jobs(self, count, running=()):
        return [{"id": f"{n:012x}", "state": "running" if n in running else "succeeded",
                 "created": 1000 + n, "command": ["true"], "worker": "w"} for n in range(count)]

    def listed(self, jobs, **options):
        import argparse

        args = argparse.Namespace(**{"state": None, "here": False, "json": False, "newest": None,
                                     **options})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.show_jobs(args, jobs)
        return out.getvalue().splitlines(), err.getvalue()

    def test_a_long_history_shows_the_newest_twenty_and_says_so(self):
        table, note = self.listed(self.jobs(45))
        self.assertEqual(len(table), 1 + 20)
        self.assertTrue(table[-1].startswith(f"{44:012x}"))
        self.assertIn("25 older jobs not shown", note)
        self.assertIn("runthere jobs -n 45", note)

    def test_a_job_that_is_still_running_is_never_dropped(self):
        table, _ = self.listed(self.jobs(45, running={0}))
        self.assertTrue(any(line.startswith(f"{0:012x}") for line in table))

    def test_a_short_history_is_whole_and_silent(self):
        table, note = self.listed(self.jobs(5))
        self.assertEqual((len(table), note), (6, ""))

    def test_n_still_picks_the_count(self):
        table, _ = self.listed(self.jobs(45), newest=3)
        self.assertEqual(len(table), 4)


class PairedAgain(Home):
    def saved(self, secret, token_id, *, address=("127.0.0.1", 7722)):
        import io as _io

        from runthere import hosts

        token = security.encode_token(address[0], address[1], FINGERPRINT, secret)
        err = _io.StringIO()
        with mock.patch.object(hosts, "_say", err.write):
            hosts.save_host("box", token, replace=True, token_id=token_id)
        return err.getvalue()

    def test_the_first_pairing_says_nothing(self):
        self.assertEqual(self.saved("a" * 32, "11111111"), "")

    def test_pairing_the_same_worker_again_names_the_old_token(self):
        self.saved("a" * 32, "11111111")
        said = self.saved("b" * 32, "22222222")
        self.assertIn("22222222", said)
        self.assertIn("earlier token 11111111 still works", said)
        self.assertIn("runthere revoke 11111111", said)

    def test_saving_the_same_token_again_is_not_news(self):
        self.saved("a" * 32, "11111111")
        self.assertEqual(self.saved("a" * 32, "11111111"), "")


class ServiceWaits(unittest.TestCase):
    def test_a_stop_waits_longer_than_the_unit_allows_a_job_to_end(self):
        from runthere import service

        for verb in ("stop", "restart", "disable", "bootout"):
            self.assertGreater(service.wait_for((verb, "x")), service.STOP_SECONDS)
        for verb in ("is-active", "show-environment", "print", "bootstrap"):
            self.assertEqual(service.wait_for((verb, "x")), 30)
        self.assertEqual(service.wait_for(()), 30)


if __name__ == "__main__":
    unittest.main()
