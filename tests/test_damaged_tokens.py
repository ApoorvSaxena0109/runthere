"""A damaged tokens.json, a failing save and an unwritable event line must not cost a
connection, a pairing code or a healthy job. A reply that is not runthere's is explained."""

from __future__ import annotations

import contextlib
import io
import os
import secrets
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, auth as auth_module, cli, client, security, server
from runthere.auth import DamagedTokens, WorkerAuth

FINGERPRINT = "ab" * 32


def proof_for(code: str) -> tuple:
    nonce = secrets.token_hex(16)
    return security.pairing_proof("client", code, FINGERPRINT, nonce), nonce


class DamagedTokenListTests(WorkerCase):
    def damage(self, text: str = '{"ab') -> None:
        self.server.auth.tokens_path.write_text(text)

    def test_a_request_is_answered_with_what_is_wrong_not_dropped(self):
        worker = self.worker()
        self.damage()
        with self.assertRaises(RunthereError) as caught:
            worker.status()
        self.assertIn("damaged", str(caught.exception))
        self.assertNotIn("cannot reach", str(caught.exception))
        self.assertEqual(caught.exception.kind, "busy")

    def test_json_that_is_not_a_list_of_tokens_is_damage_too(self):
        worker = self.worker()
        for text in ("[]", "null", '{"ab": 3}', '{"ab": {"hash": 5}}'):
            with self.subTest(text=text):
                self.damage(text)
                with self.assertRaisesRegex(RunthereError, "damaged"):
                    worker.status()

    def test_a_running_job_is_not_failed_by_a_damaged_list(self):
        worker = self.worker()
        job = worker.submit(self.project, ["sleep", "3"]).job
        self.wait(worker, job["id"], states={"running"})
        good = self.server.auth.tokens_path.read_text()
        self.damage()
        time.sleep(2.5)  # the runner looks at the tokens every second
        self.server.auth.tokens_path.write_text(good)
        done = self.wait(worker, job["id"])
        self.assertEqual((done["state"], done["exit_code"]), ("succeeded", 0))

    def test_the_checks_that_end_things_say_keep_while_the_list_is_damaged(self):
        auth = self.server.auth
        token_id = auth.issue("x")[0]
        self.damage()
        self.assertTrue(auth.exists(token_id))
        self.assertTrue(auth.is_active(token_id))
        self.assertTrue(auth.store_exists("anything"))
        self.assertTrue(auth.keeps_cache("anything"))
        with self.assertRaises(DamagedTokens):
            auth.authenticate("secret")


class OwnerCommandTests(unittest.TestCase):
    def run_cli(self, home: Path, *argv: str) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(home)}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        (self.home / "server").mkdir()
        self.auth = WorkerAuth(self.home / "server")
        self.auth.issue("laptop")
        self.auth.tokens_path.write_text('{"ab')

    def test_tokens_and_revoke_say_the_list_is_damaged_and_how_to_go_on(self):
        for argv in (("tokens",), ("revoke", "ab"), ("revoke", "--expired")):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(self.home, *argv)
                self.assertEqual(code, 125)
                self.assertIn("damaged", err)
                self.assertIn("revoke --all", err)
                self.assertNotIn("Traceback", err)
                self.assertNotIn("internal error", err)

    def test_revoke_all_discards_a_damaged_list(self):
        code, out, err = self.run_cli(self.home, "revoke", "--all")
        self.assertEqual(code, 0, err)
        self.assertFalse(self.auth.tokens_path.exists())
        self.assertEqual(self.auth.list_tokens(), {})
        self.assertIn("pair again", out + err)


class PairingSaveTests(WorkerCase):
    def test_a_failed_save_keeps_the_code_and_leaves_no_token(self):
        auth = self.server.auth
        code = auth.create_code()
        proof, nonce = proof_for(code)
        with mock.patch.object(auth_module, "write_json", side_effect=OSError(28, "full")), \
                self.assertRaises(OSError):
            auth.redeem(proof, nonce, FINGERPRINT, "laptop", identity="cd" * 32)
        self.assertEqual(auth.list_tokens(), {})
        self.assertTrue(auth.pairing_path.is_file())
        self.assertTrue(auth.redeem(proof, nonce, FINGERPRINT, "laptop")["token_id"])
        self.assertFalse(auth.pairing_path.exists())

    def test_a_damaged_list_does_not_use_up_the_code(self):
        auth = self.server.auth
        code = auth.create_code()
        auth.tokens_path.write_text("{")
        proof, nonce = proof_for(code)
        with self.assertRaises(DamagedTokens):
            auth.redeem(proof, nonce, FINGERPRINT, "laptop")
        self.assertTrue(auth.pairing_path.is_file())

    def test_the_client_is_told_when_the_worker_cannot_save(self):
        code = self.server.auth.create_code()
        with mock.patch.object(auth_module, "write_json", side_effect=OSError(28, "full")), \
                self.assertRaises(RunthereError) as caught:
            client.pair("127.0.0.1", self.server.server_address[1], code, "test")
        self.assertIn("could not save", str(caught.exception))
        self.assertIn("try again", str(caught.exception))
        self.assertTrue(self.server.auth.pairing_path.is_file())
        token, _ = client.pair("127.0.0.1", self.server.server_address[1], code, "test")
        self.assertTrue(token)


class EventLineTests(WorkerCase):
    def test_pairing_succeeds_when_the_event_line_cannot_be_written(self):
        code = self.server.auth.create_code()
        with mock.patch.object(server, "print", side_effect=OSError(28, "full"), create=True):
            token, _ = client.pair("127.0.0.1", self.server.server_address[1], code, "test")
        self.assertEqual(len(self.server.auth.list_tokens()), 1)
        self.assertTrue(token)

    def test_a_request_is_answered_when_the_event_line_cannot_be_written(self):
        worker = self.worker()
        job = worker.submit(self.project, ["true"]).job
        self.wait(worker, job["id"])
        with mock.patch.object(server, "print", side_effect=OSError(28, "full"), create=True):
            worker.cancel(job["id"])  # finished: nothing to cancel, but it must still reply
            self.assertEqual(worker.job(job["id"])["id"], job["id"])


class NotARunthereWorkerTests(unittest.TestCase):
    def serve(self, reply: bytes) -> int:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        cert, key, _ = security.ensure_certificate(Path(temporary.name))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        self.addCleanup(listener.close)

        def answer() -> None:
            while True:
                try:
                    plain, _ = listener.accept()
                except OSError:
                    return
                with contextlib.suppress(OSError, ssl.SSLError):
                    with context.wrap_socket(plain, server_side=True) as tls:
                        tls.recv(65536)
                        tls.sendall(reply)

        threading.Thread(target=answer, daemon=True).start()
        return listener.getsockname()[1]

    def test_an_answer_that_is_not_a_pairing_reply_is_explained(self):
        for body in (b"hello", b"[]", b"null", b"3"):
            with self.subTest(body=body):
                port = self.serve(b"HTTP/1.0 200 OK\r\nContent-Length: %d\r\n\r\n%s"
                                  % (len(body), body))
                with self.assertRaises(RunthereError) as caught:
                    client.pair("127.0.0.1", port, "ABCD-EFGH", "test")
                self.assertIn("did not answer like a runthere worker", str(caught.exception))
                self.assertIn("port", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
