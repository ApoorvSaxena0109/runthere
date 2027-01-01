"""Keep the worker running without a terminal: `runthere service install | status | remove`.

A systemd user service on Linux, a launch agent on macOS. It is opt-in, no other command
installs it, it never runs as root, and `runthere service remove` takes it away again.
Every outside program goes through `Host.run`, so tests replace them all.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import DEFAULT_PORT, RunthereError, jobs, system
from . import limits as bounds
from .auth import WorkerAuth
from .store import private_dir, write_json

if os.name != "nt":  # the client imports this module on Windows too, for the command line
    import fcntl
    import pwd

NAMES = ("worker", "tunnel")
UNITS = {"worker": "runthere.service", "tunnel": "runthere-tunnel.service"}
LABELS = {"worker": "runthere.worker", "tunnel": "runthere.tunnel"}
HEADER = "# Written by `runthere service install`; `runthere service remove` deletes it."
HOME_LINE = "# runthere-home: "
SECRET_NAME = getattr(jobs, "SECRET_NAME",
                      re.compile("KEY|TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE", re.IGNORECASE))
# How long each program has to stay up before it counts as running, in half seconds.
STEADY = {"worker": 6, "tunnel": 16}
TRIES = 60


# --- the machine ------------------------------------------------------------

@dataclass
class Result:
    code: int
    out: str = ""
    err: str = ""


def run_program(argv: list[str], *, env: dict, timeout: float = 30, cwd: str | None = None) -> Result:
    """Run a program found on `env`'s PATH. Failing to run it is a result, not an exception."""
    program = shutil.which(argv[0], path=env.get("PATH", os.defpath))
    if not program:
        return Result(127, "", f"{argv[0]}: command not found")
    try:
        done = subprocess.run([program, *argv[1:]], env=env, cwd=cwd, timeout=timeout,
                              stdin=subprocess.DEVNULL, capture_output=True)
    except subprocess.TimeoutExpired:
        return Result(124, "", f"{argv[0]}: no answer after {timeout:g} seconds")
    except (OSError, ValueError) as exc:
        return Result(126, "", f"{argv[0]}: {exc}")
    return Result(done.returncode, done.stdout.decode(errors="replace"),
                  done.stderr.decode(errors="replace"))


STOP_SECONDS = 30  # what the unit gives a job to end: TimeoutStopSec
STOPPING = {"stop", "restart", "disable", "bootout"}


def wait_for(args) -> float:
    """How long to wait for the service manager. A stop may use all of the unit's own grace
    period, so the wait is longer, or a stop that is still going is reported as failed."""
    return STOP_SECONDS + 15 if STOPPING & set(args[:1]) else 30


def _say(message: str = "") -> None:
    print(message, file=sys.stderr, flush=True)


