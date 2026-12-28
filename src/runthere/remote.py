# file: src/runthere/remote.py
# description: `runthere setup user@host`, which sets up both ends over the user's SSH login
# reference: cli.py (pairing), service.py (what is run on the other machine)

"""Set up a worker from the computer you are sitting at, over your own SSH login.

Experimental. Nothing here gives more than the SSH login already does: the other
machine is changed only through it, after a summary and a typed yes, and the
background service asks its own question there before it is installed.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile

from . import DEFAULT_PORT, RunthereError, __version__, access, check, cli, download, portable

# The latest release on PyPI. Not pinned to this version: `uv tool upgrade` keeps to a pin.
SOURCE = "runthere"
CODE_SECONDS = 120

# The shell ssh starts for a command reads no profile, so on a Mac it lacks Homebrew's folders.
_PATH = 'PATH="$HOME/.local/bin:$PATH:/opt/homebrew/bin:/usr/local/bin"; export PATH\n'
# Runs "$1" as after logging in, so that the service gets the PATH that jobs would have
# under a `serve` typed there. Other shells than these may not take `-l -c`.
_LOGIN = ('case ${SHELL##*/} in fish) exec "$SHELL" -l -c \'sh -c "$argv[1]"\' "$1";; '
          'bash|zsh|sh|dash|ksh) exec "$SHELL" -l -c "$1";; esac; '
          'exec sh -c "$1"')
# Reads only. `worker status` is asked only where there is a worker folder already,
# because it would otherwise make one.
PROBE = _PATH + r"""
echo "os=$(uname -s)"
echo "user=$(id -un)"
for p in uv pipx; do command -v "$p" >/dev/null 2>&1 && echo "has=$p"; done
if r=$(command -v runthere); then
  echo "runthere=$r"
  echo "version=$("$r" --version 2>/dev/null)"
  if [ -d "${RUNTHERE_HOME:-$HOME/.runthere}/server" ]; then
    echo "status=$("$r" worker status --json 2>/dev/null | tr -d '\n')"
  fi
fi
[ "$(loginctl show-user "$(id -un)" -p Linger 2>/dev/null)" = "Linger=yes" ] && echo "linger=yes"
echo "server_ip=$(echo "${SSH_CONNECTION:-}" | awk '{print $3}')"
true
"""


def _interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def _ask(prompt: str) -> str:
    return cli.ask(prompt)


class Ssh:
    """The user's own `ssh`, sharing one connection so a password is typed once."""

    def __init__(self, target: str):
        program = portable.find_program("ssh")
        if not program:
            raise RunthereError("there is no `ssh` command on this computer")
        self.program, self.target, self.folder = program, target, None
        self.options = ["-o", "ConnectTimeout=15"]
        if not portable.WINDOWS:  # Windows' ssh cannot share a connection
            # Under /tmp: a socket's path has a short limit, and macOS's TMPDIR is long.
            self.folder = tempfile.mkdtemp(prefix="rt-", dir="/tmp")
            self.options += ["-o", "ControlMaster=auto", "-o", f"ControlPath={self.folder}/%C",
                             "-o", "ControlPersist=120"]

    def close(self) -> None:
        if self.folder:
            subprocess.run([self.program, *self.options, "-O", "exit", "--", self.target],
                           stdin=subprocess.DEVNULL, capture_output=True)
            shutil.rmtree(self.folder, ignore_errors=True)

    def script(self, text: str, show: bool = False) -> str:
        """Run shell commands there in the login environment used by `talk`.

        stderr is left alone: ssh talks to the person on it, and a shared connection left
        behind would keep a captured one open.
        """
        command = shlex.join(["sh", "-c", _LOGIN, "sh", text])
        done = subprocess.run([self.program, *self.options, "--", self.target, command],
                              stdin=subprocess.DEVNULL, stdout=None if show else subprocess.PIPE)
        if done.returncode:
            raise RunthereError(f"a step on {self.target} failed (exit status "
                                f"{done.returncode}); what ssh or the command said is above",
                                "unreachable" if done.returncode == 255 else "internal")
        return "" if show else done.stdout.decode(errors="replace")

    def talk(self, argv: list) -> int:
        """Run one program there with a terminal, so that its questions can be answered."""
        line = shlex.join(["sh", "-c", _LOGIN, "sh", shlex.join(argv)])
        return subprocess.run([self.program, *self.options, "-o", "LogLevel=ERROR", "-t", "--",
                               self.target, line]).returncode

    def hostname(self) -> str | None:
        """The host name ssh would connect to, after its configuration."""
        done = subprocess.run([self.program, "-G", "--", self.target], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True)
        found = re.search(r"(?m)^hostname (\S+)$", done.stdout or "")
        return found[1] if found else None


