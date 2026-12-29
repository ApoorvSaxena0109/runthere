"""Pairing again from the same computer keeps its cache. Loopback only."""

import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, access, cli, security, store
from runthere.client import Worker, pair

DAY = 86400
MINE, OTHER = "1" * 64, "2" * 64  # the secrets of two computers


class IdentityCase(WorkerCase):
    def pair(self, secret=MINE, label="me") -> tuple:
        code = self.server.auth.create_code()
        token, result = pair("127.0.0.1", self.server.server_address[1], code, label, secret)
        return Worker(token), result

    def entry(self, token_id: str) -> dict:
        return self.server.auth.list_tokens()[token_id]

    def age(self, token_id: str, days_ago: float) -> None:
        """Make a token one that ran out `days_ago`."""
        tokens = self.server.auth.list_tokens()
        tokens[token_id].update(expires=time.time() - days_ago * DAY,
                                hard_expires=time.time() + DAY)
        store.write_json(self.server.auth.tokens_path, tokens)

    def run_job(self, worker: Worker, script: str) -> bytes:
        job = worker.submit(self.project, ["sh", "-c", script]).job
        self.assertEqual(self.wait(worker, job["id"])["state"], "succeeded")
        return (self.server.jobs.directory(job["id"]) / "output.log").read_bytes()

    def fill(self, worker: Worker) -> None:
        self.run_job(worker, 'echo kept > "$RUNTHERE_CACHE/file"')

    def cached(self, worker: Worker) -> bytes:
        return self.run_job(worker, 'cat "$RUNTHERE_CACHE/file" 2>/dev/null || echo nothing')

    def collect(self) -> None:
        self.server.jobs.purge(7)
        self.server._collect()


