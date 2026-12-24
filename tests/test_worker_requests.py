"""What the worker does with requests that are too big, broken or revoked. Loopback only."""

import contextlib
import io
import json
import socket
import ssl
import time
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import server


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