def _fields(text: str) -> dict:
    found: dict = {"has": set()}
    for line in text.splitlines():
        name, equals, value = line.partition("=")
        if equals and name == "has":
            found["has"].add(value)
        elif equals:
            found[name] = value
    return found


def _server(there: dict) -> dict | None:
    """What `worker status` said about a running `serve`, or None."""
    try:
        data = json.loads(there.get("status", ""))["data"]
        if data["serving"] is not True:
            return None
        server = data["server"] or {}
        port = server.get("port")
        bind = server.get("bind")
        return {"port": port if type(port) is int else DEFAULT_PORT,
                "bind": bind if isinstance(bind, str) else "", "service": bool(data.get("service"))}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _service_command(there: dict, args) -> list:
    command = [there["runthere"], "service", "install"]
    if args.port:
        command += ["--port", str(args.port)]
    if args.boot:
        command.append("--boot")
    if args.docker:
        command += ["--docker", args.docker]
    return command


def _install_command(there: dict, args) -> list:
    source = args.source or SOURCE
    if "uv" in there["has"]:
        return ["uv", "tool", "install", source]
    if "pipx" in there["has"]:
        return ["pipx", "install", source]
    raise RunthereError(f"{args.target} has neither uv nor pipx, which runthere is installed "
                        "with. Install one of them there, then run this again")


def _stops_at_logout(there: dict, args) -> bool:
    return there.get("os") == "Linux" and not args.boot and there.get("linger") != "yes"


def _not_applied(there: dict, args) -> list:
    """The options given that a worker already serving there does not run with."""
    server = _server(there)
    if not server:
        return []
    boot = args.boot and there.get("os") == "Linux" and there.get("linger") != "yes"
    return ([*(["--boot"] if boot else []), *(["--docker"] if args.docker else []),
             *(["--port"] if args.port and args.port != server["port"] else [])])


def _summary(there: dict, args) -> list:
    """What is about to happen, before anything does."""
    server = _server(there)
    change = _not_applied(there, args)
    system = download.printable(there.get("os", "?"))
    lines = [f"Set up {args.target} ({system}) as a worker for this computer, over your SSH login.",
             "", f"On {args.target}:"]
    if "runthere" in there:
        lines.append(f"  - use the runthere already installed: "
                     f"{download.printable(there.get('version') or 'version unknown')}"
                     f" (this computer has {__version__})")
        found = download.printable(there.get("version", "")).rpartition(" ")[2]
        if found and found != __version__:
            lines.append(f"    {check.version_advice(__version__, found, args.target)}")
    else:
        lines.append(f"  - install runthere: {shlex.join(_install_command(there, args))}")
    if server and not change:
        lines.append(f"  - use the worker already serving on port {server['port']}")
    elif args.no_service:
        lines.append("  - start nothing: you start `runthere serve` there yourself, then pair")
    else:
        extra = shlex.join(_service_command({"runthere": "runthere"}, args))
        what = (f"set up its background service again, for {' and '.join(change)}" if change
                else "keep it serving in the background")
        lines.append(f"  - {what}: {extra} (it lists what it writes and asks you again)")
        if _stops_at_logout(there, args):
            lines.append("    Without --boot it stops when your last login there ends.")
    if server or not args.no_service:
        lines += ["  - open a pairing code, which this computer uses at once; the access ends "
                  f"after {access.DEFAULT_TOKEN_DAYS:g} days without use, at the latest "
                  f"{access.DEFAULT_MAX_DAYS:g} days from now", "",
                  "On this computer:", "  - pair with it and save it as a worker"]
    lines += ["", "Jobs sent from here will run there as "
              f"{download.printable(there.get('user', 'you'))}, with that account's full rights "
              "unless the worker uses Docker."]
    return lines


def _later(args) -> None:
    serve = shlex.join(["runthere", "serve", *(["--docker", args.docker] if args.docker else [])])
    cli.say(f"To finish: run `{serve}` on {args.target}, then `runthere pair` here.")


def _usable_bind(bind: str) -> bool:
    try:
        address = ipaddress.ip_address(bind)
    except ValueError:
        try:
            host = bind.encode("idna").decode("ascii").removesuffix(".")
        except UnicodeError:
            return False
        label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
        if host.lower() == "localhost" or len(host) > 253:
            return False
        if not all(re.fullmatch(label, part) for part in host.split(".")):
            return False
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return True
    if isinstance(address, ipaddress.IPv6Address):
        address = address.ipv4_mapped or address
    return not (address.is_unspecified or address.is_loopback)


