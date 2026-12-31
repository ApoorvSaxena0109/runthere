# file: src/runthere/wake.py
# description: Wake-on-LAN: the magic packet, where to send it, and waiting for the worker
# reference: cli.py (wake, --wake), system.py (mac_addresses, local_networks), hosts.py (saved_wake)
"""Waking a sleeping worker with a Wake-on-LAN magic packet.

The packet is 6 bytes of 0xFF and then the worker's MAC address 16 times, sent by UDP
broadcast. It reaches only computers on the same local network as the sender: a
broadcast does not cross Tailscale, a VPN or the internet. The network card of the
sleeping computer has to be set to listen for it, which is usually possible only for
wired Ethernet. Nothing answers the packet, so the only way to know that it worked is to
see the worker answer afterwards.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time

from . import RunthereError, route

PORTS = (9, 7)  # "discard" and "echo": the ports Wake-on-LAN is usually sent to
LIMITED_BROADCAST = "255.255.255.255"
MOST_ADDRESSES = 8  # kept for one worker
WAIT_STEP = 2.0  # seconds between asking again
NOTE_EVERY = 10.0  # seconds between progress lines
ASK_SECONDS = 2.0  # for one address, while waiting
EXAMPLE = "3c:22:fb:12:34:56"

_COLON = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
_DASH = re.compile(r"[0-9a-f]{2}(?:-[0-9a-f]{2}){5}")
_DOT = re.compile(r"[0-9a-f]{4}(?:\.[0-9a-f]{4}){2}")


def parse_mac(text) -> str:
    """A MAC address as six lowercase pairs with colons. Accepts aa:bb:cc:dd:ee:ff,
    aa-bb-cc-dd-ee-ff and aabb.ccdd.eeff, in either case."""
    shown = text[:40] if isinstance(text, str) else repr(text)[:40]
    problem = RunthereError(f"{shown!r} is not a MAC address. Write six pairs of hex digits, "
                            f"such as {EXAMPLE}", "usage")
    if not isinstance(text, str):
        raise problem
    found = text.strip().lower()
    if not any(form.fullmatch(found) for form in (_COLON, _DASH, _DOT)):
        raise problem
    digits = re.sub(r"[^0-9a-f]", "", found)
    if set(digits) in ({"0"}, {"f"}):  # nobody's address; the second is the broadcast address
        raise RunthereError(f"{shown!r} cannot be the MAC address of a network card. Use the "
                            "one of the worker's own card", "usage")
    return ":".join(digits[index:index + 2] for index in range(0, 12, 2))


def valid_mac(text) -> bool:
    try:
        parse_mac(text)
    except RunthereError:
        return False
    return True


def clean_macs(value) -> list:
    """The valid MAC addresses in what a worker or `hosts.json` holds, as parse_mac
    writes them, each once. Anything else in it is dropped, never an error."""
    if not isinstance(value, list):
        return []
    found = [parse_mac(item) for item in value if valid_mac(item)]
    return list(dict.fromkeys(found))[:MOST_ADDRESSES]


def magic_packet(mac: str) -> bytes:
    """6 bytes of 0xFF, then the MAC address 16 times: 102 bytes."""
    return b"\xff" * 6 + bytes.fromhex(parse_mac(mac).replace(":", "")) * 16


def _ipv4(host):
    try:
        return ipaddress.IPv4Address(host)
    except ValueError:
        return None


def _on_a_lan(address) -> bool:
    """A private address that is a computer's own to reach, not loopback or link-local."""
    return address.is_private and not address.is_loopback and not address.is_link_local


def _directed(address, interfaces: list) -> str | None:
    """The broadcast address of the local network that holds `address`, if this
    computer is on one."""
    for interface in interfaces:
        try:
            network = ipaddress.IPv4Interface(interface).network
        except ValueError:
            continue
        if address in network and network.prefixlen < 31:
            return str(network.broadcast_address)
    return None


def broadcast_addresses(hosts: list, interfaces: list) -> list:
    """Where to send the packet for a worker at `hosts` (IPv4 addresses): for each private
    one the broadcast address of the local network that holds it, taken from `interfaces`
    (this computer's own `address/prefix` texts), else a /24 guess; then the limited
    broadcast address, which reaches the network this computer sends from."""
    found = []
    for host in hosts:
        address = _ipv4(host)
        if address is None or not _on_a_lan(address):
            continue
        guess = ipaddress.ip_network(f"{address}/24", strict=False).broadcast_address
        found.append(_directed(address, interfaces) or str(guess))
    found.append(LIMITED_BROADCAST)
    return list(dict.fromkeys(found))


def where(hosts: list, interfaces: list) -> str:
    """Whether a broadcast from this computer can reach a worker at `hosts` (IPv4
    addresses): "local" when one is on a network that this computer is on, "away" when
    it is not (Tailscale, another network, the internet), "unknown" when this computer
    could not tell its own networks or the worker's address."""
    if not interfaces:
        return "unknown"
    addresses = [found for found in map(_ipv4, hosts) if found is not None]
    if not addresses:
        return "unknown"
    if any(_on_a_lan(found) and _directed(found, interfaces) for found in addresses):
        return "local"
    return "away"


def targets(broadcasts: list, ports=None) -> list:
    """`(address, port)` for every broadcast address and port."""
    return [(address, port) for address in broadcasts for port in (ports or PORTS)]


def send(packet: bytes, destinations: list) -> tuple:
    """Send `packet` by UDP to each `(address, port)`. Returns how many were sent and
    one plain line for each that failed; a network that is down fails them all."""
    sent, failed = 0, []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError as exc:
        raise RunthereError(f"cannot send: {exc.strerror or exc}") from exc
    with sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(2)
        for address, port in destinations:
            try:
                sock.sendto(packet, (address, port))
                sent += 1
            except OSError as exc:
                failed.append(f"{address} port {port}: {exc.strerror or exc}")
    return sent, failed


def wait_until_answers(addresses: list, seconds: float, probe=route.stage, say=lambda text: None,
                       sleep=time.sleep, clock=time.monotonic) -> tuple | None:
    """The first `(host, port)` of `addresses` at which a TLS handshake completes within
    `seconds`, or None. The worker is asked once even when `seconds` is 0."""
    start = clock()
    noted = start
    while True:
        left = seconds - (clock() - start)
        for host, port in addresses:
            if probe(host, port, max(0.5, min(ASK_SECONDS, left))) == "ok":
                return host, port
        left = seconds - (clock() - start)
        if left <= 0:
            return None
        if clock() - noted >= NOTE_EVERY:
            noted = clock()
            say(f"still waiting: {round(clock() - start)} of {round(seconds)} seconds")
        sleep(min(WAIT_STEP, left))