class IdentityTests(IdentityCase):
    def test_a_new_token_of_the_same_computer_has_its_cache_and_uploads(self):
        (self.project / "data").write_text("some content")
        first, told = self.pair(label="one")
        self.assertFalse(told["resumed"])
        self.fill(first)
        second, told = self.pair(label="quite another")
        self.assertTrue(told["resumed"])
        self.assertEqual(self.cached(second), b"kept\n")
        # A change that no job had yet: nothing is uploaded for what was there before.
        job = second.submit(self.project, ["true"])
        self.assertEqual(job.sent_files, 0)
        self.assertEqual(second.jobs().__len__(), 3)  # its own two and the earlier one

    def test_neither_the_label_nor_another_secret_gets_it(self):
        self.fill(self.pair()[0])
        for secret in (OTHER, None):
            worker, told = self.pair(secret)
            self.assertFalse(told["resumed"])
            self.assertEqual(self.cached(worker), b"nothing\n")

    def test_the_worker_keeps_only_a_hash_bound_to_its_certificate(self):
        _, told = self.pair()
        sent = security.client_identity(MINE, self.server.fingerprint)
        self.assertEqual(self.entry(told["token_id"])["client"], security.hash_secret(sent))
        self.assertNotIn(MINE, self.server.auth.tokens_path.read_text())
        self.assertNotIn(sent, self.server.auth.tokens_path.read_text())
        self.assertNotEqual(sent, security.client_identity(MINE, "0" * 64))

    def test_a_token_that_ran_out_lately_still_hands_its_cache_on(self):
        first, told = self.pair()
        self.fill(first)
        self.age(told["token_id"], days_ago=5)
        self.collect()
        second, told = self.pair()
        self.assertTrue(told["resumed"])
        self.assertEqual(self.cached(second), b"kept\n")

    def test_after_a_month_the_cache_is_gone(self):
        first, told = self.pair()
        self.fill(first)
        token_id = told["token_id"]
        self.age(token_id, days_ago=31)
        self.collect()
        self.assertFalse((self.server.jobs.cache_root / token_id).exists())

    def test_the_cache_of_a_token_without_identity_goes_when_it_runs_out(self):
        first, told = self.pair(secret=None)
        self.fill(first)
        self.age(told["token_id"], days_ago=1)
        self.collect()
        self.assertFalse((self.server.jobs.cache_root / told["token_id"]).exists())

    def test_revoking_ends_it(self):
        first, told = self.pair()
        self.fill(first)
        self.server.auth.revoke(told["token_id"])
        second, told = self.pair()  # before anything was cleaned up
        self.assertFalse(told["resumed"])
        self.assertEqual(self.cached(second), b"nothing\n")

    def test_revoking_is_not_got_round_through_an_older_token(self):
        first, old = self.pair()
        self.fill(first)
        _, new = self.pair()
        self.age(old["token_id"], days_ago=1)
        self.server.auth.revoke(new["token_id"])
        third, told = self.pair()
        self.assertFalse(told["resumed"])
        self.assertEqual(self.cached(third), b"nothing\n")

    def test_another_live_token_of_the_same_computer_keeps_the_cache(self):
        first, old = self.pair()
        self.fill(first)
        second, new = self.pair()
        self.server.auth.revoke(old["token_id"])
        self.collect()
        self.assertEqual(self.cached(second), b"kept\n")
        third, told = self.pair()
        self.assertTrue(told["resumed"])
        self.assertEqual(self.cached(third), b"kept\n")
        self.server.auth.revoke(new["token_id"])
        self.server.auth.revoke(told["token_id"])
        self.collect()
        self.assertEqual(list(self.server.jobs.cache_root.iterdir()), [])

    def owner(self, *argv) -> tuple:
        """A command typed on the worker: (code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root)}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def three(self) -> list:
        """Two tokens of one computer, the older one run out, and one of another."""
        ids = [self.pair(secret)[1]["token_id"] for secret in (MINE, MINE, OTHER)]
        self.age(ids[0], days_ago=1)
        return ids

    def test_tokens_and_status_mark_those_of_one_computer(self):
        old, new, other = self.three()
        rows = json.loads(self.owner("tokens", "--json")[1])["data"]["tokens"]
        self.assertEqual({row["id"]: row["same_client"] for row in rows},
                         {old: [new], new: [old], other: []})
        table = self.owner("tokens")[1]
        marks = {line.split()[0]: line.split()[-2] for line in table.splitlines()[1:4]}
        self.assertEqual(marks, {old: "1", new: "1", other: "-"})
        self.assertIn("--same-client", table)
        status = self.owner("worker", "status")[1]
        self.assertIn(f"(same computer as {old})", status)
        self.assertIn(f"(same computer as {new})", status)
        self.assertEqual(status.count("same computer as"), 2)
        shown = json.dumps(rows) + table + status + self.owner("worker", "status", "--json")[1]
        self.assertNotIn(self.entry(new)["client"], shown)

    def test_tokens_of_different_computers_are_not_marked(self):
        self.pair(MINE)
        self.pair(OTHER)
        self.assertNotIn("COMPUTER", self.owner("tokens")[1])
        self.assertNotIn("same computer", self.owner("worker", "status")[1])

    def test_revoke_names_the_other_active_tokens_of_the_computer(self):
        first, second = (self.pair()[1]["token_id"] for _ in range(2))
        code, _, said = self.owner("revoke", second)
        self.assertEqual(code, 0, said)
        self.assertIn(f"runthere revoke {first} --same-client", said)
        self.assertEqual(list(self.server.auth.list_tokens()), [first])

    def test_revoke_same_client_takes_the_ended_ones_too(self):
        old, new, other = self.three()
        code, _, said = self.owner("revoke", new, "--same-client")
        self.assertEqual(code, 0, said)
        self.assertEqual(list(self.server.auth.list_tokens()), [other])
        self.assertIn(f"Revoked {old}.", said)
        self.assertNotIn("not revoked", said)

    def test_the_suggested_command_covers_several_computers(self):
        ids = {secret: [self.pair(secret)[1]["token_id"] for _ in range(2)] for secret in (MINE, OTHER)}
        code, _, said = self.owner("revoke", ids[MINE][0], ids[OTHER][0])
        self.assertEqual(code, 0, said)
        self.assertIn(f"runthere revoke {ids[MINE][1]} {ids[OTHER][1]} --same-client", said)

    def test_revoke_expired_leaves_active_tokens_alone(self):
        ended, new, other = self.three()
        self.assertFalse(access.is_live(self.entry(ended), time.time()))
        code, _, said = self.owner("revoke", "--expired")
        self.assertEqual(code, 0, said)
        self.assertIn(f"Revoked {ended}.", said)
        self.assertNotIn("not revoked", said)
        self.assertEqual(list(self.server.auth.list_tokens()), [new, other])
        code, _, said = self.owner("revoke", "--expired")
        self.assertEqual((code, said), (0, "No expired tokens.\n"))

    def test_revoke_expired_gives_up_the_old_cache(self):
        first, told = self.pair()
        self.fill(first)
        self.age(told["token_id"], days_ago=5)
        self.assertEqual(self.owner("revoke", "--expired")[0], 0)
        self.assertFalse(self.pair()[1]["resumed"])

    def test_same_client_needs_a_token(self):
        self.pair()
        for option in ("--all", "--expired"):
            code, _, said = self.owner("revoke", option, "--same-client")
            self.assertEqual(code, 125)
            self.assertIn("not with --all or --expired", said)
        self.assertEqual(len(self.server.auth.list_tokens()), 1)

    def test_a_malformed_identity_is_refused(self):
        with mock.patch.object(security, "client_identity", return_value="../x"):
            with self.assertRaisesRegex(RunthereError, "malformed"):
                self.pair()
        self.assertEqual(self.server.auth.list_tokens(), {})


class SecretTests(IdentityCase):
    def invoke(self, *argv) -> str:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(list(argv)), 0, err.getvalue())
        return err.getvalue()

    def pair_by_command(self) -> str:
        code = self.server.auth.create_code()
        return self.invoke("pair", "--ip", "127.0.0.1", "--port",
                           str(self.server.server_address[1]), "--code", code, "--name", "box")

    def test_pair_makes_one_secret_and_keeps_it(self):
        self.assertNotIn("knows this computer", self.pair_by_command())
        path = store.home() / "identity.json"
        kept = path.read_text()
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.invoke("forget", "box")
        self.assertIn("knows this computer", self.pair_by_command())
        self.assertEqual(path.read_text(), kept)

    def test_a_damaged_secret_is_reported_before_the_code_is_used(self):
        store.private_dir(store.home())
        for content in ("{", "{}", '{"secret": "short"}', "[1]"):
            (store.home() / "identity.json").write_text(content)
            with self.subTest(content=content), self.assertRaisesRegex(RunthereError, "damaged"):
                cli.client_secret()


if __name__ == "__main__":
    unittest.main()