def _ask(prompt: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return input()
    except EOFError:
        _say()
        return ""


@dataclass
class Host:
    """Everything this module takes from the computer it runs on."""

    platform: str = sys.platform
    environ: dict = field(default_factory=lambda: dict(os.environ))
    executable: str = sys.executable
    uid: int = field(default_factory=lambda: os.geteuid())
    release: str = field(default_factory=lambda: os.uname().release)  # of the kernel
    run: object = run_program
    interactive: object = lambda: sys.stdin is not None and sys.stdin.isatty()
    ask: object = _ask
    say: object = _say
    sleep: object = time.sleep
    addresses: object = system.local_addresses

    def call(self, *argv: str, **options) -> Result:
        options.setdefault("env", self.environ)
        return self.run(list(argv), **options)

    @property
    def user(self) -> str:
        try:
            return pwd.getpwuid(self.uid).pw_name
        except KeyError:
            return str(self.uid)

    @property
    def user_home(self) -> Path:
        return Path(self.environ.get("HOME") or Path.home())

    @property
    def runthere_home(self) -> Path:
        chosen = self.environ.get("RUNTHERE_HOME") or self.user_home / ".runthere"
        return Path(os.path.abspath(chosen))


@dataclass
class Options:
    """What `install` was asked for. None: as the installed service has it, else the default.

    False turns a recorded Docker image or tunnel off.
    """

    boot: bool | None = None
    tunnel: str | bool | None = None
    stay_awake: bool | None = None
    bind: str | None = None
    port: int | None = None
    slots: int | None = None
    docker: str | bool | None = None
    docker_gpus: bool | None = None
    yes: bool = False
    limits: bounds.Limits | dict | None = None  # a dict changes only the limits it names
    docker_network: str | None = None
    reset: bool = False  # take nothing over from the installed service
    docker_shm_size: str | None = None


# What a reinstall takes over from service.json; bind and port are handled apart.
KEPT = ("boot", "tunnel", "stay_awake", "slots", "docker", "docker_gpus", "docker_network",
        "docker_shm_size")


def _recorded_limits(record: dict, changes: dict | None = None) -> bounds.Limits:
    usual = bounds.Limits(allow_battery=False).public()
    kept = record.get("limits") or {}
    return bounds.Limits(**{**usual, **{k: v for k, v in kept.items() if k in usual},
                            **(changes or {})})


def _with_recorded(options: Options, record: dict) -> Options:
    """The options given, and the installed service's settings for the rest."""
    old = {} if options.reset else record
    chosen = {name: getattr(options, name) for name in KEPT}
    for name, value in chosen.items():
        if value is None:
            chosen[name] = old.get(name)
    if options.docker is False:  # what only goes with an image goes with it
        for name in ("docker_gpus", "docker_network", "docker_shm_size"):
            if getattr(options, name) is None:
                chosen[name] = None
    limits = options.limits
    if not isinstance(limits, bounds.Limits):
        limits = _recorded_limits(old, limits)
    return replace(options, limits=limits, **{
        **chosen, "boot": bool(chosen["boot"]), "stay_awake": bool(chosen["stay_awake"]),
        "docker_gpus": bool(chosen["docker_gpus"]), "tunnel": None if chosen["tunnel"] is False else chosen["tunnel"],
        "docker": None if chosen["docker"] is False else chosen["docker"],
        "slots": 1 if chosen["slots"] is None else chosen["slots"]})


@dataclass
class Plan:
    """A checked installation, ready to be described and written."""

    home: Path
    bind: str
    port: int
    slots: int
    docker: str | None
    docker_gpus: bool
    stay_awake: bool
    boot: bool
    tunnel: str | None
    ssh: str | None
    python: str
    env: dict
    secrets_left_out: int
    limits: bounds.Limits = bounds.Limits(allow_battery=False)
    docker_network: str | None = None
    docker_shm_size: str | None = None

    @property
    def server(self) -> Path:
        return self.home / "server"

    def serve_argv(self) -> list[str]:
        argv = [self.python, "-m", "runthere", "serve", "--no-code",
                "--bind", self.bind, "--port", str(self.port)]
        if self.slots != 1:
            argv += ["--slots", str(self.slots)]
        if self.docker:
            argv += ["--docker", self.docker]
        if self.docker_gpus:
            argv.append("--docker-gpus")
        if self.docker_network:
            argv += ["--docker-network", self.docker_network]
        if self.docker_shm_size is not None:
            argv += ["--docker-shm-size", self.docker_shm_size]
        if self.stay_awake:
            argv.append("--stay-awake")
        return argv + bounds.flags(self.limits)

    def tunnel_argv(self) -> list[str]:
        forward = f"127.0.0.1:{self.port}:127.0.0.1:{self.port}"
        return [self.ssh, "-N", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
                "-o", "ServerAliveCountMax=3", "-R", forward, "--", self.tunnel]


# --- systemd and launchd ----------------------------------------------------

def unit_quote(value: str, command_line: bool = False) -> str:
    """Quote a word for a systemd unit: no specifiers, no variables, no splitting."""
    value = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if command_line:
        value = value.replace("$", "$$")
    return f'"{value}"'


def exec_line(argv: list[str]) -> str:
    # systemd does not expand variables in the program's own path, only in its arguments.
    # A path with a '$' in it is refused earlier, because argv[0] would still be expanded.
    words = [unit_quote(argv[0])] + [unit_quote(word, command_line=True) for word in argv[1:]]
    return "ExecStart=" + " ".join(words)


class Systemd:
    platform = "linux"

    def __init__(self, host: Host):
        self.host = host
        self._directory = None

    @property
    def directory(self) -> Path:
        """Where the user manager looks for units.

        That depends on the XDG_CONFIG_HOME it was started with, which a shell may not
        share. This shell's is used only when the manager cannot be asked.
        """
        if self._directory is None:
            self._ask_manager()
        return self._directory

    def _ask_manager(self) -> Result:
        environ, done = self.host.environ, self._ctl("show-environment")
        if not done.code:
            environ = dict(line.partition("=")[::2] for line in done.out.splitlines())
        config = environ.get("XDG_CONFIG_HOME", "")
        if config.startswith("$'") and config.endswith("'"):  # how it prints spaces
            config = re.sub(r"\\(.)", r"\1", config[2:-1])
        base = Path(config) if os.path.isabs(config) else self.host.user_home / ".config"
        self._directory = base / "systemd" / "user"
        return done

    def path(self, name: str) -> Path:
        return self.directory / UNITS[name]

    def _ctl(self, *args: str) -> Result:
        return self.host.call("systemctl", "--user", *args, timeout=wait_for(args))

    def _must(self, *args: str) -> None:
        done = self._ctl(*args)
        if done.code:
            raise RunthereError(f"`systemctl --user {' '.join(args)}` failed: "
                                f"{_clean(done.err or done.out)}")

    def check(self) -> None:
        done = self._ask_manager()
        if done.code:
            raise RunthereError(
                "cannot reach your systemd user manager, so there is nothing to run a service "
                f"({_clean(done.err) or 'systemctl failed'}). Run this from your own login or ssh "
                "session, not through su or sudo. Containers and WSL without systemd cannot do "
                "this; keep `runthere serve` open in a terminal there."
            )

    def active(self, name: str) -> bool:
        return self._ctl("is-active", UNITS[name]).code == 0

    def enabled(self, name: str) -> bool:
        return self._ctl("is-enabled", UNITS[name]).code == 0

    def reload(self) -> None:
        self._must("daemon-reload")

    def enable(self, name: str) -> None:
        self._must("enable", UNITS[name])

    def start(self, name: str) -> None:
        self._ctl("reset-failed", UNITS[name])  # or an earlier crash loop blocks the start
        self._must("restart", UNITS[name])

    def stop(self, name: str) -> None:
        self._must("stop", UNITS[name])

    def disable(self, name: str) -> None:
        self._must("disable", UNITS[name])

    def forget(self, name: str) -> None:
        self._ctl("reset-failed", UNITS[name])

    def ours(self, path: Path, name: str) -> bool:
        return path.read_bytes().startswith(HEADER.encode())

    def installed_home(self, path: Path) -> str | None:
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith(HOME_LINE):
                return line[len(HOME_LINE):]
        return None

    def render(self, name: str, plan: Plan) -> bytes:
        worker = name == "worker"
        env = plan.env if worker else {k: v for k, v in plan.env.items() if k == "PATH"}
        lines = [HEADER, HOME_LINE + str(plan.home), "[Unit]",
                 "Description=runthere worker" if worker else "Description=runthere ssh tunnel"]
        if worker:
            lines += ["StartLimitIntervalSec=300", "StartLimitBurst=5"]
        else:
            lines += ["StartLimitIntervalSec=0"]
        lines += ["", "[Service]", "Type=simple"]
        if worker:
            # Not the home folder: `python -m` imports from the current folder first.
            lines.append("WorkingDirectory=" + str(plan.server).replace("%", "%%"))
        lines += [f"Environment={unit_quote(f'{key}={value}')}" for key, value in env.items()]
        if worker:
            lines += [exec_line(plan.serve_argv()), "Restart=on-failure", "RestartSec=10",
                      "KillMode=mixed", f"TimeoutStopSec={STOP_SECONDS}",
                      # A job that runs out of memory must not stop the worker.
                      "OOMPolicy=continue"]
        else:
            lines += [exec_line(plan.tunnel_argv()), "Restart=always", "RestartSec=15"]
        lines += ["", "[Install]", "WantedBy=default.target", ""]
        return "\n".join(lines).encode()

    file_mode = 0o600

    def log_hint(self, plan_home: Path) -> str:
        return "journalctl --user -u runthere.service -f"

    def log_tail(self, name: str, home: Path) -> str:
        done = self.host.call("journalctl", "--user", "-u", UNITS[name], "-n", "8",
                              "--no-pager", "-o", "cat")
        return done.out if not done.code else ""

    def stop_hint(self, tunnel: bool) -> str:
        units = " ".join(UNITS[n] for n in NAMES if tunnel or n == "worker")
        return f"systemctl --user stop {units}"

    def start_hint(self, name: str) -> str:
        return f"systemctl --user restart {UNITS[name]}"


class Launchd:
    platform = "darwin"
    file_mode = 0o644

    def __init__(self, host: Host):
        self.host = host
        self.directory = host.user_home / "Library" / "LaunchAgents"
        self.domain = f"gui/{host.uid}"

    def path(self, name: str) -> Path:
        return self.directory / f"{LABELS[name]}.plist"

    def _ctl(self, *args: str) -> Result:
        return self.host.call("launchctl", *args, timeout=wait_for(args))

    def _print(self, name: str) -> Result:
        return self._ctl("print", f"{self.domain}/{LABELS[name]}")

    def check(self) -> None:
        done = self._ctl("print", self.domain)
        if done.code:
            raise RunthereError(
                "cannot reach the desktop session's launchd. Log in on the Mac's own screen "
                f"first, then run this again ({_clean(done.err) or 'launchctl failed'})."
            )

    def loaded(self, name: str) -> bool:
        return self._print(name).code == 0

    def active(self, name: str) -> bool:
        done = self._print(name)
        return done.code == 0 and re.search(r"^\s*state = running\s*$", done.out, re.M) is not None

    def enabled(self, name: str) -> bool:
        return self.path(name).exists()

    def reload(self) -> None:
        pass  # launchd reads the file when the agent is loaded

    def enable(self, name: str) -> None:
        self._ctl("enable", f"{self.domain}/{LABELS[name]}")

    def start(self, name: str) -> None:
        self.stop(name)
        for _ in range(5):  # unloading finishes a moment after `bootout` returns
            done = self._ctl("bootstrap", self.domain, str(self.path(name)))
            if not done.code:
                return
            self.host.sleep(1)
        raise RunthereError(f"`launchctl bootstrap` failed: {_clean(done.err or done.out)}")

    def stop(self, name: str) -> None:
        if not self.loaded(name):
            return
        done = self._ctl("bootout", f"{self.domain}/{LABELS[name]}")
        for _ in range(TRIES):
            if not self.loaded(name):
                return
            self.host.sleep(0.5)
        raise RunthereError(f"`launchctl bootout` did not stop {LABELS[name]}: {_clean(done.err)}")

    def disable(self, name: str) -> None:
        pass  # without the file it is not loaded again

    def forget(self, name: str) -> None:
        pass

    def _read(self, path: Path) -> dict:
        try:
            data = plistlib.loads(path.read_bytes())
        except Exception:  # not a plist at all
            return {}
        return data if isinstance(data, dict) else {}

    def ours(self, path: Path, name: str) -> bool:
        data = self._read(path)
        argv = data.get("ProgramArguments") or [""]
        if data.get("Label") != LABELS[name]:
            return False
        if name == "worker":
            return argv[1:5] == ["-m", "runthere", "serve", "--no-code"]
        return os.path.basename(argv[0]) == "ssh"

    def installed_home(self, path: Path) -> str | None:
        return self._read(path).get("EnvironmentVariables", {}).get("RUNTHERE_HOME")

    def render(self, name: str, plan: Plan) -> bytes:
        worker = name == "worker"
        log = str(plan.server / "service.log")
        env = plan.env if worker else {k: v for k, v in plan.env.items()
                                       if k in ("PATH", "RUNTHERE_HOME")}
        data = {
            "Label": LABELS[name],
            "ProgramArguments": plan.serve_argv() if worker else plan.tunnel_argv(),
            "EnvironmentVariables": env,
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False} if worker else True,
            "ThrottleInterval": 10 if worker else 15,
            "StandardOutPath": log,
            "StandardErrorPath": log,
        }
        if worker:
            data.update(WorkingDirectory=str(plan.server), ExitTimeOut=30,
                        ProcessType="Interactive")  # or macOS throttles the jobs
        return plistlib.dumps(data)

    def log_hint(self, plan_home: Path) -> str:
        return f"tail -f {plan_home / 'server' / 'service.log'}"

    def log_tail(self, name: str, home: Path) -> str:
        try:
            with open(home / "server" / "service.log", "rb") as handle:
                handle.seek(max(0, os.fstat(handle.fileno()).st_size - 4096))
                return "\n".join(handle.read().decode(errors="replace").splitlines()[-8:])
        except OSError:
            return ""

    def stop_hint(self, tunnel: bool) -> str:
        labels = [LABELS[n] for n in NAMES if tunnel or n == "worker"]
        return "; ".join(f"launchctl bootout {self.domain}/{label}" for label in labels)

    def start_hint(self, name: str) -> str:
        if self.loaded(name):
            return f"launchctl kickstart -k {self.domain}/{LABELS[name]}"
        return f"launchctl bootstrap {self.domain} {shlex.quote(str(self.path(name)))}"


