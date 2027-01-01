"""Renewal of paired tokens: the pure rules, then a real WorkerAuth on disk."""

from __future__ import annotations

import contextlib
import io
import json
import os
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from workercase import WorkerCase

from runthere import access, cli, security, store
from runthere.access import DAY
from runthere.auth import WorkerAuth

HOUR = 3600
T0 = 1_800_000_000.0
FINGERPRINT = "ab" * 32


def entry(how="pair", token_days=30, max_days=180, renew=True, now=T0) -> dict:
    fields = access.new_fields(how, token_days, max_days, renew, now=now)
    return {"hash": "h", "label": "laptop", **fields}


def legacy(expires=T0 + 30 * DAY) -> dict:
    return {"hash": "h", "label": "old", "created": T0, "expires": expires}


def used(token: dict, *days: float) -> dict:
    """The entry after a request on each of these days after T0."""
    for day in days:
        token = access.touched(token, T0 + day * DAY, "10.0.0.5")[0]
    return token


def local_date(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))


class NewFieldsTests(unittest.TestCase):
    def test_a_paired_token_can_be_renewed_up_to_the_cap(self):
        token = entry()
        self.assertEqual(token["created"], T0)
        self.assertEqual(token["expires"], T0 + 30 * DAY)
        self.assertEqual(token["window"], 30 * DAY)
        self.assertEqual(token["hard_expires"], T0 + 180 * DAY)
        self.assertEqual(token["how"], "pair")
        self.assertIsNone(token["last_used"])
        self.assertIsNone(token["last_from"])

    def test_new_token_and_no_renew_have_a_fixed_date(self):
        for token in (entry("new-token"), entry(renew=False)):
            self.assertEqual(token["expires"], T0 + 30 * DAY)
            self.assertIsNone(token["window"])
            self.assertIsNone(token["hard_expires"])
            self.assertEqual(used(token, 1, 29)["expires"], T0 + 30 * DAY)

    def test_zero_days_still_means_no_expiry(self):
        for days in (0, -1):
            token = entry(token_days=days)
            self.assertIsNone(token["expires"])
            self.assertIsNone(token["window"])
            self.assertIsNone(token["hard_expires"])
            self.assertTrue(access.is_live(token, T0 + 10_000 * DAY))
            self.assertIsNone(used(token, 400)["expires"])

    def test_more_days_than_the_cap_keeps_the_days_and_never_renews(self):
        token = entry(token_days=365)
        self.assertEqual(token["expires"], T0 + 365 * DAY)
        self.assertEqual(token["hard_expires"], token["expires"])
        self.assertEqual(used(token, 100, 364)["expires"], T0 + 365 * DAY)

    def test_values_that_would_defeat_the_cap(self):
        for cap in (float("inf"), float("nan")):
            self.assertIsNone(entry(max_days=cap)["window"])
        for days in (float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                entry(token_days=days)
        with self.assertRaises(ValueError):
            entry(how="client")

    def test_the_command_line(self):
        self.assertEqual(cli.parse(["code", "--token-days", "0"]).token_days, 0)
        given = cli.parse(["serve", "--max-days", "90", "--no-renew"])
        self.assertEqual((given.max_days, given.no_renew), (90, True))
        defaults = cli.parse(["code"])
        # Left unset: `code` fills them from how `serve` was started (see test_small_fixes).
        self.assertEqual((defaults.token_days, defaults.max_days, defaults.no_renew),
                         (None, None, None))
        for wrong in ("0", "-5", "nan", "inf", "1e9", "x"):
            with self.subTest(max_days=wrong), self.assertRaises(cli.UsageExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                cli.parse(["code", "--max-days", wrong])


class RenewalTests(unittest.TestCase):
    def test_use_renews_within_the_window(self):
        token = used(entry(), 20)
        self.assertEqual(token["expires"], T0 + 50 * DAY)
        self.assertEqual(token["last_used"], T0 + 20 * DAY)
        self.assertEqual(token["last_from"], "10.0.0.5")

    def test_never_past_the_cap(self):
        token = entry()
        for day in range(1, 180):
            token = used(token, day)
            self.assertLessEqual(token["expires"], T0 + 180 * DAY)
        self.assertEqual(token["expires"], T0 + 180 * DAY)
        self.assertTrue(access.is_live(token, T0 + 180 * DAY - 1))
        self.assertFalse(access.is_live(token, T0 + 180 * DAY))
        self.assertEqual(access.touched(token, T0 + 181 * DAY, "a"), (token, False))

    def test_the_cap_holds_even_over_a_later_expiry(self):
        token = {**entry(), "expires": T0 + 500 * DAY}
        self.assertFalse(access.is_live(token, T0 + 180 * DAY))

    def test_an_expired_token_stays_dead(self):
        token = entry()
        for now in (T0 + 30 * DAY, T0 + 31 * DAY):
            self.assertFalse(access.is_live(token, now))
            self.assertEqual(access.touched(token, now, "a"), (token, False))

    def test_entries_without_the_new_fields_are_never_extended(self):
        token = used(legacy(), 10, 29)
        self.assertEqual(token["expires"], T0 + 30 * DAY)
        self.assertNotIn("window", token)
        self.assertFalse(access.is_live(token, T0 + 30 * DAY))
        self.assertFalse(access.is_live({"hash": "h"}, T0))

    def test_a_clock_moving_backwards_neither_shortens_nor_passes_the_cap(self):
        token = used(entry(), 20)
        for day in (10, 0, -400):
            self.assertEqual(used(token, day)["expires"], T0 + 50 * DAY)
        near_cap = used(entry(), 29, 58, 87, 116, 145, 170)
        self.assertEqual(near_cap["expires"], T0 + 180 * DAY)
        self.assertEqual(used(near_cap, 1)["expires"], T0 + 180 * DAY)


class ThrottleTests(unittest.TestCase):
    def test_written_at_most_once_an_hour(self):
        token, changed = access.touched(entry(), T0 + 100, "a")
        self.assertTrue(changed)  # the first use
        for seconds in (101, 1900, 100 + HOUR - 1):
            self.assertEqual(access.touched(token, T0 + seconds, "b"), (token, False))
        self.assertTrue(access.touched(token, T0 + 100 + HOUR, "b")[1])

    def test_written_sooner_when_the_token_is_about_to_end(self):
        token = {**entry(), "last_used": T0 + 30 * DAY - HOUR}
        later, changed = access.touched(token, T0 + 30 * DAY - 600, "a")
        self.assertTrue(changed)
        self.assertEqual(later["expires"], T0 + 60 * DAY - 600)

    def test_a_very_short_window_stays_alive_in_use_without_a_write_per_request(self):
        token = entry(token_days=600 / DAY)  # ten minutes
        writes = 0
        for second in range(0, 1800, 5):
            self.assertTrue(access.is_live(token, T0 + second), second)
            token, changed = access.touched(token, T0 + second, "a")
            writes += changed
        self.assertLessEqual(writes, 31)

    def test_nothing_to_extend_means_nothing_urgent(self):
        token = {**entry("new-token"), "last_used": T0 + 30 * DAY - 100}
        self.assertFalse(access.touched(token, T0 + 30 * DAY - 50, "a")[1])


class TextTests(unittest.TestCase):
    def test_terms(self):
        token = entry()
        self.assertEqual(
            access.terms(token["expires"], token["hard_expires"], token["window"]),
            f"ends after 30 days without use, at the latest {local_date(T0 + 180 * DAY)}")
        for token in (entry("new-token"), entry(renew=False)):
            self.assertEqual(
                access.terms(token["expires"], token["hard_expires"], token["window"]),
                f"ends on {local_date(T0 + 30 * DAY)}")
        self.assertIn("does not expire", access.terms(None, None, None))
        self.assertIn("after 1 day without", access.terms(T0, T0 + DAY, DAY))

    def test_no_warning_far_from_the_end(self):
        self.assertIsNone(access.warning(None, None, T0))
        self.assertIsNone(access.warning(T0 + 7 * DAY, None, T0))
        self.assertIsNone(access.warning(T0 + 30 * DAY, T0 + 180 * DAY, T0))
        self.assertIsNone(access.warning(T0 + 30 * DAY, T0 + 30 * DAY, T0))
        self.assertIsNone(access.warning(T0 + 14 * DAY + 1, T0 + 14 * DAY + 1, T0))

    def test_under_seven_days_of_a_fixed_token(self):
        text = access.warning(T0 + 7 * DAY - 1, None, T0)
        self.assertIn("6 days left", text)
        self.assertIn("pair again", text)

    def test_under_seven_days_unused_but_renewable(self):
        text = access.warning(T0 + 2 * DAY, T0 + 100 * DAY, T0)
        self.assertIn("unless it is used again", text)
        self.assertNotIn("pair again", text)

    def test_fourteen_days_before_the_cap(self):
        for expires, hard in ((14, 14), (10, 14), (30, 14)):
            text = access.warning(T0 + expires * DAY, T0 + hard * DAY, T0)
            self.assertIn("14 days left", text)
            self.assertIn("pair again", text)
        self.assertIn("less than a day", access.warning(T0 + 60, T0 + 60, T0))
        self.assertIn("less than a day", access.warning(T0 - 60, T0 - 60, T0))

    def test_what_a_worker_sends_is_not_trusted(self):
        for bad in ("soon", True, [1], float("nan"), float("inf"), 10**400):
            self.assertIsNone(access.warning(bad, bad, T0))
        self.assertIn("unknown date", access.warning(-1e20, None, T0))
        self.assertIn("unknown date", access.terms("soon", None, None))
        for reply in (None, [], {}, {"token": None}, {"token": "x"}):
            self.assertIsNone(access.token_report(reply, T0))
        self.assertEqual(
            access.token_report({"token": {"expires": "\x1b[2J", "hard_expires": None}}, T0),
            {"expires": None, "hard_expires": None, "warning": None})
        report = access.token_report({"token": {"expires": T0 + DAY, "hard_expires": None}}, T0)
        self.assertIn("pair again", report["warning"])

    def test_table(self):
        tokens = {
            "aaaa1111": used(entry(), 1),
            "bbbb2222": {**legacy(T0 - 1), "label": "x\x1b[2J\ny\u202e"},
            "cccc3333": entry("new-token", token_days=0),
        }
        text = access.table(tokens, T0 + 2 * DAY)
        head, first, second, third = text.splitlines()
        self.assertTrue(text.replace("\n", "").isprintable())
        self.assertIn("LAST USED", head)
        for piece in ("active", "pair", "10.0.0.5", "laptop", local_date(T0 + DAY)):
            self.assertIn(piece, first)
        self.assertIn("expired", second)
        self.assertTrue(second.endswith("x[2Jy"))
        self.assertIn("never", third)
        self.assertIn("new-token", third)


class WorkerAuthTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        environment = mock.patch.dict(os.environ, {"RUNTHERE_HOME": temporary.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.now = T0
        clock = mock.patch("time.time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.auth = WorkerAuth(store.server_dir())

    def redeem(self, code: str) -> dict:
        nonce = secrets.token_hex(16)
        proof = security.pairing_proof("client", code, FINGERPRINT, nonce)
        return self.auth.redeem(proof, nonce, FINGERPRINT, "laptop")

    def pair(self, **options) -> tuple[str, str, dict]:
        reply = self.redeem(self.auth.create_code(**options))
        return reply["token_id"], reply["secret"], reply

    def stored(self, token_id: str) -> dict:
        return self.auth.list_tokens()[token_id]

    def test_round_trip_renews_and_stops_at_the_cap(self):
        token_id, secret, reply = self.pair()
        self.assertEqual(reply["expires"], T0 + 30 * DAY)
        self.assertEqual(reply["window"], 30 * DAY)
        self.assertEqual(reply["hard_expires"], T0 + 180 * DAY)
        for day in range(25, 180, 25):
            self.now = T0 + day * DAY
            self.assertEqual(self.auth.authenticate(secret, "10.0.0.5"), token_id)
        self.assertEqual(self.stored(token_id)["expires"], T0 + 180 * DAY)
        self.assertEqual(self.stored(token_id)["last_from"], "10.0.0.5")
        self.assertEqual(self.auth.lifetime(token_id),
                         {"expires": T0 + 180 * DAY, "hard_expires": T0 + 180 * DAY})
        self.now = T0 + 180 * DAY
        self.assertIsNone(self.auth.authenticate(secret, "10.0.0.5"))
        self.assertFalse(self.auth.is_active(token_id))

    def test_expired_stays_dead(self):
        token_id, secret, _ = self.pair()
        before = self.auth.tokens_path.read_bytes()
        self.now = T0 + 30 * DAY
        self.assertIsNone(self.auth.authenticate(secret, "a"))
        self.assertEqual(self.auth.tokens_path.read_bytes(), before)
        self.assertTrue(self.auth.exists(token_id))

    def test_only_authentication_renews(self):
        token_id, secret, _ = self.pair()
        self.now = T0 + 20 * DAY
        self.assertTrue(self.auth.is_active(token_id))
        self.assertIsNone(self.auth.authenticate("not " + secret, "a"))
        self.auth.lifetime(token_id)
        self.assertEqual(self.stored(token_id)["expires"], T0 + 30 * DAY)

    def test_revoked_stays_dead(self):
        token_id, secret, _ = self.pair()
        self.assertTrue(self.auth.revoke(token_id))
        self.assertIsNone(self.auth.authenticate(secret, "a"))
        self.assertEqual(self.auth.list_tokens(), {})

    def test_a_revoke_between_the_read_and_the_write_wins(self):
        token_id, secret, _ = self.pair()
        other, _, _ = self.pair()

        @contextlib.contextmanager
        def revoked_first(path):
            self.auth.revoke(token_id)  # after the first read, before the lock is ours
            with store.locked(path):
                yield

        self.now = T0 + 20 * DAY
        with mock.patch.object(access, "locked", revoked_first):
            self.assertIsNone(self.auth.authenticate(secret, "a"))
        self.assertEqual(list(self.auth.list_tokens()), [other])
        self.assertIsNone(self.auth.authenticate(secret, "a"))

    def test_new_token_and_legacy_entries_keep_their_date(self):
        token_id, secret, expires = self.auth.issue("agent")
        tokens = self.auth.list_tokens()
        tokens["0ld00000"] = {"hash": security.hash_secret("old-secret"), "label": "old",
                              "created": T0, "expires": T0 + 30 * DAY}
        store.write_json(self.auth.tokens_path, tokens)
        self.now = T0 + 29 * DAY
        self.assertEqual(self.auth.authenticate(secret, "a"), token_id)
        self.assertEqual(self.auth.authenticate("old-secret", "a"), "0ld00000")
        self.assertEqual(self.stored(token_id)["expires"], expires)
        self.assertEqual(self.stored("0ld00000")["expires"], T0 + 30 * DAY)
        self.now = T0 + 30 * DAY
        self.assertIsNone(self.auth.authenticate(secret, "a"))
        self.assertIsNone(self.auth.authenticate("old-secret", "a"))

    def test_the_owners_choices_are_in_the_pairing_record(self):
        for options, hard in (({"renew": False}, None), ({"max_days": 45}, T0 + 45 * DAY),
                              ({"token_days": 400}, T0 + 400 * DAY), ({"token_days": 0}, None)):
            code = self.auth.create_code(**options)
            record = store.read_json(self.auth.pairing_path, None)
            self.assertEqual(record["renew"], options.get("renew", True))
            self.assertEqual(record["max_days"], options.get("max_days", 180))
            self.assertEqual(self.redeem(code)["hard_expires"], hard, options)

    def test_uses_within_an_hour_do_not_touch_the_disk_or_the_lock(self):
        token_id, secret, _ = self.pair()
        self.auth.authenticate(secret, "a")
        self.now = T0 + HOUR - 1
        with mock.patch.object(access, "write_json", side_effect=AssertionError("write")), \
                mock.patch.object(access, "locked", side_effect=AssertionError("lock")):
            for _ in range(100):
                self.assertEqual(self.auth.authenticate(secret, "a"), token_id)

    def test_a_full_disk_does_not_fail_authentication(self):
        token_id, secret, _ = self.pair()
        before = self.auth.tokens_path.read_bytes()
        self.now = T0 + 20 * DAY
        full = OSError(28, "No space left on device")
        with mock.patch("os.fsync", side_effect=full):  # fails inside the real write_json
            self.assertEqual(self.auth.authenticate(secret, "a"), token_id)
        self.assertEqual(self.auth.tokens_path.read_bytes(), before)
        self.assertEqual(list(self.auth.tokens_path.parent.glob(".tmp-*")), [])
        with mock.patch.object(access, "locked", side_effect=full):
            self.assertEqual(self.auth.authenticate(secret, "a"), token_id)

    @unittest.skipIf(os.geteuid() == 0, "root can write anywhere")
    def test_a_read_only_state_directory_does_not_fail_authentication(self):
        token_id, secret, _ = self.pair()
        self.auth.authenticate(secret, "a")  # the lock file exists
        directory = self.auth.tokens_path.parent
        self.now = T0 + 20 * DAY
        os.chmod(directory, 0o500)
        try:
            self.assertEqual(self.auth.authenticate(secret, "a"), token_id)
        finally:
            os.chmod(directory, 0o700)
        self.assertEqual(self.stored(token_id)["expires"], T0 + 30 * DAY)


class PausedTests(unittest.TestCase):
    def test_a_paused_worker_records_the_use_and_renews_nothing(self):
        later = access.touched(entry(), T0 + 20 * DAY, "10.0.0.5", extend=False)[0]
        self.assertEqual(later["expires"], T0 + 30 * DAY)
        self.assertEqual(later["last_used"], T0 + 20 * DAY)


class LiveWorkerTests(WorkerCase):
    """The same through a real worker and the real command line."""

    def setUp(self):
        super().setUp()
        self.auth = self.server.auth

    def client(self, **code):
        """Pair as `runthere pair` does: the client, what it printed, the token's ID."""
        errors = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(errors):
            status = cli.main(["pair", "--ip", "127.0.0.1",
                               "--port", str(self.server.server_address[1]),
                               "--code", self.auth.create_code(**code)])
        self.assertEqual(status, 0, errors.getvalue())
        self.assertNotIn("rt_", out.getvalue() + errors.getvalue())
        worker = cli.Worker(cli.resolve_token(None))
        return worker, errors.getvalue(), list(self.auth.list_tokens())[-1]

    def change(self, token_id: str, **fields) -> None:
        tokens = self.auth.list_tokens()
        tokens[token_id].update(fields)
        store.write_json(self.auth.tokens_path, tokens)

    def command(self, *argv):
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            status = cli.main(list(argv))
        return status, out.getvalue(), errors.getvalue()

    def test_pairing_shows_both_dates_and_use_renews_over_the_wire(self):
        worker, said, token_id = self.client()
        stored = self.auth.list_tokens()[token_id]
        cap = local_date(stored["hard_expires"])
        self.assertIn(f"ends after 30 days without use, at the latest {cap}", said)
        self.change(token_id, expires=time.time() + 10 * DAY, last_used=None)
        lifetime = worker.status()["token"]
        self.assertGreater(lifetime["expires"], time.time() + 29 * DAY)
        self.assertEqual(lifetime["hard_expires"], stored["hard_expires"])
        self.assertEqual(self.auth.list_tokens()[token_id]["last_from"], "127.0.0.1")

        (self.server.control.flags).mkdir(exist_ok=True)
        self.server.control.pause()
        self.change(token_id, expires=time.time() + 10 * DAY, last_used=None)
        self.assertLess(worker.status()["token"]["expires"], time.time() + 11 * DAY)

    def test_no_renew_says_a_fixed_date(self):
        worker, said, token_id = self.client(renew=False)
        self.assertIn(f"ends on {local_date(self.auth.list_tokens()[token_id]['expires'])}", said)
        self.assertIsNone(worker.status()["token"]["hard_expires"])

    def test_check_shows_when_access_ends_and_warns(self):
        _, _, token_id = self.client()
        status, out, _ = self.command("check")
        self.assertEqual(status, 0)
        self.assertIn("your access: until ", out)
        self.assertNotIn("Warning:", out)
        end = time.time() + 3 * DAY
        self.change(token_id, expires=end, hard_expires=end, last_used=time.time())
        status, out, _ = self.command("check")
        self.assertIn("Warning: access to this worker ends " + local_date(end), out)

    def test_run_warns_near_the_end_and_is_quiet_otherwise(self):
        _, _, token_id = self.client()
        argv = ("run", "--detach", "--json", "--dir", str(self.project), "--", "true")
        status, out, said = self.command(*argv)
        self.assertEqual(status, 0, said)
        self.assertNotIn("access to this worker ends", said)
        self.assertNotIn("token", json.loads(out.splitlines()[-1])["data"])
        end = time.time() + 3 * DAY
        self.change(token_id, expires=end, hard_expires=end, last_used=time.time())
        status, out, said = self.command(*argv)
        self.assertIn("access to this worker ends " + local_date(end), said)
        self.assertEqual(json.loads(out.splitlines()[-1])["data"]["token"]["expires"], end)


class RevokeArgumentTests(unittest.TestCase):
    def _run_revoke(self, home: Path, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(home)}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["revoke", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_revoke_requires_one_way_to_choose_tokens(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            server_dir = home / "server"
            server_dir.mkdir(parents=True)
            auth = WorkerAuth(server_dir)
            token_id, secret, _ = auth.issue("laptop")
            code_value = auth.create_code(120)

            for argv in ((), (token_id, "--all"), (token_id, "--expired"), ("--all", "--expired")):
                with self.subTest(argv=argv):
                    code, _, err = self._run_revoke(home, *argv)
                    self.assertEqual(code, 125)
                    self.assertIn("give token IDs, --expired or --all", err)

            # Tokens must remain valid and the waiting pairing code must stay open.
            self.assertEqual(auth.authenticate(secret), token_id)
            self.assertEqual(len(auth.list_tokens()), 1)
            self.assertTrue(auth.pairing_path.is_file())
            nonce = secrets.token_hex(16)
            proof = security.pairing_proof("client", code_value, FINGERPRINT, nonce)
            redeemed = auth.redeem(proof, nonce, FINGERPRINT, "second")
            self.assertTrue(redeemed["token_id"])

    def test_several_ids_and_an_unknown_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary).resolve()
            (home / "server").mkdir(parents=True)
            auth = WorkerAuth(home / "server")
            first, second, kept = (auth.issue(name)[0] for name in ("one", "two", "three"))
            code, _, err = self._run_revoke(home, first, "nope", second, first)
            self.assertEqual(code, 125)
            self.assertIn("no token with ID nope", err)
            for token_id in (first, second):
                self.assertEqual(err.count(f"Revoked {token_id}."), 1)
            self.assertEqual(list(auth.list_tokens()), [kept])


if __name__ == "__main__":
    unittest.main()
