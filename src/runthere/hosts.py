"""The saved workers and this computer's pairing identity."""

from __future__ import annotations

import contextlib
import re
import secrets
import sys

from . import RunthereError, reach, security, wake
from .store import home, locked, private_dir, read_json, write_json


def entry_problem(entry) -> str | None:
    """What is wrong with a saved worker's entry, or None if the commands can read it."""
    try:
        if not isinstance(entry, dict):
            return "it is not an entry"
        if not isinstance(entry.get("token"), str):
            return "it has no token"
        if not reach.valid(entry.get("addresses", [])):
            return "its addresses are wrong"
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return "it cannot be read"
    return None


def damaged_message(name: str, entry) -> str:
    """Which saved worker is damaged and how to get rid of it, leaving the others."""
    return (f"the saved worker {name!r} in {home() / 'hosts.json'} is damaged "
            f"({entry_problem(entry)}). Remove only it with `runthere forget {name}`, or "
            "correct it in that file. The other saved workers are not affected")


def load_hosts() -> dict:
    """The saved workers. An entry the commands cannot read is not in `hosts`, but in
    `damaged` (name to what the file holds), where `changing_hosts` keeps it."""
    path = home() / "hosts.json"
    try:
        config = read_json(path, {"default": None, "hosts": {}})
        config["default"]
        entries = config["hosts"]
        if not isinstance(entries, dict):
            raise TypeError("hosts is not a mapping")
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise RunthereError(f"{path} is damaged. Move it away and pair again") from None
    config["hosts"] = {name: entry for name, entry in entries.items()
                       if entry_problem(entry) is None}
    config["damaged"] = {name: entry for name, entry in entries.items()
                         if name not in config["hosts"]}
    return config


@contextlib.contextmanager
def changing_hosts():
    """The saved workers, to be changed and written back with nobody else at it."""
    private_dir(home())
    with locked(home() / "hosts.lock"):
        config = load_hosts()
        yield config
        for name, entry in config.pop("damaged", {}).items():  # nothing here is lost
            config["hosts"].setdefault(name, entry)
        write_json(home() / "hosts.json", config)


def saved_wake(entry) -> list:
    """The MAC addresses that a saved worker told this computer at pairing, for
    `runthere wake`. What is not a valid list of them is ignored, never damage."""
    try:
        return wake.clean_macs(entry.get("wake"))
    except (AttributeError, TypeError, ValueError, RecursionError):
        return []


def save_host(name: str, token: str, replace: bool = False, hostname: str | None = None,
              token_id: str | None = None, wake_macs=None) -> str:
    """Save a token and return the name used; never silently displace another machine."""
    fingerprint = security.decode_token(token)["fingerprint"]
    with changing_hosts() as config:
        base, number = name, 1
        while not replace and (name in config["hosts"] or name in config["damaged"]):
            if name in config["hosts"] and security.decode_token(
                    config["hosts"][name]["token"])["fingerprint"] == fingerprint:
                break
            number += 1
            name = f"{base}-{number}"
        entry = {"token": token,
                 "addresses": [list(found) for found in reach.defaults(token, hostname)]}
        if hostname:
            entry["hostname"] = hostname
        if token_id:
            entry["token_id"] = token_id
        if wake.clean_macs(wake_macs):  # a worker before 0.1.6 sends none
            entry["wake"] = wake.clean_macs(wake_macs)
        old = config["hosts"].get(name)
        config["hosts"][name] = entry
        config["default"] = config["default"] or name
    if old:
        say_if_another_machine(name, old, fingerprint)
        say_if_replaced(name, old, token_id, fingerprint)
    return name


def say_if_replaced(name: str, old: dict, token_id: str | None, fingerprint: str) -> None:
    """Pairing the same worker again saves a new token; the earlier one still works there."""
    try:
        same = security.decode_token(old["token"])["fingerprint"] == fingerprint
    except (RunthereError, KeyError, TypeError):
        return
    known = old.get("token_id")
    if same and known and token_id and known != token_id:
        _say(f"runthere: '{name}' now holds the new token {token_id}. The earlier token {known} "
             f"still works until it expires or is revoked there: run `runthere revoke {known}` "
             "on the worker if you do not need it.")