def backend_for(host: Host):
    if host.platform.startswith("linux"):
        return Systemd(host)
    if host.platform == "darwin":
        return Launchd(host)
    raise RunthereError("`runthere service` works on Linux and macOS only")


# --- small helpers ----------------------------------------------------------

def _clean(text: str, limit: int = 600) -> str:
    """Another program's words, made safe for the terminal."""
    text = "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in text)
    return text.strip()[-limit:]


def _check_text(value: str, what: str) -> str:
    if any(unicodedata.category(ch) in ("Cc", "Cs") for ch in value):
        raise RunthereError(f"{what} contains a newline, another control character or bytes "
                            "that are not UTF-8, which a service file cannot hold. Fix or "
                            "unset it and try again. Nothing was installed.")
    return value


def _linked_python(path: str) -> str:
    """The same Python through Homebrew's `opt` link, when `path` is in its Cellar.

    A folder in the Cellar is named after a version, and `brew upgrade` deletes it.
    """
    match = re.fullmatch(r"(.*)/Cellar/([^/]+)/[^/]+/(.+)", path)
    if match:
        prefix, formula, rest = match.groups()
        linked = f"{prefix}/opt/{formula}/{rest}"
        if os.path.exists(linked):
            return linked
    return path


def _load(path: Path) -> dict:
    """A JSON object from disk, or an empty one."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def lock_held(path: Path) -> bool:
    """Whether `runthere serve` holds its lock. Creates nothing.

    The probe asks for a shared lock, so that it and `worker status` never see each other.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(descriptor)
    return False