def _pair(args, ssh: Ssh, there: dict, server: dict) -> int:
    program = shlex.quote(there["runthere"])
    said = ssh.script(_PATH + f"{program} code --code-ttl {CODE_SECONDS} 2>&1\n")
    code = re.search(r"Pairing code:\s+(\S+)", said)
    if not code:
        raise RunthereError(f"{args.target} gave no pairing code: "
                            f"{download.printable(said.strip())[-300:]}")
    terms = re.search(r"Whoever pairs with it gets access that (.+)\.", said)

    bind = server["bind"]
    addresses = [args.ip] if args.ip else [ssh.hostname(), there.get("server_ip")]
    if not args.ip and _usable_bind(bind):
        addresses.append(bind)
    addresses = list(dict.fromkeys(a for a in addresses if a))
    if not addresses:
        raise RunthereError("could not tell which address to use; give it with --ip")
    if (bind == "localhost" or bind.startswith("127.")) and bind not in addresses:
        raise RunthereError(f"the worker on {args.target} listens to that machine only; use "
                            "`runthere tunnel` there, or serve on the network")
    secret = cli.client_secret()
    label = f"{portable.user_name()}@{socket.gethostname()}"
    for number, address in enumerate(addresses, 1):
        try:
            name = cli.pair_and_save(address, server["port"], code[1], label, secret, args.name)[0]
            break
        except RunthereError as exc:
            if exc.kind != "unreachable" or number == len(addresses):
                if exc.kind == "unreachable":
                    cli.say(f"The port {server['port']} of {args.target} cannot be reached from "
                            "here. Open it in that machine's firewall, give another address "
                            "with --ip, or see `runthere tunnel`.")
                raise

    cli.say("\nPaired." + (f" Access {download.printable(terms[1])}." if terms else ""))
    cli.announce(name)
    if server["service"] and _stops_at_logout(there, args):
        again = ["runthere", "setup", args.target, "--boot",
                 *(["--docker", args.docker] if args.docker else [])]
        cli.say(f"\nThe worker on {args.target} stops when your last login there ends, which "
                f"may be now. To keep it running:  {shlex.join(again)}")
    cli.say(f"\nNext, try it from an empty folder:\n    {cli.first_job(name)}")
    return 0


def setup(args) -> int:
    if os.environ.get("RUNTHERE_JOB_ID"):
        raise RunthereError("this is a runthere job. A person sets up computers, from their own "
                            "terminal", "usage")
    target = args.target
    if target.startswith("-") or not target.isprintable() or " " in target:
        raise RunthereError("give the machine as you would to ssh, such as user@host", "usage")
    for value in (args.source, args.docker):
        if value and (value.startswith("-") or not value.isprintable()):
            raise RunthereError("--source and --docker take a name, not an option", "usage")
    if not _interactive():
        raise RunthereError("setup needs a person to agree, so run it in your own terminal",
                            "usage")
    cli.load_hosts()  # a damaged file must be reported before anything is changed there

    ssh = Ssh(target)
    with contextlib.closing(ssh):
        cli.say(f"Looking at {target} (experimental: setup is new) ...")
        there = _fields(ssh.script(PROBE))
        if there.get("os") not in ("Linux", "Darwin"):
            raise RunthereError(f"a worker needs Linux or macOS; {target} did not say it is either")
        change = _not_applied(there, args)
        if change and (args.no_service or not _server(there)["service"]):
            raise RunthereError(f"a worker is already serving on {target}, and setup cannot apply "
                                f"{' and '.join(change)} to it. Stop that `runthere serve` there "
                                "first, or run setup without " + " and ".join(change), "usage")
        cli.say("")
        for line in _summary(there, args):
            cli.say(line)
        if _ask("\nType yes to set this up: ") != "yes":
            cli.say("Nothing was changed.")
            return 125

        if "runthere" not in there:
            ssh.script(_PATH + shlex.join(_install_command(there, args)) + "\n", show=True)
            there = _fields(ssh.script(PROBE))
            if "runthere" not in there:
                raise RunthereError(f"runthere was installed on {target} but is not found there "
                                    "in ~/.local/bin or on the PATH")

        server = _server(there)
        if not server or change:
            if args.no_service:
                _later(args)
                return 0
            if ssh.talk(_service_command(there, args)):
                if change:
                    cli.say("The background service was left as it was.")
                else:
                    cli.say("The background service was not installed.")
                    _later(args)
                return 125
            program = shlex.quote(there["runthere"])
            # `serving` is true a moment before the port is recorded: wait for both.
            there.update(_fields(ssh.script(_PATH + f"""
i=0
while :; do
  s=$({program} worker status --json 2>/dev/null | tr -d '\\n')
  case $s in *'"serving": true'*'"port": '*) break;; esac
  [ $i -ge 30 ] && break
  sleep 0.5; i=$((i+1))
done
echo "status=$s"
""")))
            server = _server(there)
            if not server:
                raise RunthereError(f"the worker on {target} did not start; see "
                                    "`runthere service status` there")
        return _pair(args, ssh, there, server)
