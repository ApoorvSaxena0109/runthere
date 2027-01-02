"""What the worker does with requests that are too big, broken or revoked. Loopback only."""

import contextlib
import errno
import io
import json
import socket
import ssl
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, server
from runthere.client import pair


class RequestTests(WorkerCase):
    def connect(self) -> ssl.SSLSocket:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        raw = socket.create_connection(self.server.server_address[:2], timeout=30)
        secured = context.wrap_socket(raw)
        self.addCleanup(secured.close)
        return secured

    def reply(self, connection) -> bytes:
        received = b""
        with contextlib.suppress(OSError):
            while True:
                data = connection.recv(65536)
                if not data:
                    break
                received += data
        return received

    def test_headers_are_read_only_so_far_without_a_token(self):
        connection = self.connect()
        header = b"X-%d: " + b"a" * 6000 + b"\r\n"
        # Unfinished: the refusal must not wait for the rest.
        connection.sendall(b"GET /v1/status HTTP/1.0\r\n" + b"".join(header % n for n in range(4)))
        connection.settimeout(8)
        self.assertIn(b" 431 ", connection.recv(65536).split(b"\r\n")[0])

    def test_a_broken_address_gets_a_reply_and_no_traceback(self):
        connection = self.connect()
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            connection.sendall(b"GET http://[ HTTP/1.0\r\n\r\n")
            received = self.reply(connection)
        self.assertIn(b" 400 ", received.split(b"\r\n")[0])
        self.assertNotIn("Traceback", errors.getvalue())

    def test_an_unexpected_failure_is_one_line(self):
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            try:
                raise KeyError("odd\x1b[2J")
            except KeyError:
                self.server.handle_error(None, ("127.0.0.1", 1))
        self.assertEqual(printed.getvalue().count("\n"), 1)
        self.assertIn("request failed: KeyError", printed.getvalue())
        self.assertNotIn("\x1b", printed.getvalue())

    def test_a_failure_of_the_worker_is_told_as_one(self):
        """Not as a worker that cannot be reached, whose firewall should be checked."""
        worker = self.worker()
        full = OSError(errno.ENOSPC, "No space left on device")
        for failure in (KeyError("private\x1b[2J"), full, PermissionError(13, "denied", "/w/jobs")):
            with self.subTest(failure=failure), \
                    mock.patch.object(self.server.jobs, "list", side_effect=failure), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                with self.assertRaises(RunthereError) as raised:
                    worker.jobs()
            said = str(raised.exception)
            self.assertIn("something went wrong on the worker", said)
            self.assertNotIn("firewall", said)
            self.assertNotIn("private", said)  # the details are its owner's
            self.assertEqual(printed.getvalue().count("request failed"), 1)
        self.assertEqual(worker.jobs(), [])

    def test_a_failure_after_the_job_was_made_leads_to_that_job(self):
        (self.project / "a").write_text("x")
        worker = self.worker()
        create = self.server.jobs.create

        def made_then_failed(*args, **options):
            create(*args, **options)
            raise KeyError("odd")

        with mock.patch.object(self.server.jobs, "create", made_then_failed), \
                contextlib.redirect_stdout(io.StringIO()):
            job = worker.submit(self.project, ["true"]).job
        self.assertEqual([listed["id"] for listed in worker.jobs()], [job["id"]])

    def test_a_worker_that_fails_to_take_a_job_was_reached(self):
        worker = self.worker()
        with mock.patch.object(self.server.jobs, "create", side_effect=KeyError("odd")), \
                contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaises(RunthereError) as raised:
            worker.submit(self.project, ["true"])
        self.assertIn("closed it without an answer", str(raised.exception))
        self.assertNotIn("firewall", str(raised.exception))

    def test_a_damaged_pairing_file_counts_as_no_code(self):
        host, port = self.server.server_address[:2]
        folder = self.server.auth.pairing_path.parent
        for text in ("{{{", "", "[1]", '{"expires": 99999999999}', '{"expires": "x", "code": 5}',
                     '{"expires": 99999999999, "code": "AAAA-AAAA", "attempts_left": "x"}'):
            for name in ("pairing.json", self.server.auth.ended_path.name):
                (folder / name).write_text(text)
            with self.subTest(text=text), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RunthereError, "no active pairing code; run `runthere code`"):
                    pair(host, port, "AAAA-AAAA", "me")
        code = self.server.auth.create_code()
        self.assertTrue(pair(host, port, code, "me")[0])

    def test_revoking_closes_a_request_that_is_still_being_sent(self):
        worker = self.worker()
        connection = self.connect()
        connection.sendall(b"POST /v1/echo HTTP/1.0\r\nContent-Length: 1000\r\n"
                           b"Authorization: Bearer " + worker.secret.encode() + b"\r\n\r\nx")
        deadline = time.monotonic() + 10
        while not self.server.live and time.monotonic() < deadline:
            time.sleep(0.05)
        token_id = next(iter(self.server.auth.list_tokens()))
        with mock.patch.object(server, "REVOKED_GRACE_SECONDS", 0):
            self.server.auth.revoke(token_id)
            connection.settimeout(15)
            started = time.monotonic()
            received = self.reply(connection)
        self.assertLess(time.monotonic() - started, 12)
        self.assertNotIn(b" 200 ", received)

    def test_a_valid_token_keeps_its_connection(self):
        worker = self.worker()
        with mock.patch.object(server, "REVOKED_GRACE_SECONDS", 0):
            connection = self.connect()
            connection.sendall(b"POST /v1/echo HTTP/1.0\r\nContent-Length: 2\r\n"
                               b"Authorization: Bearer " + worker.secret.encode() + b"\r\n\r\nx")
            time.sleep(2.5)
            connection.sendall(b"y")
            received = self.reply(connection)
        self.assertEqual(json.loads(received.partition(b"\r\n\r\n")[2]), {"bytes": 2})


if __name__ == "__main__":
    unittest.main()
