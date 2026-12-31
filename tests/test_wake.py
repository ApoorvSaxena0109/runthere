"""Wake-on-LAN: the packet, the addresses, saving a worker's MACs and the commands. Loopback only."""

import contextlib
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import free_port
from workercase import WorkerCase

from runthere import RunthereError, cli, hosts, security, system, wake
from runthere.auth import WorkerAuth
from runthere.client import pair
from runthere.server import WorkerServer

MAC = "3c:22:fb:12:34:56"
OTHER_MAC = "a4:83:e7:00:11:22"


def invoke(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class Receiver:
    """A UDP socket on loopback, standing in for the sleeping computer's network card."""

    def __init__(self, case: unittest.TestCase):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        case.addCleanup(self.sock.close)

    def packets(self, count: int = 1) -> list:
        return [self.sock.recvfrom(2048)[0] for _ in range(count)]


class MacTests(unittest.TestCase):
    def test_the_three_usual_spellings_give_one_form(self):
        for given in ("3c:22:fb:12:34:56", "3C:22:FB:12:34:56", "3c-22-fb-12-34-56",
                      "3C-22-FB-12-34-56", "3c22.fb12.3456", "3C22.FB12.3456", "  3c:22:fb:12:34:56\n"):
            self.assertEqual(wake.parse_mac(given), MAC, given)

    def test_anything_else_is_refused_in_plain_words(self):
        for given in ("", "3c:22:fb:12:34", "3c:22:fb:12:34:56:78", "3c:22:fb:12:34:5g",
                      "3c:22-fb:12-34:56", "3c22fb123456", "3c:22:fb:12:34:5", "3c22.fb12.345",
                      "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "0000.0000.0000", None, 5,
                      ["3c:22:fb:12:34:56"]):
            with self.subTest(given=given):
                with self.assertRaises(RunthereError) as caught:
                    wake.parse_mac(given)
                self.assertEqual(caught.exception.kind, "usage")
                self.assertIn("MAC address", str(caught.exception))
                self.assertFalse(wake.valid_mac(given))

    def test_a_list_from_a_worker_or_a_file_is_cleaned_not_refused(self):
        self.assertEqual(wake.clean_macs([MAC.upper(), "junk", 7, None, MAC, OTHER_MAC]),
                         [MAC, OTHER_MAC])
        for given in (None, "3c:22:fb:12:34:56", {"a": 1}, 5, [], [[MAC]]):
            self.assertEqual(wake.clean_macs(given), [], given)
        many = [f"3c:22:fb:12:34:{number:02x}" for number in range(40)]
        self.assertEqual(len(wake.clean_macs(many)), wake.MOST_ADDRESSES)


class PacketTests(unittest.TestCase):
    def test_the_magic_packet_is_six_ff_and_the_mac_sixteen_times(self):
        packet = wake.magic_packet(MAC)
        self.assertEqual(len(packet), 102)
        self.assertEqual(packet[:6], b"\xff" * 6)
        self.assertEqual(packet[6:], bytes.fromhex("3c22fb123456") * 16)
        self.assertEqual(wake.magic_packet("3C-22-FB-12-34-56"), packet)

    def test_it_is_sent_by_udp_and_arrives_whole(self):
        found = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(found.close)
        found.bind(("127.0.0.1", 0))
        found.settimeout(5)
        sent, failed = wake.send(wake.magic_packet(MAC),
                                 [("127.0.0.1", found.getsockname()[1])])
        self.assertEqual((sent, failed), (1, []))
        self.assertEqual(found.recvfrom(2048)[0], wake.magic_packet(MAC))

    def test_a_destination_that_fails_is_reported_and_the_others_still_get_it(self):
        found = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(found.close)
        found.bind(("127.0.0.1", 0))
        found.settimeout(5)
        sent, failed = wake.send(b"x", [("256.1.1.1", 9), ("127.0.0.1", found.getsockname()[1])])
        self.assertEqual(sent, 1)
        self.assertEqual(len(failed), 1)
        self.assertTrue(failed[0].startswith("256.1.1.1 port 9: "), failed)
        self.assertEqual(found.recvfrom(10)[0], b"x")

    def test_the_ports_are_9_and_7_unless_changed(self):
        self.assertEqual(wake.targets(["192.168.1.255", "255.255.255.255"]),
                         [("192.168.1.255", 9), ("192.168.1.255", 7),
                          ("255.255.255.255", 9), ("255.255.255.255", 7)])
        with mock.patch.object(wake, "PORTS", (4242,)):
            self.assertEqual(wake.targets(["127.0.0.1"]), [("127.0.0.1", 4242)])


class BroadcastTests(unittest.TestCase):
    def test_the_directed_broadcast_comes_from_the_local_netmask(self):
        # A /23: the worker is in the upper half, so a /24 guess would miss it.
        self.assertEqual(wake.broadcast_addresses(["192.168.15.9"], ["192.168.14.236/23"]),
                         ["192.168.15.255", "255.255.255.255"])
        self.assertEqual(wake.broadcast_addresses(["10.1.2.3"], ["10.0.0.5/8", "192.168.1.2/24"]),
                         ["10.255.255.255", "255.255.255.255"])

    def test_without_a_matching_network_a_24_is_guessed(self):
        self.assertEqual(wake.broadcast_addresses(["192.168.1.40"], []),
                         ["192.168.1.255", "255.255.255.255"])
        self.assertEqual(wake.broadcast_addresses(["192.168.1.40"], ["10.0.0.5/8", "junk"]),
                         ["192.168.1.255", "255.255.255.255"])

    def test_only_private_ipv4_addresses_count_and_each_broadcast_is_once(self):
        self.assertEqual(wake.broadcast_addresses(
            ["100.97.72.57", "8.8.8.8", "127.0.0.1", "169.254.1.1", "mac.local", "fe80::1"], []),
            ["255.255.255.255"])
        self.assertEqual(wake.broadcast_addresses(["192.168.1.40", "192.168.1.41"], []),
                         ["192.168.1.255", "255.255.255.255"])

    def test_where_the_worker_is_from_this_computers_networks(self):
        mine = ["192.168.1.5/24", "100.99.110.79/32"]
        self.assertEqual(wake.where(["192.168.1.40"], mine), "local")
        self.assertEqual(wake.where(["192.168.7.40"], mine), "away")
        self.assertEqual(wake.where(["100.97.72.57"], mine), "away")
        self.assertEqual(wake.where(["192.168.1.40"], []), "unknown")
        self.assertEqual(wake.where([], mine), "unknown")
        self.assertEqual(wake.where(["192.168.7.40", "192.168.1.40"], mine), "local")


class WaitTests(unittest.TestCase):
    def clock(self):
        self.now = 0.0
        return lambda: self.now

    def sleep(self, seconds):
        self.now += seconds

    def test_it_returns_where_the_worker_answers(self):
        asked = []

        def probe(host, port, timeout):
            asked.append((host, port))
            return "ok" if len(asked) >= 4 else "unreachable"

        said = []
        found = wake.wait_until_answers([("a", 1), ("b", 2)], 60, probe, said.append, self.sleep,
                                        self.clock())
        self.assertEqual(found, ("b", 2))
        self.assertEqual(asked, [("a", 1), ("b", 2), ("a", 1), ("b", 2)])
        self.assertEqual(self.now, wake.WAIT_STEP)

    def test_it_gives_up_when_the_time_is_over_and_says_how_far_it_got(self):
        said = []
        found = wake.wait_until_answers([("a", 1)], 25, lambda *_: "unreachable", said.append,
                                        self.sleep, self.clock())
        self.assertIsNone(found)
        self.assertEqual(self.now, 25)
        self.assertTrue(said and said[0].startswith("still waiting: "), said)
        self.assertLess(len(said), 5)

    def test_it_asks_once_even_when_there_is_no_time(self):
        asked = []
        found = wake.wait_until_answers([("a", 1)], 0, lambda *a: asked.append(a) or "refused",
                                        sleep=self.sleep, clock=self.clock())
        self.assertIsNone(found)
        self.assertEqual(len(asked), 1)


class SystemTests(unittest.TestCase):
    def make(self, root: Path, name: str, mac: str, kind="1", device=True, wireless=False):
        folder = root / name
        folder.mkdir()
        (folder / "address").write_text(mac + "\n")
        (folder / "type").write_text(kind + "\n")
        if device:
            (folder / "device").mkdir()
        if wireless:
            (folder / "wireless").mkdir()

    def test_only_physical_cards_are_listed_wired_first(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.make(root, "lo", "00:00:00:00:00:00", device=False)
            self.make(root, "docker0", "02:42:ac:11:00:01", device=False)
            self.make(root, "veth12ab", "aa:bb:cc:dd:ee:01", device=False)
            self.make(root, "br-1234", "aa:bb:cc:dd:ee:02", device=False)
            self.make(root, "tailscale0", "aa:bb:cc:dd:ee:03", kind="65534", device=False)
            self.make(root, "tun0", "aa:bb:cc:dd:ee:04", kind="65534", device=False)
            self.make(root, "wlan0", OTHER_MAC, wireless=True)
            self.make(root, "enp3s0", MAC)
            self.make(root, "eth9", "00:00:00:00:00:00")  # a card that reports no address
            self.make(root, "eth8", "not a mac")
            self.make(root, "ib0", "aa:bb:cc:dd:ee:05", kind="32")  # not Ethernet
            self.assertEqual(system.mac_addresses(root), [MAC, OTHER_MAC])

    def test_a_missing_or_unreadable_folder_gives_an_empty_list(self):
        with tempfile.TemporaryDirectory() as temporary:
            self.assertEqual(system.mac_addresses(Path(temporary) / "nothing"), [])

    def test_macos_hardware_ports(self):
        text = (
            "Hardware Port: Ethernet Adapter (en4)\nDevice: en4\nEthernet Address: 3C-22-FB-12-34-56\n\n"
            "Hardware Port: Wi-Fi\nDevice: en0\nEthernet Address: a4:83:e7:00:11:22\n\n"
            "Hardware Port: Thunderbolt Bridge\nDevice: bridge0\nEthernet Address: N/A\n\n"
            "Hardware Port: Bluetooth PAN\nDevice: en5\nEthernet Address: a4:83:e7:00:11:23\n\n"
            "VLAN Configurations\n===================\n")
        self.assertEqual(system.parse_hardware_ports(text),
                         [(MAC, False), (OTHER_MAC, True)])
        self.assertEqual(system.parse_hardware_ports(""), [])

    def test_macos_ifconfig_en_interfaces(self):
        text = ("lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
                "\tinet 127.0.0.1 netmask 0xff000000\n"
                "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
                f"\tether {OTHER_MAC}\n\tinet 192.168.1.20 netmask 0xffffff00 broadcast 192.168.1.255\n"
                "awdl0: flags=8943<UP> mtu 1484\n\tether 12:34:56:78:9a:bc\n"
                "bridge100: flags=8863<UP> mtu 1500\n\tether 12:34:56:78:9a:bd\n")
        self.assertEqual(system.parse_ether(text), [(OTHER_MAC, False)])

    def test_the_networks_of_this_computer_from_ip_and_ifconfig(self):
        ip = ("1: lo    inet 127.0.0.1/8 scope host lo\n"
              "2: enp3s0    inet 192.168.14.236/23 brd 192.168.15.255 scope global enp3s0\n"
              "3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0\n"
              "5: tailscale0    inet 100.99.110.79/32 scope global tailscale0\n")
        self.assertEqual(system.parse_networks(ip), ["192.168.14.236/23", "100.99.110.79/32"])
        mac = ("en0: flags=8863<UP> mtu 1500\n"
               "\tinet 10.0.5.20 netmask 0xfffff000 broadcast 10.0.15.255\n"
               "bridge100: flags=8863<UP> mtu 1500\n"
               "\tinet 192.168.2.1 netmask 0xffffff00 broadcast 192.168.2.255\n"
               "utun3: flags=8051<UP> mtu 1380\n\tinet 100.80.1.2 --> 100.80.1.2 netmask 0xffffffff\n")
        self.assertEqual(system.parse_networks(mac), ["10.0.5.20/20", "100.80.1.2/32"])
        old = "eth0      Link encap:Ethernet\n          inet addr:192.168.1.7  Bcast:192.168.1.255  Mask:255.255.255.0\n"
        self.assertEqual(system.parse_networks(old), ["192.168.1.7/24"])
        net_tools = "eth0: flags=4163<UP>  mtu 1500\n        inet 192.168.1.7  netmask 255.255.255.0  broadcast 192.168.1.255\n"
        self.assertEqual(system.parse_networks(net_tools), ["192.168.1.7/24"])
        self.assertEqual(system.parse_networks(""), [])


class HomeCase(unittest.TestCase):
    """A client with its own home folder."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("RUNTHERE_TOKEN", "RUNTHERE_ADDRESS", "RUNTHERE_HOST"):
            os.environ.pop(name, None)
        patch = mock.patch.object(system, "local_networks", lambda: ["192.168.1.5/24"])
        patch.start()
        self.addCleanup(patch.stop)


class SavedWakeTests(HomeCase):
    def token(self, port=7722):
        return security.encode_token("127.0.0.1", port, "00" * 32, "not-a-real-secret")

    def test_the_macs_are_saved_with_the_worker_and_read_back(self):
        hosts.save_host("box", self.token(), wake_macs=[MAC.upper(), "junk", OTHER_MAC])
        config = hosts.load_hosts()
        self.assertEqual(config["hosts"]["box"]["wake"], [MAC, OTHER_MAC])
        self.assertEqual(hosts.saved_wake(config["hosts"]["box"]), [MAC, OTHER_MAC])

    def test_a_worker_that_sent_none_has_no_such_key(self):
        for given in (None, [], "x", ["junk"]):
            hosts.save_host("box", self.token(), replace=True, wake_macs=given)
            self.assertNotIn("wake", hosts.load_hosts()["hosts"]["box"], given)

    def test_a_bad_wake_value_does_not_damage_the_entry(self):
        hosts.save_host("box", self.token())
        for bad in ("3c:22:fb:12:34:56", 5, {"a": 1}, [1, None], ["junk"], [[MAC]], True):
            with hosts.changing_hosts() as config:
                config["hosts"]["box"]["wake"] = bad
            config = hosts.load_hosts()
            self.assertIn("box", config["hosts"], bad)
            self.assertEqual(config["damaged"], {})
            self.assertEqual(hosts.saved_wake(config["hosts"]["box"]), [], bad)
            self.assertEqual(hosts.entry_problem(config["hosts"]["box"]), None)

    def test_the_good_part_of_a_mixed_list_is_kept(self):
        hosts.save_host("box", self.token())
        with hosts.changing_hosts() as config:
            config["hosts"]["box"]["wake"] = ["junk", MAC.upper(), 3]
        self.assertEqual(hosts.saved_wake(hosts.load_hosts()["hosts"]["box"]), [MAC])


class PairingTests(WorkerCase):
    def setUp(self):
        super().setUp()
        for name in ("RUNTHERE_TOKEN", "RUNTHERE_ADDRESS", "RUNTHERE_HOST"):
            os.environ.pop(name, None)
        self.cards = mock.patch.object(system, "mac_addresses", lambda *a: [MAC, OTHER_MAC])
        self.cards.start()
        self.addCleanup(self.cards.stop)

    def pair_with_cli(self, name="box"):
        code = self.server.auth.create_code()
        return invoke("pair", "--ip", "127.0.0.1", "--port", str(self.server.server_address[1]),
                      "--code", code, "--name", name)

    def test_the_pair_reply_carries_the_workers_cards(self):
        code = self.server.auth.create_code()
        _, result = pair("127.0.0.1", self.server.server_address[1], code, "test")
        self.assertEqual(result["wake"], [MAC, OTHER_MAC])

    def test_pairing_saves_them_for_wake(self):
        code, _, err = self.pair_with_cli()
        self.assertEqual(code, 0, err)
        self.assertEqual(hosts.saved_wake(hosts.load_hosts()["hosts"]["box"]), [MAC, OTHER_MAC])

    def test_a_reply_without_the_field_from_an_older_worker_still_pairs(self):
        real = cli.pair

        def old_reply(*args, **kwargs):
            token, result = real(*args, **kwargs)
            result.pop("wake")
            return token, result

        with mock.patch.object(cli, "pair", old_reply):
            code, _, err = self.pair_with_cli()
        self.assertEqual(code, 0, err)
        entry = hosts.load_hosts()["hosts"]["box"]
        self.assertNotIn("wake", entry)
        self.assertEqual(hosts.saved_wake(entry), [])

    def test_a_worker_with_no_cards_sends_an_empty_list_and_nothing_is_saved(self):
        with mock.patch.object(system, "mac_addresses", lambda *a: []):
            code, _, err = self.pair_with_cli()
        self.assertEqual(code, 0, err)
        self.assertNotIn("wake", hosts.load_hosts()["hosts"]["box"])

    def test_the_owner_sees_the_same_cards_in_worker_status(self):
        code, out, err = invoke("worker", "status")
        self.assertEqual(code, 0, err)
        self.assertIn(f"Wake      {MAC}, {OTHER_MAC}", out)
        with mock.patch.object(system, "mac_addresses", lambda *a: []):
            self.assertNotIn("Wake ", invoke("worker", "status")[1])


class WakeCommandCase(WorkerCase):
    """`runthere wake` against a real worker, with a UDP socket on loopback as its card."""

    def setUp(self):
        super().setUp()
        for name in ("RUNTHERE_TOKEN", "RUNTHERE_ADDRESS", "RUNTHERE_HOST"):
            os.environ.pop(name, None)
        patch = mock.patch.object(system, "local_networks", lambda: ["192.168.1.5/24"])
        patch.start()
        self.addCleanup(patch.stop)
        self.card = Receiver(self)
        patch = mock.patch.object(wake, "PORTS", (self.card.port,))
        patch.start()
        self.addCleanup(patch.stop)

    def save(self, name="box", port=None, macs=(MAC,), server=None):
        server = server or self.server
        secret = server.auth.issue(name)[1]
        token = security.encode_token("127.0.0.1", port or server.server_address[1],
                                      server.fingerprint, secret)
        hosts.save_host(name, token, wake_macs=list(macs))
        return name


class WakeTests(WakeCommandCase):
    def test_wake_sends_the_packet_and_waits_for_a_worker_that_answers_at_once(self):
        self.save()
        code, out, err = invoke("wake", "--broadcast", "127.0.0.1", "--wait", "10")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.card.packets(), [wake.magic_packet(MAC)])
        self.assertIn(f"sent a wake packet for {MAC} to 127.0.0.1 (UDP ports {self.card.port})", err)
        self.assertIn("'box' answers at 127.0.0.1:", err)
        self.assertNotIn("probably not on the network", err)

    def test_without_wait_it_says_that_it_cannot_tell_if_it_worked(self):
        self.save()
        code, out, err = invoke("wake", "box", "--broadcast", "127.0.0.1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.card.packets(), [wake.magic_packet(MAC)])
        self.assertIn("cannot tell whether 'box' woke", err)
        self.assertIn("runthere check", err)
        self.assertIn("--wait 60", err)

    def test_a_worker_that_does_not_answer_gives_a_distinct_exit_and_the_usual_causes(self):
        closed = free_port()
        self.save(port=closed)
        started = time.monotonic()
        code, out, err = invoke("wake", "--broadcast", "127.0.0.1", "--wait", "1")
        self.assertEqual(code, cli.EXIT_NO_ANSWER)
        self.assertNotIn(code, (0, 2, 75, 124, 125))
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(self.card.packets(), [wake.magic_packet(MAC)])
        for words in ("'box' did not answer within 1 seconds", "does not cross Tailscale",
                      "Wake for network access", "runthere find box",
                      "troubleshooting.md#the-worker-is-asleep"):
            self.assertIn(words, err)

    def test_json_says_what_was_sent_and_whether_it_answered(self):
        closed = free_port()
        self.save(port=closed)
        code, out, err = invoke("wake", "--broadcast", "127.0.0.1", "--wait", "0", "--json")
        reply = json.loads(out)
        self.assertEqual((code, reply["exit_code"], reply["ok"]), (cli.EXIT_NO_ANSWER,) * 2 + (False,))
        self.assertEqual(reply["error"]["type"], "unreachable")
        self.assertEqual(reply["data"]["wake"], {
            "worker": "box", "mac": [MAC], "broadcast": ["127.0.0.1"],
            "ports": [self.card.port], "answered": False})
        self.assertEqual(reply["next"], "runthere check --json")

    def test_mac_given_on_the_command_line_replaces_the_saved_one(self):
        self.save()
        code, _, err = invoke("wake", "--mac", "A4-83-E7-00-11-22", "--broadcast", "127.0.0.1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.card.packets(), [wake.magic_packet(OTHER_MAC)])

    def test_without_a_saved_mac_it_says_how_to_find_and_give_one(self):
        self.save(macs=())
        code, _, err = invoke("wake", "--broadcast", "127.0.0.1")
        self.assertEqual(code, 125)
        for words in ("no wake address is saved for 'box'", "runthere wake box --mac",
                      "runthere worker status", "ip link"):
            self.assertIn(words, err)

    def test_a_bad_mac_or_broadcast_is_refused_before_anything_is_sent(self):
        self.save()
        for argv, words in ((("--mac", "nonsense"), "is not a MAC address"),
                            (("--broadcast", "192.168.1"), "is not an IPv4 address"),
                            (("--broadcast", "mac.local"), "is not an IPv4 address")):
            code, _, err = invoke("wake", *argv)
            self.assertEqual(code, 125, argv)
            self.assertIn(words, err)
        self.card.sock.settimeout(0.2)
        with self.assertRaises(socket.timeout):
            self.card.sock.recvfrom(10)

    def test_a_computer_that_is_not_paired_can_wake_by_mac_alone_but_cannot_wait(self):
        code, _, err = invoke("wake", "--mac", MAC, "--broadcast", "127.0.0.1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.card.packets(), [wake.magic_packet(MAC)])
        self.assertIn("cannot tell whether the computer with that MAC address woke", err)
        code, _, err = invoke("wake", "--mac", MAC, "--broadcast", "127.0.0.1", "--wait", "5")
        self.assertEqual(code, 125)
        self.assertIn("--wait needs a saved worker", err)

    def test_an_unknown_name_is_refused(self):
        self.save()
        code, _, err = invoke("wake", "nobody", "--broadcast", "127.0.0.1")
        self.assertEqual(code, 125)
        self.assertIn("no saved worker called 'nobody'", err)


class WhereTests(HomeCase):
    def send(self, addresses, macs=(MAC,), given=None):
        sent = []
        err = io.StringIO()
        with mock.patch.object(wake, "send", lambda packet, destinations: sent.append(destinations)
                               or (len(destinations), [])), contextlib.redirect_stderr(err):
            broadcasts = cli.send_wake("box", addresses, list(macs), given)
        return broadcasts, sent, err.getvalue()

    def test_a_tailscale_address_is_sent_anyway_with_a_plain_warning(self):
        broadcasts, sent, err = self.send([("100.97.72.57", 7722)])
        self.assertEqual(broadcasts, ["255.255.255.255"])
        self.assertEqual(sent, [[("255.255.255.255", 9), ("255.255.255.255", 7)]])
        self.assertIn("probably not on the network of 'box' (100.97.72.57)", err)
        self.assertIn("does not cross Tailscale or the internet", err)
        self.assertIn(f"runthere wake` from a computer on the worker's network", err)
        self.assertIn(f"--mac {MAC}", err)

    def test_an_address_on_another_network_gets_the_same_warning(self):
        _, _, err = self.send([("192.168.7.40", 7722)])
        self.assertIn("probably not on the network of 'box'", err)

    def test_a_worker_on_this_network_gets_its_directed_broadcast_and_no_warning(self):
        broadcasts, sent, err = self.send([("192.168.1.40", 7722)])
        self.assertEqual(broadcasts, ["192.168.1.255", "255.255.255.255"])
        self.assertEqual(len(sent[0]), 4)
        self.assertNotIn("probably not", err)
        self.assertIn("sent a wake packet for 3c:22:fb:12:34:56 to 192.168.1.255, "
                      "255.255.255.255 (UDP ports 9, 7)", err)

    def test_a_computer_that_cannot_tell_its_networks_sends_without_a_warning(self):
        with mock.patch.object(system, "local_networks", lambda: []):
            _, _, err = self.send([("192.168.7.40", 7722)])
        self.assertNotIn("probably not", err)

    def test_a_given_broadcast_address_is_used_as_it_is(self):
        broadcasts, sent, err = self.send([("100.97.72.57", 7722)], given="192.168.1.255")
        self.assertEqual(broadcasts, ["192.168.1.255"])
        self.assertNotIn("probably not", err)

    def test_every_mac_gets_a_packet(self):
        packets = []
        with mock.patch.object(wake, "send", lambda packet, destinations: packets.append(packet)
                               or (1, [])), contextlib.redirect_stderr(io.StringIO()):
            cli.send_wake("box", [("192.168.1.40", 7722)], [MAC, OTHER_MAC])
        self.assertEqual(packets, [wake.magic_packet(MAC), wake.magic_packet(OTHER_MAC)])

    def test_a_network_that_is_down_is_an_error_not_a_silent_success(self):
        with mock.patch.object(wake, "send", lambda packet, destinations: (0, ["x port 9: down"])):
            with self.assertRaises(RunthereError) as caught:
                with contextlib.redirect_stderr(io.StringIO()):
                    cli.send_wake("box", [("192.168.1.40", 7722)], [MAC])
        self.assertIn("could not send the wake packet: x port 9: down", str(caught.exception))
        self.assertEqual(caught.exception.kind, "unreachable")


class Sleeper:
    """A worker that is down at first, and up after `delay` seconds, on a fixed port."""

    def __init__(self, case: unittest.TestCase, delay: float):
        temporary = tempfile.TemporaryDirectory()
        case.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.port = free_port()
        self.delay = delay
        self.fingerprint = security.ensure_certificate(self.directory)[2]
        self.secret = WorkerAuth(self.directory).issue("test")[1]
        self.server = None
        self.thread = threading.Thread(target=self.start, daemon=True)
        self.thread.start()
        case.addCleanup(self.stop)

    def start(self):
        time.sleep(self.delay)
        self.server = WorkerServer(("127.0.0.1", self.port), self.directory)
        self.server.serve_forever(0.05)

    def stop(self):
        self.thread.join(0.1 + self.delay)
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        self.thread.join(10)

    def token(self) -> str:
        return security.encode_token("127.0.0.1", self.port, self.fingerprint, self.secret)


class AsleepTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.card = Receiver(self)
        for patch in (mock.patch.object(wake, "PORTS", (self.card.port,)),
                      mock.patch.object(wake, "broadcast_addresses", lambda hosts, nets: ["127.0.0.1"])):
            patch.start()
            self.addCleanup(patch.stop)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "hello.txt").write_text("hi\n")

    def test_run_with_wake_wakes_a_worker_that_is_down_and_then_runs_the_job(self):
        sleeper = Sleeper(self, delay=1.0)
        hosts.save_host("box", sleeper.token(), wake_macs=[MAC])
        code, out, err = invoke("run", "--wake", "--wake-wait", "30", "--detach", "--dir",
                                str(self.project), "--", "echo", "up")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.card.packets(), [wake.magic_packet(MAC)])
        self.assertIn("'box' does not answer; sending a wake packet", err)
        self.assertIn("'box' answers at 127.0.0.1:", err)
        self.assertRegex(out.strip().splitlines()[-1], r"^[0-9a-f]{12}$")  # submitted

    def test_check_with_wake_does_the_same(self):
        sleeper = Sleeper(self, delay=1.0)
        hosts.save_host("box", sleeper.token(), wake_macs=[MAC])
        code, out, err = invoke("check", "--wake", "--wake-wait", "30")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.card.packets(), [wake.magic_packet(MAC)])
        self.assertIn("'box' answers at", err)

    def test_a_worker_that_is_up_is_not_sent_a_packet(self):
        sleeper = Sleeper(self, delay=0)
        hosts.save_host("box", sleeper.token(), wake_macs=[MAC])
        deadline = time.monotonic() + 10
        while sleeper.server is None and time.monotonic() < deadline:
            time.sleep(0.05)
        code, out, err = invoke("check", "--wake")
        self.assertEqual(code, 0, err)
        self.assertNotIn("wake packet", err)
        self.card.sock.settimeout(0.2)
        with self.assertRaises(socket.timeout):
            self.card.sock.recvfrom(10)

    def test_a_worker_that_never_wakes_is_unreachable_after_the_wait_and_says_why(self):
        hosts.save_host("box", security.encode_token("127.0.0.1", free_port(), "00" * 32, "s"),
                        wake_macs=[MAC])
        code, out, err = invoke("check", "--wake", "--wake-wait", "1")
        self.assertEqual(code, 125)
        self.assertIn("'box' did not answer within 1 seconds of the wake packet", err)
        self.assertEqual(self.card.packets(), [wake.magic_packet(MAC)])

    def test_wake_without_a_saved_mac_says_so_and_the_command_goes_on_to_fail_as_before(self):
        hosts.save_host("box", security.encode_token("127.0.0.1", free_port(), "00" * 32, "s"))
        code, out, err = invoke("check", "--wake")
        self.assertEqual(code, 125)
        self.assertIn("--wake: no wake address is saved for this worker", err)
        self.assertIn("cannot reach", err)

    def test_wake_wait_alone_is_refused(self):
        hosts.save_host("box", security.encode_token("127.0.0.1", free_port(), "00" * 32, "s"))
        code, out, err = invoke("check", "--wake-wait", "5")
        self.assertEqual(code, 125)
        self.assertIn("--wake-wait needs --wake", err)

    def test_the_unreachable_message_of_a_worker_with_a_mac_says_it_may_be_asleep(self):
        hosts.save_host("box", security.encode_token("127.0.0.1", free_port(), "00" * 32, "s"),
                        wake_macs=[MAC])
        code, out, err = invoke("check")
        self.assertEqual(code, 125)
        self.assertIn("It may be asleep: runthere wake box --wait 60", err)

    def test_a_worker_without_a_mac_gets_no_such_line(self):
        hosts.save_host("box", security.encode_token("127.0.0.1", free_port(), "00" * 32, "s"))
        code, out, err = invoke("check")
        self.assertEqual(code, 125)
        self.assertNotIn("asleep", err)

    def test_check_of_all_workers_cannot_wake_them_all(self):
        for name in ("a", "b"):
            hosts.save_host(name, security.encode_token("127.0.0.1", free_port(), "00" * 32, name),
                            wake_macs=[MAC])
        code, out, err = invoke("check", "--wake")
        self.assertEqual(code, 125)
        self.assertIn("--wake wakes one worker: name it with --host", err)


if __name__ == "__main__":
    unittest.main()