def say_if_another_machine(name: str, old: dict, fingerprint: str) -> None:
    """Say what may have been given up when a name gets another certificate: that of
    another machine, or of the same one after `worker reset`, which look alike here."""
    try:
        if security.decode_token(old["token"])["fingerprint"] == fingerprint:
            return
        address = reach.text(reach.saved(old)[0])
    except RunthereError:  # a damaged entry: nothing in it to tell
        return
    known = old.get("token_id")  # not kept for a pasted token or by 0.1.0
    revoke = (f"run `runthere revoke {known}`" if known
              else "run `runthere tokens`, then `runthere revoke <ID>`")
    _say(f"runthere: '{name}' was saved with another certificate, at {address}, and now holds the "
         f"new token. If that was a different machine, the old token stays valid until revoked "
         f"there: {revoke}. After `runthere worker reset` there is nothing to revoke.")


def left_behind(config: dict, name: str) -> str | None:
    """Another saved worker at the address `name` was paired with, but with another
    certificate, as `worker reset` leaves one. The default comes first."""
    try:
        new = security.decode_token(config["hosts"][name]["token"])
    except RunthereError:
        return None
    address = (new["host"].lower(), new["port"])
    for other in sorted(config["hosts"], key=lambda found: found != config["default"]):
        entry = config["hosts"][other]
        try:
            if security.decode_token(entry["token"])["fingerprint"] != new["fingerprint"] \
                    and address in [(host.lower(), port) for host, port in reach.saved(entry)]:
                return other
        except RunthereError:  # a damaged entry: nothing in it to compare
            continue
    return None


def put_first(name: str, address: tuple) -> None:
    """Try `address` first for this saved worker from now on."""
    with changing_hosts() as config:
        entry = config["hosts"].get(name)
        if entry:
            others = [found for found in reach.saved(entry) if found != address]
            entry["addresses"] = [list(found) for found in [address, *others]]


def client_secret() -> str:
    """A secret of this computer, made at its first pairing. A worker is told something
    derived from it, so that pairing again gets the same cache there, whatever the
    label says."""
    path = home() / "identity.json"
    private_dir(home())
    with locked(home() / "hosts.lock"):
        try:
            found = read_json(path, None)
            if found is None:
                found = {"secret": secrets.token_hex(32)}
                write_json(path, found)
            if re.fullmatch(r"[0-9a-f]{64}", found["secret"]):
                return found["secret"]
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
    raise RunthereError(f"{path} is damaged. Delete it and pair again; workers will then "
                        "see this computer as a new one")


def plain_name(hostname) -> str | None:
    """A worker's own hostname as a name to save it under. The name goes into commands
    that people and agents paste, so only plain characters of it are kept."""
    if not isinstance(hostname, str) or not hostname:
        return None
    return re.sub(r"[^A-Za-z0-9._-]", "", hostname).lstrip("-")[:100] or "worker"


def require_host(config: dict, name: str | None) -> str:
    """The saved worker a command means: `name`, else the default."""
    name = name or config["default"]
    if not name:
        error = RunthereError(
            "this machine is not paired with another one yet. Run `runthere serve` on the "
            "machine that will do the work, then run here the `runthere pair` command it prints "
            "(or set RUNTHERE_TOKEN). Pairing is done by a person: a coding agent should ask "
            "its user", "auth")
        error.unpaired = True  # `check` would only say the same: nothing to suggest
        raise error
    if name in config.get("damaged", {}):
        raise RunthereError(damaged_message(name, config["damaged"][name]), "usage")
    if name not in config["hosts"]:
        raise RunthereError(f"no saved worker called {name!r} (see `runthere hosts`)", "usage")
    return name


def _say(message: str) -> None:
    """Keep registry warnings on the same stream as the rest of runthere output."""
    print(message, file=sys.stderr, flush=True)
