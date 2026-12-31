"""Finding a worker again after its address changed. Loopback only."""

import contextlib
import io
import json
import socket
import ssl
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, cli, reach, security
from runthere.client import Unreachable, Worker
from helpers import free_port


def invoke(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class Stranger:
    """A TLS server with a certificate of its own that keeps everything it is sent."""

    def __init__(self, case: unittest.TestCase):
        temporary = tempfile.TemporaryDirectory()
        case.addCleanup(temporary.cleanup)
        certificate, key, self.fingerprint = security.ensure_certificate(Path(temporary.name))
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate, key)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(0.1)
        self.port = self.listener.getsockname()[1]
        self.received, self.visits, self.done = b"", 0, False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        case.addCleanup(self.close)

    def serve(self):
        while not self.done:
            try:
                connection = self.listener.accept()[0]
            except socket.timeout:
                continue
            with contextlib.suppress(OSError), connection:
                connection.settimeout(2)
                with self.context.wrap_socket(connection, server_side=True) as secured:
                    self.visits += 1
                    self.received += secured.recv(4096)

    def close(self):
        self.done = True
        self.thread.join(5)
        self.listener.close()


class ReachCase(WorkerCase):
    def setUp(self):
        super().setUp()
        self.port = self.server.server_address[1]
        self.token = self.worker_token()
        self.secret = security.decode_token(self.token)["secret"]
        self.fingerprint = self.server.fingerprint

    def worker_token(self) -> str:
        secret = self.worker().secret
        return security.encode_token("127.0.0.1", self.port, self.server.fingerprint, secret)

    def token_at(self, port: int, host: str = "127.0.0.1") -> str:
        return security.encode_token(host, port, self.fingerprint, self.secret)

    def addresses(self) -> list:
        return [port for _, port in reach.saved(cli.load_hosts()["hosts"]["box"])]


class FailoverTests(ReachCase):
    def test_another_saved_address_is_used_and_reported(self):
        moved = []
        worker = Worker(self.token, addresses=[("127.0.0.1", free_port()),
                                               ("127.0.0.1", self.port)],
                        on_move=lambda *found: moved.append(found))
        self.assertIn("slots", worker.status())
        self.assertIn("slots", worker.status())
        self.assertEqual(moved, [("127.0.0.1", self.port)])
        self.assertEqual((worker.host, worker.port), ("127.0.0.1", self.port))

    def test_a_stranger_gets_a_handshake_and_nothing_else(self):
        stranger = Stranger(self)
        worker = Worker(self.token, addresses=[("127.0.0.1", stranger.port),
                                               ("127.0.0.1", self.port)])
        self.assertIn("slots", worker.status())
        stranger.close()
        self.assertEqual((stranger.visits, stranger.received), (1, b""))

    def test_a_stranger_at_the_first_address_and_no_worker_is_a_certificate_error(self):
        stranger = Stranger(self)
        worker = Worker(self.token, addresses=[("127.0.0.1", stranger.port),
                                               ("127.0.0.1", free_port())], hint="HINT")
        with self.assertRaises(RunthereError) as caught:
            worker.status()
        self.assertEqual(caught.exception.kind, "certificate")
        self.assertIn("HINT", str(caught.exception))
        stranger.close()
        self.assertEqual(stranger.received, b"")

    def test_a_stranger_at_a_spare_address_is_only_unreachable(self):
        stranger = Stranger(self)
        dead = free_port()
        worker = Worker(self.token, addresses=[("127.0.0.1", dead), ("127.0.0.1", stranger.port)],
                        hint="HINT")
        with self.assertRaises(Unreachable) as caught:
            worker.status()
        text = str(caught.exception)
        for part in (str(dead), str(stranger.port), "HINT"):
            self.assertIn(part, text)

    def test_an_explicit_address_is_used_alone(self):
        worker = Worker(self.token, f"127.0.0.1:{free_port()}",
                        addresses=[("127.0.0.1", self.port)], hint="HINT")
        with self.assertRaises(Unreachable) as caught:
            worker.status()
        self.assertNotIn("HINT", str(caught.exception))


