# Finding a saved worker again after its address changed.
"""Where a saved worker may be, and looking for it on the local network.

A worker is known by its certificate, not by its address: nothing is sent to an
address until the certificate there has the fingerprint in the token. So trying
another address, or many, gives nobody anything but a TLS handshake.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import RunthereError, security
from .client import PinnedConnection

SEARCH_SECONDS = 2.0  # for one address
SEARCH_AT_ONCE = 64
WIDEST_SEARCH = 22  # prefix length: 1024 addresses
# Only networks that are one's own to look around in; never the internet.
PRIVATE = tuple(ipaddress.ip_network(block) for block in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
                 "127.0.0.0/8"))


def text(address: tuple) -> str:
    return f"{address[0]}:{address[1]}"


def _local_name(hostname) -> str | None:
    """The name a machine answers to on its own network, if it has a usable one."""
    if not isinstance(hostname, str):
        return None
    found = re.fullmatch(r"([A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))(\.local)?\.?", hostname)
    if not found or found[1].lower() == "localhost":
        return None
    return f"{found[1]}.local"


def defaults(token: str, hostname: str | None = None) -> list:
    """The addresses of a new pairing: the one used, then `<hostname>.local`."""
    details = security.decode_token(token)
    host, port = details["host"], details["port"]
    found = [(host, port)]
    name = _local_name(hostname)
    loopback = host == "localhost" or host.startswith("127.")  # a tunnel
    if name and not loopback and name.lower() != host.lower():
        found.append((name, port))
    return found


def saved(entry: dict) -> list:
    """The addresses of a saved worker, the one to try first at the front."""
    found = [(host, port) for host, port in entry.get("addresses") or []]
    return found or defaults(entry["token"], entry.get("hostname"))


def valid(addresses) -> bool:
    """Whether what `hosts.json` holds can be used as a list of addresses."""
    return isinstance(addresses, list) and all(
        isinstance(item, list) and len(item) == 2 and isinstance(item[0], str)
        and type(item[1]) is int and 0 < item[1] < 65536 for item in addresses)


def probe(address: tuple, fingerprint: str, timeout: float = SEARCH_SECONDS) -> str:
    """"yes" if the worker answers there, "other" if a different certificate does,
    else "no". Nothing but the TLS handshake takes place."""
    connection = None
    try:
        connection = PinnedConnection(address[0], address[1], fingerprint, timeout)
        connection.connect()
    except RunthereError as exc:
        return "other" if exc.kind == "certificate" else "no"
    except (OSError, ValueError, http.client.HTTPException):
        return "no"
    finally:
        if connection:
            connection.close()
    return "yes"


def network(given: str) -> ipaddress.IPv4Network:
    """A `--network` argument, checked."""
    try:
        found = ipaddress.ip_network(given, strict=False)
    except ValueError:
        raise RunthereError(f"not a network: {given!r} (for example 192.168.1.0/24)",
                            "usage") from None
    if found.version != 4 or not any(found.subnet_of(block) for block in PRIVATE):
        raise RunthereError(f"{given} is not a private network; runthere searches only "
                            "10.*, 172.16-31.*, 192.168.*, 169.254.* and 127.*", "usage")
    if found.prefixlen < WIDEST_SEARCH:
        raise RunthereError(f"{given} is too large to search; give /{WIDEST_SEARCH} or "
                            "smaller, such as a /24", "usage")
    return found


def nearby(addresses: list) -> list:
    """The /24 around each private IPv4 address among `addresses`."""
    found = []
    for address in addresses:
        try:
            host = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        # Loopback is where a tunnel ends: there is nothing to look around for.
        if any(host in block for block in PRIVATE) and not host.is_loopback:
            found.append(ipaddress.ip_network(f"{address}/24", strict=False))
    return list(dict.fromkeys(found))


def search(fingerprint: str, ports: list, networks: list,
           timeout: float = SEARCH_SECONDS) -> tuple | None:
    """The first `(host, port)` in `networks` at which the worker answers, or None."""
    targets = list(dict.fromkeys(
        (str(host), port) for block in networks for host in block.hosts() for port in ports))
    pool = ThreadPoolExecutor(max_workers=SEARCH_AT_ONCE)
    try:
        asked = {pool.submit(probe, target, fingerprint, timeout): target for target in targets}
        for answer in as_completed(asked):
            if answer.result() == "yes":
                return asked[answer]
        return None
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