def live_tokens(server: Path) -> int | None:
    try:
        tokens = WorkerAuth(server).list_tokens()
        return sum(1 for entry in tokens.values()
                   if entry["expires"] is None or entry["expires"] > time.time())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _unfinished_jobs(server: Path) -> int:
    records = (_load(path) for path in server.glob("jobs/*/job.json"))
    return sum(1 for job in records if job and job.get("state") not in jobs.FINISHED)


def _linger(host: Host) -> bool:
    done = host.call("loginctl", "show-user", "-p", "Linger", host.user)
    return done.code == 0 and "Linger=yes" in done.out.split()


def _stamp(path: Path):
    try:
        status = path.stat()
    except OSError:
        return None
    return status.st_ino, status.st_mtime_ns


def _port_problem(bind: str, port: int) -> str | None:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((bind, port))
        except OSError as exc:
            return exc.strerror or str(exc)
    return None


def _write(path: Path, content: bytes, mode: int) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".runthere-")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(content)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def _make_dirs(path: Path, made: list) -> None:
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
        made.append(directory)


def _existing(backend) -> dict:
    """Our service files that are there, refusing to go near anyone else's."""
    found = {}
    for name in NAMES:
        path = backend.path(name)
        if path.is_symlink() or (path.exists() and not backend.ours(path, name)):
            raise RunthereError(f"{path} exists but `runthere service install` did not write it. "
                                "Move it away first; it was left untouched.")
        if path.exists():
            found[name] = path
    return found


def _installed_record(host: Host, backend, found: dict) -> tuple[Path, dict]:
    """Where the installed service keeps its state, and what was recorded there."""
    home = None
    if "worker" in found:
        home = backend.installed_home(found["worker"])
    home = Path(home) if home else host.runthere_home
    return home, _load(home / "server" / "service.json")


def _refuse_identity(host: Host) -> None:
    if host.uid == 0:
        raise RunthereError("do not run this as root or with sudo: every token would then be "
                            "able to run commands as root. Run it as yourself.")
    if host.environ.get("RUNTHERE_JOB_ID"):
        raise RunthereError("this is a runthere job. Only the owner of this computer can change "
                            "its background service, from their own terminal or ssh session.")


# --- install ----------------------------------------------------------------

