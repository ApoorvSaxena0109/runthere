"""Choosing among a worker's addresses, with Tailscale only where it can work. Loopback only."""

import contextlib
import io
import socket
import threading
import unittest
from unittest import mock

from workercase import WorkerCase

from runthere import RunthereError, Unreachable, cli, route
from helpers import free_port


def invoke(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class Silent:
    """A listener that accepts connections and never says anything."""

    def __init__(self, case: unittest.TestCase):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(0.1)
        self.port = self.listener.getsockname()[1]
        self.held, self.done = [], False
        thread = threading.Thread(target=self._accept, daemon=True)
        thread.start()
        case.addCleanup(self.close)

    def _accept(self):
        while not self.done:
            try:
                self.held.append(self.listener.accept()[0])
            except OSError:
                pass

    def close(self):
        self.done = True
        for held in self.held:
            held.close()
        self.listener.close()


class AddressTests(unittest.TestCase):
    def test_which_addresses_are_tailscale(self):
        for host in ("100.97.72.57", "100.64.0.1", "100.127.255.254", "box.tail1234.ts.net",
                     "BOX.TAIL1234.TS.NET."):
            self.assertTrue(route.is_tailscale(host), host)
        for host in ("192.168.18.3", "10.0.0.5", "100.63.255.255", "100.128.0.1", "127.0.0.1",
                     "ts.net.example.com", "mac.local", "not an address"):
            self.assertFalse(route.is_tailscale(host), host)

    def test_a_computer_with_tailscale_is_told_by_its_own_addresses(self):
        self.assertTrue(route.have_tailscale(["192.168.1.2", "100.99.110.79"]))
        self.assertFalse(route.have_tailscale(["192.168.1.2", "172.16.9.5"]))
        self.assertFalse(route.have_tailscale([]))

    def test_tailscale_goes_first_where_it_runs_and_is_left_out_where_it_does_not(self):
        both = [("192.168.18.3", 7722), ("100.97.72.57", 7722), ("10.0.0.9", 7722)]
        usable, skipped = route.order(both, True)
        self.assertEqual(usable, [("100.97.72.57", 7722), ("192.168.18.3", 7722), ("10.0.0.9", 7722)])
        self.assertEqual(skipped, [])
        usable, skipped = route.order(both, False)
        self.assertEqual(usable, [("192.168.18.3", 7722), ("10.0.0.9", 7722)])
        self.assertEqual(skipped, [("100.97.72.57", 7722)])


class ChooseTests(unittest.TestCase):
    def test_the_first_address_that_answers_is_used(self):
        states = {"192.168.18.3": "unreachable", "100.97.72.57": "ok"}
        said = []
        found = route.choose([("192.168.18.3", 7722), ("100.97.72.57", 7722)], True,
                             probe=lambda host, port: states[host], say=said.append)
        self.assertEqual(found, ("100.97.72.57", 7722))
        self.assertEqual(said, ["runthere: trying 100.97.72.57 port 7722 ..."])

    def test_a_later_address_is_tried_when_an_earlier_one_does_not_answer(self):
        states = {"192.168.18.3": "unreachable", "10.0.0.9": "ok"}
        found = route.choose([("192.168.18.3", 7722), ("10.0.0.9", 7722)], False,
                             probe=lambda host, port: states[host])
        self.assertEqual(found, ("10.0.0.9", 7722))

    def test_nothing_answering_says_why_for_each_address(self):
        states = {"192.168.18.3": "unreachable", "10.0.0.9": "silent", "10.0.0.10": "refused",
                  "10.0.0.11": "other"}
        with self.assertRaises(Unreachable) as caught:
            route.choose([(host, 7722) for host in states], False,
                         probe=lambda host, port: states[host])
        text = str(caught.exception)
        self.assertIn("192.168.18.3 port 7722: no answer: that address is probably on another network", text)
        self.assertIn("paused", text)
        self.assertIn("nothing is listening on port 7722", text)
        self.assertIn("not like a runthere worker", text)

    def test_a_tailscale_address_without_tailscale_here_says_how_to_get_it(self):
        with self.assertRaises(Unreachable) as caught:
            route.choose([("192.168.18.3", 7722), ("100.97.72.57", 7722)], False,
                         probe=lambda host, port: "unreachable")
        text = str(caught.exception)
        self.assertIn("100.97.72.57: a Tailscale address", text)
        self.assertIn("sign in with the same account", text)

    def test_only_tailscale_addresses_and_no_tailscale_is_a_usage_error(self):
        probed = []
        with self.assertRaises(RunthereError) as caught:
            route.choose([("100.97.72.57", 7722), ("100.97.72.58", 7722)], False,
                         probe=lambda host, port: probed.append(host) or "ok")
        self.assertEqual(caught.exception.kind, "usage")
        self.assertEqual(probed, [], "no connection to an address that cannot work")

    def test_advice_after_a_single_address_failed(self):
        tell = route.advice
        self.assertIn("Install it", tell("100.97.72.57", 7722, False, probe=lambda *a: "ok"))
        self.assertIn("fg", tell("10.0.0.9", 7722, False, probe=lambda *a: "silent"))
        self.assertIn("serve", tell("10.0.0.9", 7722, False, probe=lambda *a: "refused"))
        self.assertIn("Tailscale address", tell("192.168.1.2", 7722, True, probe=lambda *a: "unreachable"))
        self.assertEqual(tell("100.97.72.57", 7722, True, probe=lambda *a: "unreachable"), "")


class StageTests(WorkerCase):
    def test_a_worker_completes_the_handshake(self):
        self.assertEqual(route.stage("127.0.0.1", self.server.server_address[1]), "ok")

    def test_a_closed_port_is_refused(self):
        self.assertEqual(route.stage("127.0.0.1", free_port()), "refused")

    def test_a_listener_that_never_answers_is_silent(self):
        silent = Silent(self)
        self.assertEqual(route.stage("127.0.0.1", silent.port, timeout=0.5), "silent")

    def test_something_that_is_not_tls_is_other(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def answer():
            connection, _ = listener.accept()
            connection.sendall(b"HTTP/1.0 200 OK\r\n\r\nhello")
            connection.close()
        threading.Thread(target=answer, daemon=True).start()
        self.assertEqual(route.stage("127.0.0.1", listener.getsockname()[1], timeout=2), "other")


class PairTests(WorkerCase):
    def pair(self, ip, *extra, tailscale=False):
        code = self.server.auth.create_code()
        addresses = ["100.99.110.79"] if tailscale else ["192.168.1.2"]
        with mock.patch.object(cli.system, "local_addresses", return_value=addresses):
            return invoke("pair", "--ip", ip, "--code", code, "--name", "box", *extra)

    def test_pairing_uses_the_first_address_that_answers(self):
        live = self.server.server_address[1]
        status, out, err = self.pair(f"127.0.0.1:{free_port()},127.0.0.1:{live}")
        self.assertEqual(status, 0, err)
        self.assertIn(f"trying 127.0.0.1 port {live}", err)
        self.assertIn("Paired.", err + out)

    def test_a_tailscale_address_is_skipped_without_tailscale_here(self):
        live = self.server.server_address[1]
        status, out, err = self.pair(f"100.97.72.57:{live},127.0.0.1:{live}")
        self.assertEqual(status, 0, err)
        self.assertNotIn("100.97.72.57", err + out)
        self.assertIn("Paired.", err + out)

    def test_nothing_answering_names_every_address(self):
        status, _, err = self.pair(f"127.0.0.1:{free_port()},127.0.0.1:{free_port()}")
        self.assertNotEqual(status, 0)
        self.assertIn("at any of its addresses", err)
        self.assertEqual(err.count("nothing is listening"), 2)

    def test_one_address_behaves_as_before_and_adds_a_hint_when_it_is_silent(self):
        silent = Silent(self)
        with mock.patch.object(route, "PROBE_SECONDS", 0.5), \
                mock.patch("runthere.client.PinnedConnection.connect",
                           side_effect=socket.timeout("handshake timed out")):
            status, _, err = self.pair(f"127.0.0.1:{silent.port}")
        self.assertNotEqual(status, 0)
        self.assertIn("paused", err)


class HintTests(unittest.TestCase):
    def test_serve_shows_one_command_for_both_networks_when_tailscale_is_there(self):
        lines = "\n".join(cli.serve_hints("0.0.0.0", ["192.168.18.3", "100.97.72.57"], 7722))
        self.assertIn("runthere pair --ip 192.168.18.3,100.97.72.57", lines)
        self.assertIn("Tailscale", lines)

    def test_serve_is_unchanged_without_tailscale(self):
        lines = "\n".join(cli.serve_hints("0.0.0.0", ["192.168.18.3", "10.0.0.9"], 7722))
        self.assertIn("runthere pair --ip 192.168.18.3\n", lines + "\n")
        self.assertNotIn("Tailscale", lines)
        self.assertIn("use another one listed above", lines)

    def test_a_port_other_than_the_default_is_in_the_command(self):
        lines = "\n".join(cli.serve_hints("0.0.0.0", ["192.168.18.3", "100.97.72.57"], 7733))
        self.assertIn("--ip 192.168.18.3,100.97.72.57 --port 7733", lines)


if __name__ == "__main__":
    unittest.main()
