# file: src/runthere/route.py
# description: choosing which of a worker's addresses to pair with, and saying why none worked
# reference: cli.py (pair, serve hints), reach.py (probing a saved worker)
"""Which address of a worker to use, and a plain reason when none answers.

Tailscale is only a route: an address in its range proves nothing about who answers
there. Pairing still needs the code, and the worker is still known by its certificate.
It is used only where it can work, which is on a computer that is itself signed in.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl

from . import RunthereError, Unreachable

TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
PROBE_SECONDS = 4.0

TAILSCALE_HERE = ("Tailscale is not running on this computer. Install it from tailscale.com and "
                  "sign in with the same account as the worker, then run this again.")

SAYS = {
    "refused": "reached, but nothing is listening on port {port}: is `runthere serve` running there?",
    "unreachable": "no answer: that address is probably on another network",
    "silent": "something accepted the connection but did not answer: `runthere serve` may be "
              "paused (run `fg` in its window) or stuck",
    "other": "answered, but not like a runthere worker",
}


def is_tailscale(host: str) -> bool:
    """Whether `host` is a Tailscale address or MagicDNS name."""
    if host.lower().rstrip(".").endswith(".ts.net"):
        return True
    try:
        return ipaddress.ip_address(host) in TAILSCALE
    except ValueError:
        return False


def invalid_address(host: str) -> bool:
    """Whether `host` cannot be an IP address or a host name at all (999.1.1.1, spaces)."""
    if not host or len(host) > 253:
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False
    except ValueError:
        pass
    if all(ch.isdigit() or ch in ".:" for ch in host):  # meant as an address, is not one
        return True
    return not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?", host)


def have_tailscale(addresses: list) -> bool:
    """Whether one of this computer's own addresses is Tailscale's."""
    return any(is_tailscale(address) for address in addresses)


def stage(host: str, port: int, timeout: float = PROBE_SECONDS) -> str:
    """How far a connection gets: "ok" (a TLS handshake completes), "refused", "silent"
    (connected, but no handshake), "other" (a handshake error) or "unreachable".
    Nothing is sent but the handshake, and the certificate is not trusted with anything."""
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
    except ConnectionRefusedError:
        return "refused"
    except OSError:  # includes timeouts and "no route to host"
        return "unreachable"
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2  # as the real client does
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.wrap_socket(sock, server_hostname=None).close()
        return "ok"
    except (socket.timeout, TimeoutError):
        return "silent"
    except (ssl.SSLError, OSError):
        return "other"
    finally:
        sock.close()


def order(candidates: list, tailscale_here: bool) -> tuple[list, list]:
    """The addresses worth trying, in order, and the Tailscale ones left out.

    Where Tailscale runs, its addresses come first: they mean one machine, while
    192.168.x.x can be somebody else's. Where it does not, they cannot work."""
    usable = [c for c in candidates if tailscale_here or not is_tailscale(c[0])]
    skipped = [c for c in candidates if c not in usable]
    if tailscale_here:
        usable.sort(key=lambda c: not is_tailscale(c[0]))  # stable: the rest keep their order
    return usable, skipped


def explain(tried: list, skipped: list) -> str:
    """One line per address that was tried, and why Tailscale ones were not."""
    lines = [f"  {host} port {port}: {SAYS[state].format(port=port)}" for host, port, state in tried]
    if skipped:
        names = ", ".join(host for host, _ in skipped)
        lines.append(f"  {names}: a Tailscale address. {TAILSCALE_HERE}")
    return "\n".join(lines)


def choose(candidates: list, tailscale_here: bool, probe=stage, say=lambda text: None) -> tuple:
    """The first `(host, port)` that completes a TLS handshake."""
    usable, skipped = order(candidates, tailscale_here)
    if not usable:
        raise RunthereError(TAILSCALE_HERE, "usage")
    tried = []
    for host, port in usable:
        say(f"runthere: trying {host} port {port} ...")
        state = probe(host, port)
        if state == "ok":
            return host, port
        tried.append((host, port, state))
    raise Unreachable("cannot reach the worker at any of its addresses:\n"
                      + explain(tried, skipped))


def advice(host: str, port: int, tailscale_here: bool, probe=stage) -> str:
    """After one address failed: what is wrong, for a line under the error."""
    if is_tailscale(host) and not tailscale_here:
        return TAILSCALE_HERE
    state = probe(host, port)
    if state in ("silent", "refused"):
        text = SAYS[state].format(port=port).capitalize()
        return text if text.endswith("?") else text + "."
    if state == "unreachable" and not is_tailscale(host):
        return ("That address looks like it is on another network. If both computers have "
                "Tailscale, pair with the worker's Tailscale address (100.x.x.x) instead.")
    return ""