def make_plan(host: Host, options: Options, record: dict | None = None) -> Plan:
    """Check the options and the machine. Writes nothing."""
    record = record or {}
    new_tunnel = options.tunnel
    options = _with_recorded(options, record)
    home = host.runthere_home
    _check_text(str(home), "RUNTHERE_HOME")
    listen = _load(home / "server" / "listen.json")

    tunnel = options.tunnel
    ssh = None
    if tunnel is not None:
        if (not tunnel or tunnel.startswith("-") or any(ch.isspace() for ch in tunnel)
                or not tunnel.isprintable()):
            raise RunthereError("--tunnel takes user@host as you would give it to ssh, with no "
                                "spaces and not starting with '-'")
        ssh = shutil.which("ssh", path=host.environ.get("PATH", os.defpath))
        if not ssh:
            raise RunthereError("--tunnel needs the ssh command, which is not installed")

    last = {key: record.get(key) or listen.get(key) for key in ("bind", "port")}
    bind = options.bind or ("127.0.0.1" if new_tunnel else last["bind"] or "0.0.0.0")
    port = options.port if options.port is not None else last["port"] or DEFAULT_PORT
    if not isinstance(bind, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", bind):
        raise RunthereError("--bind takes an IPv4 address or a host name")
    if type(port) is not int or not 0 < port < 65536:
        raise RunthereError("--port must be a number from 1 to 65535")
    if tunnel and bind not in ("127.0.0.1", "0.0.0.0", "localhost"):
        raise RunthereError("the tunnel connects to 127.0.0.1, so with --tunnel the worker must "
                            "listen there (leave out --bind, or remove the tunnel with "
                            "--no-tunnel)")
    if options.slots < 1:
        raise RunthereError("--slots must be at least 1")
    if options.docker_gpus and not options.docker:
        raise RunthereError("--docker-gpus only makes sense together with --docker")
    if options.docker_network is not None:
        if options.docker_network not in jobs.DOCKER_NETWORKS:
            raise RunthereError("--docker-network can only be none")
        if not options.docker:
            raise RunthereError("--docker-network only makes sense together with --docker")
    jobs.check_docker_shm_size(options.docker_shm_size, options.docker)

    env, left_out = {}, 0
    for key in sorted(host.environ):
        if key in ("HOME", "USER", "LOGNAME") or key.startswith("XDG_"):
            continue  # the service manager knows these better than this shell
        if key not in jobs.ENV_NAMES:
            if not key.startswith(jobs.ENV_PREFIXES):
                continue
            if SECRET_NAME.search(key):
                left_out += 1
                continue
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            env[key] = _check_text(host.environ[key], f"the variable {key}")
    env["RUNTHERE_HOME"] = str(home)
    # What `serve` would refuse, refused here: not after the yes, by a worker that will not start.
    problem = bounds.cannot_enforce(options.limits, options.docker, dict(host.environ),
                                    host.platform)
    if problem:
        if record.get("limits") and not options.reset:
            problem += " A limit that the installed service has is dropped with --reset."
        raise RunthereError(problem)

    if options.docker is not None:
        if (not options.docker or options.docker.startswith("-") or not options.docker.isprintable()
                or any(ch.isspace() for ch in options.docker)):
            raise RunthereError("--docker takes an image name")
        if not shutil.which("docker", path=env.get("PATH", os.defpath)):
            raise RunthereError("jobs are to run in Docker, but the docker command is not "
                                "installed (--no-docker runs them without)")
        if host.environ.get("DOCKER_HOST"):
            env["DOCKER_HOST"] = _check_text(host.environ["DOCKER_HOST"],
                                             "the variable DOCKER_HOST")

    python = _linked_python(_check_text(host.executable or "", "the path of Python"))
    if not os.path.isabs(python):
        raise RunthereError("cannot tell where this Python is, so a service could not start it")
    if host.platform.startswith("linux") and any(ch in python for ch in "\"'\\$"):
        raise RunthereError("systemd cannot reliably start a program whose path holds quotes, "
                            f"backslashes or '$': {python}")
    return Plan(home, bind, port, options.slots, options.docker, options.docker_gpus,
                options.stay_awake, options.boot, tunnel, ssh, python, env, left_out,
                options.limits, options.docker_network, options.docker_shm_size)


def _check_python(host: Host, plan: Plan) -> None:
    """The service starts without this shell, so see that runthere still imports."""
    environment = {**plan.env, "HOME": str(host.user_home)}
    done = host.call(plan.python, "-m", "runthere", "--version", env=environment, cwd="/")
    if done.code:
        raise RunthereError(
            f"{plan.python} cannot run runthere outside this shell, so a service could not "
            "either. Install it properly (for example `pipx install`) and run that one. "
            f"{_clean(done.err, 200)}"
        )


def _check_login(host: Host, plan: Plan) -> list[str]:
    """Refuse a tunnel that cannot log in without a person. Returns warnings."""
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", plan.tunnel, "true"]
    done = host.call(*argv)
    if done.code:
        raise RunthereError(
            f"ssh cannot log in to {plan.tunnel} by itself: {_clean(done.err, 300)}\n"
            "A tunnel in the background cannot type a password or accept a new host key. Run "
            f"`ssh {plan.tunnel}` once to check the host key, set up key login (ssh-keygen, "
            "ssh-copy-id), then try again. Nothing was installed."
        )
    if host.environ.get("SSH_AUTH_SOCK"):
        without = {k: v for k, v in host.environ.items() if k != "SSH_AUTH_SOCK"}
        if host.call(*argv, env=without).code:
            return ["The login works only with your ssh agent. After a reboot or logout the "
                    "tunnel keeps failing until an agent holds the key again."]
    return []


def _reach(host: Host, plan: Plan) -> str:
    if plan.bind.startswith("127.") or plan.bind == "localhost":
        text = "programs on this computer, including those of other accounts on it"
        if plan.tunnel:
            text += f", and every account on {plan.tunnel} through the tunnel"
        return text
    if plan.bind == "0.0.0.0":
        return (f"any computer that can connect to this one ({', '.join(host.addresses())}); "
                "do not forward the port from your router")
    return f"any computer that can connect to {plan.bind}"


def describe(host: Host, backend, plan: Plan, *, linger: bool, record: dict,
             warnings: list[str], files: list[Path]) -> list[str]:
    """What the owner agrees to."""
    tokens = live_tokens(plan.server)
    linux = backend.platform == "linux"
    stays_on = linger and not record.get("linger_enabled_by_tool")  # not ours to turn off
    if linux and (stays_on or plan.boot):
        starts = "when this computer boots, with nobody logged in"
        if linger and not plan.boot:
            starts += " (lingering is already on for your account)"
    else:
        starts = "when you log in"
    lines = ["This sets up a background service on this computer.", ""]

    def row(label: str, text: str) -> None:
        lines.append(f"  {label:<13}{text}")

    for number, path in enumerate(files):
        row("" if number else "Writes", str(path))
    row("Starts", f"{starts}; restarted if it crashes")
    row("Listens on", f"{plan.bind} port {plan.port}")
    row("Reachable by", _reach(host, plan) + ". A token is needed for everything but pairing.")
    row("Tokens", "cannot tell (tokens.json is damaged)" if tokens is None else
        f"{tokens} token(s) can run commands here now" + (" (runthere tokens)" if tokens else ""))
    pairing = _load(plan.server / "pairing.json").get("expires")
    if isinstance(pairing, (int, float)) and pairing > time.time():
        row("Pairing", "a code is open now and stays valid until it expires or is used")
    offline = ", without network" if plan.docker_network == "none" else ""
    row("Slots", f"{plan.slots} job(s) at once")
    row("Jobs run", f"in the Docker image {plan.docker}{offline}" if plan.docker else
        f"as {host.user}, with access to everything you can access")
    if plan.docker_shm_size is not None:
        row("Shared memory", plan.docker_shm_size + " per container")
    row("Limits", plan.limits.summary())
    if plan.tunnel:
        row("Tunnel", f"keeps `ssh -R` open to {plan.tunnel}")
    if plan.boot and linux and not linger:
        row("Lingering", "turns it on for your account (all your user services then run without "
            "a login); `service remove` turns it off")
    if plan.boot and not linux:
        row("No --boot", "macOS starts it only after you log in; --boot changes nothing here")
    row("Sleep", "kept awake on mains power, as far as this system allows" if plan.stay_awake else
        "kept awake only while jobs run; an idle computer may sleep and then cannot be "
        "reached (--stay-awake)")
    row("Copies", "these variables of this shell into the file: " + ", ".join(sorted(plan.env)))
    if plan.secrets_left_out:
        row("", f"{plan.secrets_left_out} whose name looks like a secret left out")
    if record:
        row("Replaces", "the installed service; it restarts")
        for name in ("bind", "port", "slots"):
            new = getattr(plan, name)
            if record.get(name) and record[name] != new:
                verb = "change" if name == "slots" else "changes"
                row("", f"{name} {verb} from {record[name]} to {new}")
        if record.get("tunnel") != plan.tunnel and plan.tunnel:
            row("", f"a tunnel to {plan.tunnel} is added")
        if record.get("docker") != plan.docker and plan.docker:
            row("", f"jobs run in {plan.docker} from now on")
        if record.get("docker_gpus") != plan.docker_gpus and "docker_gpus" in record:
            row("", "containers get the GPUs" if plan.docker_gpus else
                "containers no longer get the GPUs")
        if plan.docker_network and record.get("docker_network") != plan.docker_network:
            row("", "containers no longer get network access")
        if record.get("docker_shm_size") and plan.docker and not plan.docker_shm_size:
            row("", "shared memory returns to Docker's default")
        if record.get("stay_awake") != plan.stay_awake and "stay_awake" in record:
            row("", "kept awake when idle from now on" if plan.stay_awake else
                "no longer kept awake when idle")
        if linux and record.get("boot") != plan.boot and "boot" in record:
            row("", "--boot is added" if plan.boot else "--boot is dropped")
        if record.get("tunnel") and record["tunnel"] != plan.tunnel:
            row("", f"the tunnel to {record['tunnel']} is removed")
        if record.get("limits") and record["limits"] != plan.limits.public():
            row("", "the limits on jobs change to those above")
        if record.get("docker") and record["docker"] != plan.docker:
            row("", f"jobs no longer run in {record['docker']}")
        if record.get("docker_network") and plan.docker and not plan.docker_network:
            row("", "containers get network access again")
        if record.get("linger_enabled_by_tool") and not plan.boot:
            row("", "lingering, which runthere turned on, is turned off")
        unfinished = _unfinished_jobs(plan.server)
        if unfinished:
            row("", f"{unfinished} unfinished job(s) are lost by the restart")
    row("Remove with", "runthere service remove")
    if re.search(r"^(/tmp/|/private/tmp/|/var/folders/)|/\.cache/uv/|/uv/cache/", plan.python):
        warnings = warnings + [f"{plan.python} is in a temporary or cache folder. If it is "
                               "cleaned up the service stops working; install with pipx first."]
    if plan.bind not in ("0.0.0.0", "localhost") and not plan.bind.startswith("127."):
        warnings = warnings + [f"If {plan.bind} is not up within about a minute of a start, the "
                               "service gives up until it is started again."]
    if linux and "microsoft" in host.release.lower():
        warnings = warnings + ["This is WSL, which shuts down when no Windows program is using "
                               "it, with or without this service, and then nothing can reach the "
                               "worker. Keep a WSL window open."]
    if (record.get("tunnel") and not plan.tunnel
            and (plan.bind.startswith("127.") or plan.bind == "localhost")):
        warnings = warnings + ["Without the tunnel the worker still listens to this computer "
                               "only. Add --bind 0.0.0.0 to listen on the network."]
    for warning in warnings:
        lines += ["", f"Warning: {warning}"]
    return lines


def _wait_until_running(host: Host, backend, name: str, plan: Plan, before) -> None:
    steady = 0
    for _ in range(TRIES):
        up = backend.active(name)
        if up and name == "worker":
            # `serve` writes listen.json once it is listening. Look at the lock only after
            # that, so that looking cannot get in the way of it taking the lock.
            up = (_stamp(plan.server / "listen.json") != before
                  and lock_held(plan.server / "serve.lock"))
        steady = steady + 1 if up else 0
        if steady >= STEADY[name]:
            return
        host.sleep(0.5)
    tail = _clean(backend.log_tail(name, plan.home), 1500)
    hint = ""
    if name == "tunnel":
        hint = (f"\nIs port {plan.port} already taken on {plan.tunnel}, for example by a "
                "`runthere tunnel` still open in a terminal or by another worker? Stop it, or "
                "use another --port. The server must also allow TCP forwarding.")
    raise RunthereError(f"the {name} did not stay running, so the install was undone.{hint}"
                        + (f"\nIts last messages:\n{tail}" if tail else ""))


def install(options: Options, host: Host | None = None) -> int:
    host = host or Host()
    _refuse_identity(host)
    backend = backend_for(host)
    if not options.yes and not host.interactive():
        raise RunthereError("installing a service needs a person to agree: run this in a "
                            "terminal, or add --yes if you have decided already")
    backend.check()
    found = _existing(backend)
    old_home, record = _installed_record(host, backend, found)
    plan = make_plan(host, options, record)
    active = [name for name in found if backend.active(name)]

    ours_holds_lock = "worker" in active and old_home == plan.home
    if lock_held(plan.server / "serve.lock") and not ours_holds_lock:
        raise RunthereError("`runthere serve` is running on this computer. Stop it first "
                            "(Ctrl+C in its terminal), then install the service.")
    if not ("worker" in active and record.get("port") == plan.port):  # else it is ours
        problem = _port_problem(plan.bind, plan.port)
        if problem:
            raise RunthereError(f"cannot listen on {plan.bind}:{plan.port}: {problem}")
    _check_python(host, plan)
    warnings = _check_login(host, plan) if plan.tunnel else []

    linux = backend.platform == "linux"
    linger = linux and _linger(host)
    wanted = [name for name in NAMES if name == "worker" or plan.tunnel]
    record_path = plan.server / "service.json"
    files = [backend.path(n) for n in wanted] + [record_path]
    if not linux:
        files.append(plan.server / "service.log")
    for line in describe(host, backend, plan, linger=linger, record=record, warnings=warnings,
                         files=files):
        host.say(line)
    if not options.yes:
        host.say()
        if host.ask("Type yes to install: ").strip() != "yes":
            host.say("Nothing was installed.")
            return 125

    by_us = bool(record.get("linger_enabled_by_tool"))
    saved = {path: path.read_bytes() if path.exists() else None
             for path in [backend.path(n) for n in NAMES] + [record_path]}
    enabled = [name for name in found if backend.enabled(name)]
    made: list[Path] = []
    touched = turned_linger_on = False
    try:
        _make_dirs(plan.server, made)
        private_dir(plan.home)
        private_dir(plan.server)
        _make_dirs(backend.directory, made)
        if not linux:
            os.close(os.open(plan.server / "service.log", os.O_CREAT | os.O_WRONLY, 0o600))

        if "tunnel" in found and not plan.tunnel:
            touched = True
            backend.stop("tunnel")
            backend.disable("tunnel")
            backend.path("tunnel").unlink()
        for name in wanted:
            _write(backend.path(name), backend.render(name, plan), backend.file_mode)
        state = {
            "version": 1, "bind": plan.bind, "port": plan.port, "slots": plan.slots,
            "docker": plan.docker, "docker_gpus": plan.docker_gpus,
            "docker_network": plan.docker_network, "docker_shm_size": plan.docker_shm_size,
            "stay_awake": plan.stay_awake, "boot": plan.boot and linux, "tunnel": plan.tunnel,
            "python": plan.python, "linger_enabled_by_tool": by_us,
            "limits": plan.limits.public(),
        }
        write_json(record_path, state)
        backend.reload()

        before = _stamp(plan.server / "listen.json")
        touched = True
        for name in wanted:
            backend.enable(name)
            backend.start(name)
            _wait_until_running(host, backend, name, plan, before)

        if linux and plan.boot and not linger:
            done = host.call("loginctl", "enable-linger", host.user)
            turned_linger_on = not done.code
            if done.code or not _linger(host):
                raise RunthereError(
                    f"could not turn on lingering, which --boot needs: {_clean(done.err, 200)}\n"
                    f"Run `sudo loginctl enable-linger {host.user}` and install again, or "
                    "install without --boot. The install was undone."
                )
            linger = True
            write_json(record_path, {**state, "linger_enabled_by_tool": True})
        elif linux and by_us and not plan.boot:
            if host.call("loginctl", "disable-linger", host.user).code:
                host.say(f"Could not turn lingering off; run: loginctl disable-linger {host.user}")
            else:
                linger = False
                write_json(record_path, {**state, "linger_enabled_by_tool": False})
    except BaseException:
        _undo(host, backend, saved, touched, turned_linger_on, active, enabled, made)
        raise
    if old_home != plan.home:
        _unlink(old_home / "server" / "service.json")

    _report(host, backend, plan, linger)
    return 0


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _undo(host: Host, backend, saved: dict, touched: bool, turned_linger_on: bool,
          active: list, enabled: list, made: list) -> None:
    """Put everything back. Each step is tried even if an earlier one fails."""
    failed = []

    def attempt(step, *args) -> None:
        try:
            step(*args)
        except (RunthereError, OSError) as exc:
            failed.append(str(exc))

    if turned_linger_on:
        attempt(host.call, "loginctl", "disable-linger", host.user)
    if touched:
        for name in NAMES:
            if backend.path(name).exists():
                attempt(backend.stop, name)
                attempt(backend.disable, name)
    modes = {backend.path(name): backend.file_mode for name in NAMES}
    for path, content in saved.items():
        if content is None:
            attempt(_unlink, path)
        else:
            attempt(_write, path, content, modes.get(path, 0o600))
    attempt(backend.reload)
    if touched:
        for name in enabled:
            attempt(backend.enable, name)
        for name in active:
            attempt(backend.start, name)
    for directory in reversed(made):
        try:
            directory.rmdir()
        except OSError:
            pass  # not empty: the worker has put its certificate there, which stays
    if failed:
        host.say("Undoing the install was not complete: " + "; ".join(failed))
        host.say("Run `runthere service remove` to clear what is left.")


def _report(host: Host, backend, plan: Plan, linger: bool) -> None:
    say = host.say
    linux = backend.platform == "linux"
    port = "" if plan.port == DEFAULT_PORT else f" --port {plan.port}"
    say(f"\nInstalled and running: the worker is listening on {plan.bind} port {plan.port}.")
    if linger:
        say("  Logout   keeps running")
        say("  Reboot   starts again at boot (a computer that asks for a disk password at "
            "start waits for someone to type it)")
    else:
        say("  Logout   stops when you log out" + (" (--boot keeps it running)" if linux else ""))
        say("  Reboot   starts again when you next log in, not before"
            + ("" if linux else "; macOS has no earlier start for a user's agent"))
    say("  Sleep    closing the lid, running on battery or the system's power settings can "
        "still suspend this computer, and nothing can reach it then")
    until = "boot" if linger else "login"
    say(f"  Stop     runthere worker stop (the worker only, until your next {until}), or "
        + backend.stop_hint(bool(plan.tunnel)))
    say("  Remove   runthere service remove")
    say(f"  Logs     {backend.log_hint(plan.home)}")
    say("  Upgrade  after upgrading runthere, run `runthere service install` again")
    if not live_tokens(plan.server):
        say("\nNo pairing code is open. To connect a machine, run here: runthere code")
    else:
        say("\nMachines already paired keep working. To add one, run here: runthere code")
    if plan.tunnel:
        say(f"Then on {plan.tunnel}: runthere pair --ip 127.0.0.1{port}")
    elif plan.bind == "localhost" or plan.bind.startswith("127."):
        say(f"It listens only here, so pair from this computer: runthere pair --ip {plan.bind}{port}")
    else:
        address = host.addresses()[0] if plan.bind == "0.0.0.0" else plan.bind
        say(f"Then on the other machine: runthere pair --ip {address}{port}")


# --- status -----------------------------------------------------------------

def gather_status(host: Host) -> dict:
    backend = backend_for(host)
    found = _existing(backend)
    home, record = _installed_record(host, backend, found)
    server = home / "server"
    linux = backend.platform == "linux"
    try:
        backend.check()
        reachable = True
    except RunthereError:
        reachable = False
    listening = lock_held(server / "serve.lock")
    active = {name: backend.active(name) if reachable else None for name in NAMES}
    linger = _linger(host) if linux else False
    listen = _load(server / "listen.json") if "worker" in found else {}
    status = {
        "installed": "worker" in found,
        "platform": backend.platform,
        "running": bool(active["worker"] and listening),
        "service_active": active["worker"],
        "worker_listening": listening,
        "bind": record.get("bind") or listen.get("bind"),
        "port": record.get("port") or listen.get("port"),
        "slots": record.get("slots"),
        "docker": record.get("docker"),
        "docker_network": record.get("docker_network"),
        "docker_gpus": record.get("docker_gpus"),
        "docker_shm_size": record.get("docker_shm_size"),
        "limits": record.get("limits"),
        "stay_awake": bool(record.get("stay_awake")),
        "tunnel": ({"target": record.get("tunnel"), "active": active["tunnel"]}
                   if "tunnel" in found else None),
        "survives_logout": "worker" in found and linger,
        "starts": None if "worker" not in found else "boot" if linger else "login",
        "linger_enabled_by_runthere": bool(record.get("linger_enabled_by_tool")),
        "live_tokens": live_tokens(server),
        "files": [str(found[name]) for name in NAMES if name in found],
        "log": backend.log_hint(home) if "worker" in found else None,
        "problems": [],
    }
    problems = status["problems"]
    if "worker" in found:
        if not reachable:
            problems.append("cannot ask the service manager from this session, so whether the "
                            "service is active is unknown")
        elif not status["running"]:
            if listening:
                problems.append("a `runthere serve` started by hand is in the way of the "
                                "service; stop it")
            problems.append("the service is installed but the worker is not running; start it "
                            f"with: {backend.start_hint('worker')}")
        if "tunnel" in found and reachable and not active["tunnel"]:
            problems.append("the tunnel is not running; start it with: "
                            f"{backend.start_hint('tunnel')}")
        python = record.get("python")
        if python and not os.path.exists(python):
            problems.append(f"{python} is gone, so the service cannot start; "
                            "run `runthere service install` again")
    return status


def show_status(host: Host | None = None) -> int:
    host = host or Host()
    status = gather_status(host)
    if not status["installed"]:
        print("No background service is installed.")
        if status["worker_listening"]:
            print("`runthere serve` is running in a terminal; it stops when that closes.")
        else:
            print("To install one: runthere service install")
        return 0
    state = "running" if status["running"] else (
        "unknown" if status["service_active"] is None else "NOT running")
    print(f"runthere service: {state}")
    print(f"  Listens on   {status['bind']} port {status['port']}")
    print(f"  Starts       at {status['starts']}; "
          f"{'keeps running' if status['survives_logout'] else 'stops'} at logout")
    print(f"  Stay awake   {'yes, on mains power' if status['stay_awake'] else 'only while jobs run'}")
    if status["slots"] is not None:
        print(f"  Slots        {status['slots']} job(s) at once")
        if status["docker"]:
            network = status["docker_network"] or "Docker default"
            gpus = "yes" if status["docker_gpus"] else "no"
            shm = f", shared memory: {status['docker_shm_size']}" if status["docker_shm_size"] else ""
            print(f"  Jobs run     in the Docker image {status['docker']} (network: {network}, GPUs: {gpus}{shm})")
        else:
            print("  Jobs run     on the host")
    if isinstance(status["limits"], dict):
        print(f"  Limits       {_recorded_limits(status).summary()}")
    if status["tunnel"]:
        up = {True: "running", False: "NOT running", None: "unknown"}[status["tunnel"]["active"]]
        print(f"  Tunnel       {status['tunnel']['target']}: {up}")
    print(f"  Tokens       {status['live_tokens']} can run commands here")
    for number, path in enumerate(status["files"]):
        print(f"  {'' if number else 'Files':<13}{path}")
    print(f"  Logs         {status['log']}")
    print("  Remove       runthere service remove")
    for problem in status["problems"]:
        print(f"  Problem      {problem}")
    return 0


# --- remove -----------------------------------------------------------------

def remove(host: Host | None = None) -> int:
    host = host or Host()
    _refuse_identity(host)
    backend = backend_for(host)
    found = _existing(backend)
    home, record = _installed_record(host, backend, found)
    server = home / "server"
    record_path = server / "service.json"
    if found or record:
        backend.check()  # deleting the files of a service that cannot be stopped hides it
    else:
        try:
            backend.check()
        except RunthereError:
            host.say("No background service is installed.")
            return 0

    removed = []
    for name in reversed(NAMES):  # the tunnel first
        present = name in found
        if present or (record and backend.active(name)):
            backend.stop(name)
            if present:
                backend.disable(name)
                found[name].unlink()
            removed.append(name)
    if removed:
        backend.reload()
        for name in removed:
            backend.forget(name)

    if record.get("linger_enabled_by_tool") and backend.platform == "linux":
        done = host.call("loginctl", "disable-linger", host.user)
        if done.code:  # keep the record, so that running this again tries again
            raise RunthereError(
                "the service is removed, but lingering, which runthere turned on, could not be "
                f"turned off: {_clean(done.err, 200)}. Run: loginctl disable-linger {host.user}"
            )
        host.say("Turned off lingering, which runthere had turned on.")
    _unlink(record_path)

    host.say("Removed the background service." if removed else "No background service is installed.")
    if lock_held(server / "serve.lock"):
        host.say("A `runthere serve` started by hand is still running; this did not touch it.")
    tokens = live_tokens(server)
    if tokens:
        host.say(f"Tokens and job files are kept in {home}. {tokens} token(s) work again whenever "
                 "a worker runs here; to withdraw them: runthere revoke --all")
    return 0


# --- command line -----------------------------------------------------------

def cmd_install(args) -> int:
    return install(Options(
        boot=args.boot, tunnel=args.tunnel, stay_awake=args.stay_awake, bind=args.bind,
        port=args.port, slots=args.slots, docker=args.docker, docker_gpus=args.docker_gpus,
        yes=args.yes, limits=bounds.given(args) or None, docker_network=args.docker_network,
        reset=args.reset, docker_shm_size=args.docker_shm_size))


def cmd_status(args) -> int:
    if not args.json:
        return show_status()
    args.out.data = gather_status(Host())  # `cli.main` prints it
    return 0


def cmd_remove(args) -> int:
    return remove()


COMMANDS = (cmd_install, cmd_status, cmd_remove)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Fill in `runthere service`."""
    actions = parser.add_subparsers(dest="service_action", required=True, metavar="action")

    def action(name: str, help_text: str, handler) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=help_text, description=help_text)
        sub.set_defaults(handler=handler)
        return sub

    sub = action("install", "keep the worker running in the background (asks first); settings "
                 "not given stay as installed", cmd_install)

    def switch(name: str, help_text: str, off_help: str, **options) -> None:
        group = sub.add_mutually_exclusive_group()
        group.add_argument(f"--{name}", help=help_text, **{"default": None, **options})
        group.add_argument(f"--no-{name}", dest=name.replace("-", "_"), action="store_const",
                           const=False, help=off_help)

    switch("boot", "Linux: run from boot and after logout (turns on lingering)",
           "run only while you are logged in", action="store_true")
    switch("tunnel", "keep an SSH reverse tunnel open too", "remove the tunnel",
           metavar="USER@HOST")
    switch("stay-awake", "do not sleep while on mains power, even when idle",
           "stay awake only while jobs run", action="store_true")
    sub.add_argument("--bind", help="address to listen on (default: as last used)")
    sub.add_argument("--port", type=int, help="default: as last used")
    sub.add_argument("--slots", type=int, help="jobs to run at once (default 1)")
    switch("docker", "run every job inside this container image",
           "run jobs directly, not in a container", metavar="IMAGE")
    sub.add_argument("--docker-gpus", action="store_true", default=None,
                     help="give containers the GPUs")
    sub.add_argument("--docker-network", choices=jobs.DOCKER_NETWORKS,
                     help="none: containers get no network")
    sub.add_argument("--docker-shm-size", metavar="SIZE",
                     help="size of a container's /dev/shm (for example 1g)")
    sub.add_argument("--reset", action="store_true",
                     help="use the defaults for every setting not given here (the address and "
                          "port stay as last used)")
    sub.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    bounds.add_options(sub)
    sub.set_defaults(**dict.fromkeys(bounds.OPTIONS))  # None: not given

    sub = action("status", "show whether the service is installed and running", cmd_status)
    sub.add_argument("--json", action="store_true", help="print one JSON object on stdout")
    action("remove", "stop the service and delete its files", cmd_remove)