class SavedAddressTests(ReachCase):
    def test_a_command_finds_the_worker_and_remembers_where(self):
        dead = free_port()
        cli.save_host("box", self.token_at(dead))
        with cli.changing_hosts() as config:
            config["hosts"]["box"]["addresses"].append(["127.0.0.1", self.port])
        code, _, err = invoke("jobs")
        self.assertEqual(code, 0, err)
        self.assertIn(f"answers at 127.0.0.1:{self.port} now", err)
        self.assertEqual(self.addresses(), [self.port, dead])
        self.assertNotIn("answers at", invoke("jobs")[2])

    def test_setting_showing_and_resetting(self):
        dead = free_port()
        cli.save_host("box", self.token_at(dead))
        self.assertIn("runthere find box", invoke("jobs")[2])
        code, _, err = invoke("address", "box", f"127.0.0.1:{self.port}")
        self.assertEqual(code, 0, err)
        self.assertIn("answers there", err)
        self.assertEqual(invoke("address", "box")[1], f"127.0.0.1:{self.port}\n")
        self.assertEqual(invoke("jobs")[0], 0)
        listed = json.loads(invoke("hosts", "--json")[1])["data"]["hosts"][0]
        self.assertEqual((listed["port"], listed["addresses"]),
                         (self.port, [f"127.0.0.1:{self.port}"]))
        self.assertEqual(invoke("address", "box", "--reset")[0], 0)
        self.assertEqual(self.addresses(), [dead])

    def test_an_address_nobody_answers_at_is_saved_all_the_same(self):
        cli.save_host("box", self.token)
        dead = free_port()
        code, _, err = invoke("address", "box", f"127.0.0.1:{dead}", f"127.0.0.1:{self.port}")
        self.assertEqual(code, 0, err)
        self.assertIn("saved all the same", err)
        self.assertEqual(self.addresses(), [dead, self.port])

    def test_the_address_of_another_machine_is_not_saved(self):
        stranger = Stranger(self)
        cli.save_host("box", self.token)
        code, _, err = invoke("address", "box", f"127.0.0.1:{stranger.port}")
        self.assertEqual(code, cli.EXIT_RUNTHERE_ERROR)
        self.assertIn("Nothing was saved", err)
        self.assertEqual(self.addresses(), [self.port])

    def test_bad_input(self):
        cli.save_host("box", self.token)
        for argv in (("address", "nobody"), ("address", "box", "a b"), ("address", "box", "u@h"),
                     ("address", "box", "h:99999"), ("address", "box", "h", "--reset")):
            with self.subTest(argv=argv):
                self.assertNotEqual(invoke(*argv)[0], 0)
        self.assertEqual(self.addresses(), [self.port])

    def test_damaged_addresses_are_reported(self):
        cli.save_host("box", self.token)
        with cli.changing_hosts() as config:
            config["hosts"]["box"]["addresses"] = [["127.0.0.1", "80"]]
        config = cli.load_hosts()
        self.assertEqual((config["hosts"], list(config["damaged"])), ({}, ["box"]))
        with self.assertRaisesRegex(RunthereError, "damaged"):
            cli.require_host(config, "box")

    def test_an_entry_from_before_has_the_token_address(self):
        self.assertEqual(reach.saved({"token": self.token}), [("127.0.0.1", self.port)])


class FindTests(ReachCase):
    def setUp(self):
        super().setUp()
        # Never the real network of the machine the tests run on.
        patch = mock.patch("runthere.system.local_addresses", return_value=["127.0.0.1"])
        self.local_addresses = patch.start()
        self.addCleanup(patch.stop)

    def test_searching_a_network_for_the_certificate(self):
        cli.save_host("box", self.token_at(self.port, "127.0.0.6"))
        code, _, err = invoke("find", "box", "--network", "127.0.0.0/29")
        self.assertEqual(code, 0, err)
        self.assertIn(f"'box' is at 127.0.0.1:{self.port}", err)
        self.assertEqual(cli.load_hosts()["hosts"]["box"]["addresses"][0], ["127.0.0.1", self.port])

    def test_a_saved_address_that_answers_needs_no_search(self):
        cli.save_host("box", self.token)
        code, _, err = invoke("find")
        self.assertEqual(code, 0, err)
        self.assertNotIn("looking for", err)

    def test_another_machine_is_not_taken_for_the_worker(self):
        stranger = Stranger(self)
        cli.save_host("box", self.token_at(stranger.port))
        code, _, err = invoke("find", "box", "--network", "127.0.0.1/32")
        self.assertEqual(code, cli.EXIT_RUNTHERE_ERROR)
        self.assertIn("was not found", err)
        stranger.close()
        self.assertEqual(stranger.received, b"")
        self.assertEqual(self.addresses(), [stranger.port])

    def test_without_a_network_to_search(self):
        cli.save_host("box", self.token_at(free_port()))
        code, _, err = invoke("find", "box")
        self.assertEqual(code, cli.EXIT_RUNTHERE_ERROR)
        self.assertIn("--network", err)
        self.local_addresses.assert_called_once_with(every_interface=False)

    def test_only_small_private_networks_are_searched(self):
        cli.save_host("box", self.token)
        for given in ("8.8.8.0/24", "10.0.0.0/8", "100.64.0.0/24", "fd00::/120", "home"):
            with self.subTest(network=given):
                code, _, err = invoke("find", "box", "--network", given)
                self.assertEqual(code, cli.EXIT_RUNTHERE_ERROR, err)
                self.assertNotIn("looking for", err)

    def test_the_networks_around_this_machine(self):
        found = reach.nearby(["192.168.1.20", "127.0.0.1", "8.8.8.8", "name.local",
                              "192.168.1.90", "10.2.3.4"])
        self.assertEqual([str(block) for block in found], ["192.168.1.0/24", "10.2.3.0/24"])


class DefaultAddressTests(unittest.TestCase):
    def token(self, host: str) -> str:
        return security.encode_token(host, 7722, "f" * 64, "s")

    def test_the_local_name_is_a_spare(self):
        self.assertEqual(reach.defaults(self.token("192.168.1.5"), "tower"),
                         [("192.168.1.5", 7722), ("tower.local", 7722)])
        self.assertEqual(reach.defaults(self.token("192.168.1.5"), "Tower.local")[1][0],
                         "Tower.local")

    def test_not_through_a_tunnel_nor_from_a_strange_name(self):
        for host, hostname in (("127.0.0.1", "tower"), ("192.168.1.5", "a b"),
                               ("192.168.1.5", "tower.example.com"), ("192.168.1.5", "localhost"),
                               ("192.168.1.5", None), ("192.168.1.5", 7)):
            with self.subTest(host=host, hostname=hostname):
                self.assertEqual(reach.defaults(self.token(host), hostname), [(host, 7722)])


if __name__ == "__main__":
    unittest.main()
