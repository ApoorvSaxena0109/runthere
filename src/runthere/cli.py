"""The `runthere` command."""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import getpass
import json
import os
import shlex
import signal
import socket
import sys
import tarfile
import time
from pathlib import Path

from . import DEFAULT_PORT, RunthereError, __version__, archive, security, system
from .auth import WorkerAuth
from .client import Unreachable, Worker, pair
from .jobs import FINISHED, SECRET_NAME, find_docker
from .store import home, private_dir, read_json, server_dir, write_json

EXIT_RUNTHERE_ERROR = 125
EXIT_TIMEOUT = 124
EXIT_INTERRUPTED = 130
EXIT_STILL_RUNNING = 75
LOG_CHUNK = 64 * 1024  # most the worker returns per log request
SKILL_FILE = Path(__file__).with_name("SKILL.md")


def say(message: str = "") -> None:
    """Messages from runthere go to stderr, so stdout carries only job output."""
    print(message, file=sys.stderr, flush=True)


def ask(prompt: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return input().strip()
    except EOFError:
        say()
        raise RunthereError("no input available; pass the values as options (see --help)") from None


def when(timestamp: float | None) -> str:
    if not timestamp:
        return "never"
    return datetime.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


# --- saved workers ---------------------------------------------------------

def load_hosts() -> dict:
    return read_json(home() / "hosts.json", {"default": None, "hosts": {}})


def save_host(name: str, token: str, replace: bool = False) -> str:
    """Save a token and return the name used; never silently displace another machine."""
    private_dir(home())
    config = load_hosts()
    fingerprint = security.decode_token(token)["fingerprint"]
    base, number = name, 1
    while not replace and name in config["hosts"]:
        if security.decode_token(config["hosts"][name]["token"])["fingerprint"] == fingerprint:
            break
        number += 1
        name = f"{base}-{number}"
    config["hosts"][name] = {"token": token}
    config["default"] = config["default"] or name
    write_json(home() / "hosts.json", config)
    return name


def announce(name: str) -> None:
    say(f"Saved worker '{name}'.")
    default = load_hosts()["default"]
    if default != name:
        say(f"The default is still '{default}'. Switch with: runthere use {name}")


def resolve_token(name: str | None) -> str:
    if not name and os.environ.get("RUNTHERE_TOKEN"):
        return os.environ["RUNTHERE_TOKEN"]
    config = load_hosts()
    name = name or config["default"]
    if not name:
        raise RunthereError("no worker yet. Run `runthere pair`, or set RUNTHERE_TOKEN")
    if name not in config["hosts"]:
        raise RunthereError(f"no saved worker called {name!r} (see `runthere hosts`)")
    return config["hosts"][name]["token"]


def connect(args) -> Worker:
    return Worker(resolve_token(args.host), os.environ.get("RUNTHERE_ADDRESS"))


# --- commands on the worker ------------------------------------------------

def print_code(code: str, ttl: int) -> None:
    say(f"\n    Pairing code:  {code}\n")
    say(f"    Works once, for {ttl // 60} minutes. Get another with `runthere code`.")


def cmd_serve(args) -> int:
    from .server import WorkerServer

    directory = server_dir()
    instance = open(directory / "serve.lock", "a")
    try:
        fcntl.flock(instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise RunthereError("`runthere serve` is already running on this machine") from None

    if args.docker and not find_docker():
        raise RunthereError("--docker was given but the docker command is not installed")
    if args.docker_gpus and not args.docker:
        raise RunthereError("--docker-gpus only makes sense together with --docker")

    try:
        server = WorkerServer(
            (args.bind, args.port), directory, slots=args.slots, docker_image=args.docker,
            docker_gpus=args.docker_gpus, max_upload_mb=args.max_upload_mb,
            keep_days=args.keep_days,
        )
    except OSError as exc:
        raise RunthereError(f"cannot listen on {args.bind}:{args.port}: {exc.strerror}") from exc
    write_json(directory / "listen.json", {"bind": args.bind, "port": args.port})

    local_only = args.bind.startswith("127.")
    addresses = [args.bind] if args.bind != "0.0.0.0" else system.local_addresses()
    say(f"runthere {__version__} is sharing this machine ({socket.gethostname()})")
    say(f"  address      {', '.join(addresses)}   port {args.port}")
    say(f"  isolation    {'Docker image ' + args.docker if args.docker else 'none: jobs run as ' + getpass.getuser()}")
    say(f"  fingerprint  {server.fingerprint[:16]}...")
    if not args.no_code:
        print_code(server.auth.create_code(args.code_ttl, args.token_days), args.code_ttl)
        port = "" if args.port == DEFAULT_PORT else f" --port {args.port}"
        say(f"\n  On the other machine:  runthere pair --ip {addresses[0]}{port}")
        if local_only:
            say(f"  and on this one:       runthere tunnel user@that-machine{port}")
    say("\n  Or create a token here and paste it there:  runthere new-token")
    say("\nWaiting for jobs. Press Ctrl+C to stop.")

    # One ignored from outside (nohup, a background shell) stays ignored.
    stops = [signal.SIGTERM] + [s for s in (signal.SIGINT, signal.SIGHUP)
                                if signal.getsignal(s) != signal.SIG_IGN]

    def stop(signum, frame):
        # A second signal must not cut the clean-up short and leave jobs running. A handler
        # that does nothing, not SIG_IGN, which a job starting just now would inherit.
        for each in stops:
            signal.signal(each, lambda *_: None)
        raise KeyboardInterrupt

    for each in stops:
        signal.signal(each, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        with contextlib.suppress(OSError):  # the terminal may be gone
            say("\nStopping; running jobs are being cancelled.")
    finally:
        server.server_close()
    return 0


def cmd_code(args) -> int:
    auth = WorkerAuth(server_dir())
    print_code(auth.create_code(args.code_ttl, args.token_days), args.code_ttl)
    return 0


def cmd_new_token(args) -> int:
    directory = server_dir()
    listen = read_json(directory / "listen.json", {"bind": "0.0.0.0", "port": DEFAULT_PORT})
    ip = args.ip
    if not ip:
        ip = system.local_addresses()[0] if listen["bind"] == "0.0.0.0" else listen["bind"]
    port = args.port or listen["port"]
    fingerprint = security.ensure_certificate(directory)[2]
    label = args.name or "created on this machine"
    token_id, secret, expires = WorkerAuth(directory).issue(label, args.token_days)

    say(f"Token {token_id} for {ip}:{port}, expires: {when(expires)}. It is shown only once.\n")
    print(security.encode_token(ip, port, fingerprint, secret), flush=True)
    say("\nOn the machine that will use it:  runthere login    (then paste the token)")
    say("Keep `runthere serve` running here.")
    return 0


def cmd_tokens(args) -> int:
    tokens = WorkerAuth(server_dir()).list_tokens()
    if not tokens:
        say("No tokens have been issued.")
        return 0
    print(f"{'ID':<10}{'CREATED':<18}{'EXPIRES':<18}LABEL")
    for token_id, entry in tokens.items():
        print(f"{token_id:<10}{when(entry['created']):<18}{when(entry['expires']):<18}{entry['label']}")
    return 0


def cmd_revoke(args) -> int:
    auth = WorkerAuth(server_dir())
    if bool(args.token_id) == args.all:
        raise RunthereError("give one token ID, or --all")
    if args.all:
        auth.close_pairing()  # first, or a waiting code could issue a token just afterwards
    targets = list(auth.list_tokens()) if args.all else [args.token_id]
    for token_id in targets:
        if not auth.revoke(token_id):
            raise RunthereError(f"no token with ID {token_id}")
        say(f"Revoked {token_id}.")
    return 0


def cmd_tunnel(args) -> int:
    forward = f"127.0.0.1:{args.port}:127.0.0.1:{args.port}"
    say(f"Forwarding port {args.port} on {args.target} back to this machine.")
    say(f"On {args.target}, pair using the IP 127.0.0.1. Keep this running; Ctrl+C closes it.")
    os.execvp("ssh", [
        "ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
        "-R", forward, "--", args.target,
    ])


# --- commands on the client ------------------------------------------------

def warn_visible(advice: str) -> None:
    say("runthere: note: command-line arguments are visible to other users of this machine. "
        + advice)


def cmd_pair(args) -> int:
    if args.code:
        warn_visible("Leave out --code to be asked for it instead.")
    ip = args.ip or ask("IP address of the machine to use: ")
    code = args.code or ask("Pairing code shown on that machine: ")
    if not ip or not code:
        raise RunthereError("both the IP address and the code are needed")
    label = f"{getpass.getuser()}@{socket.gethostname()}"
    token, result = pair(ip, args.port, code, label)

    name = save_host(args.name or Worker(token).status()["hostname"], token, replace=bool(args.name))
    say(f"\nPaired. Token {result['token_id']} expires: {when(result['expires'])}.")
    announce(name)
    say("\nYour token (keep it secret; it can run commands on that machine):\n")
    print(token, flush=True)
    say("\nTry it:  runthere status")
    return 0


def cmd_login(args) -> int:
    token = args.token
    if token:
        warn_visible("Run `runthere login` alone to be asked for the token instead.")
    if not token:
        if sys.stdin.isatty():
            token = getpass.getpass("Paste the token: ")
        else:
            token = sys.stdin.readline()
    token = token.strip()
    worker = Worker(token, os.environ.get("RUNTHERE_ADDRESS"))
    name = save_host(args.name or worker.status()["hostname"], token, replace=bool(args.name))
    announce(name)
    return 0


def cmd_skill(args) -> int:
    """Teach a coding agent to use runthere."""
    text = SKILL_FILE.read_text()
    if not args.install:
        print(text, end="")
        return 0
    target = Path(args.dir).expanduser() / "runthere" / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    say(f"Installed the agent skill at {target}")
    return 0


def cmd_token(args) -> int:
    print(resolve_token(args.host))
    return 0


def cmd_hosts(args) -> int:
    config = load_hosts()
    if not config["hosts"]:
        say("No saved workers. Run `runthere pair`.")
        return 0
    for name, entry in config["hosts"].items():
        details = security.decode_token(entry["token"])
        marker = "*" if name == config["default"] else " "
        print(f"{marker} {name:<24}{details['host']}:{details['port']}")
    return 0


def cmd_use(args) -> int:
    config = load_hosts()
    if args.name not in config["hosts"]:
        raise RunthereError(f"no saved worker called {args.name!r}")
    config["default"] = args.name
    write_json(home() / "hosts.json", config)
    say(f"Default worker is now '{args.name}'.")
    return 0


def cmd_forget(args) -> int:
    config = load_hosts()
    if config["hosts"].pop(args.name, None) is None:
        raise RunthereError(f"no saved worker called {args.name!r}")
    if config["default"] == args.name:
        config["default"] = next(iter(config["hosts"]), None)
    write_json(home() / "hosts.json", config)
    say(f"Forgot '{args.name}'. The token stays valid until revoked on that machine.")
    return 0


def cmd_status(args) -> int:
    info = connect(args).status()
    if args.json:
        print(json.dumps(info))
        return 0
    memory = info["memory_gb"]
    free = "" if memory["available"] is None else f"{memory['available']} GB free of "
    state = "free" if info["active_jobs"] < info["slots"] else "busy"
    print(f"{info['hostname']}  ({info['os']})  {state}: {info['active_jobs']} job(s), {info['slots']} slot(s)")
    print(f"  CPU     {info['cpus']} cores, load {info['load']}")
    print(f"  Memory  {free}{memory['total']} GB")
    for gpu in info["gpus"]:
        print(f"  GPU     {gpu['name']}, {gpu['memory_free_mb']} of {gpu['memory_total_mb']} MB free, "
              f"{gpu['busy_percent']}% busy")
    if not info["gpus"]:
        print("  GPU     none detected")
    if info["docker_image"]:
        print(f"  Docker  jobs run in {info['docker_image']}")
    return 0


def exit_status(state: str, code: int | None) -> int:
    """The exit code runthere itself returns for a finished job."""
    if state == "succeeded":
        return 0
    if state == "timeout":
        return EXIT_TIMEOUT
    if state == "cancelled":
        return EXIT_INTERRUPTED
    if code is None:
        return EXIT_RUNTHERE_ERROR
    return code if code >= 0 else 128 - code


def follow(worker: Worker, job_id: str, max_wait: float | None = None) -> int | None:
    """Stream a job's output. Returns its exit status, or None if `max_wait` ran out."""
    deadline = None if max_wait is None else time.monotonic() + max_wait
    offset, failures = 0, 0
    while True:
        remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
        try:
            data, offset, state, code = worker.read_log(
                job_id, offset, None if remaining is None else min(remaining, 20)
            )
            failures = 0
        except Unreachable as exc:
            failures += 1
            if failures > 10 or remaining == 0:
                raise RunthereError(
                    f"{exc}\nThe job may still be running. Resume with: runthere logs {job_id} -f"
                ) from exc
            time.sleep(3)
            continue
        if data:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        if state in FINISHED:
            # The worker reads the state before the log, so a short chunk is the last one.
            if len(data) < LOG_CHUNK:
                say(f"runthere: job {job_id} {state}")
                return exit_status(state, code)
        elif remaining == 0:
            return None


def wait_command(job_id: str, host: str | None, outputs: list[str], into: str | None) -> str:
    """The command that picks a job up again without losing any of the options."""
    parts = ["runthere", "wait", job_id]
    if host:
        parts += ["--host", host]
    for path in outputs:
        parts += ["-o", path]
    if outputs and into:
        parts += ["--into", into]
    return shlex.join(parts)


def still_running(job_id: str, again: str) -> int:
    say(f"runthere: job {job_id} is still running. Check again with: {again}")
    return EXIT_STILL_RUNNING


def download(worker: Worker, job_id: str, paths: list[str], into: Path, exit_code: int) -> int:
    for path in paths:
        try:
            files = worker.pull(job_id, path, into)
            say(f"runthere: downloaded {path} ({len(files)} file(s))")
        except RunthereError as exc:
            say(f"runthere: could not download {path}: {exc}")
            exit_code = exit_code or EXIT_RUNTHERE_ERROR
    return exit_code


def size_text(count: int) -> str:
    return f"{count / (1 << 20):.1f} MB" if count >= 1 << 20 else f"{(count + 1023) >> 10} KB"


def parse_env(items: list[str]) -> dict:
    env = {}
    for item in items:
        key, separator, value = item.partition("=")
        if not separator:
            if key not in os.environ:
                raise RunthereError(f"--env {key}: that variable is not set here")
            value = os.environ[key]
        elif SECRET_NAME.search(key):
            warn_visible(f"If {key} is secret, set it in your shell and use `--env {key}`.")
        env[key] = value
    return env


def cmd_run(args) -> int:
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise RunthereError("nothing to run. Example: runthere run -- python train.py")
    directory = Path(args.dir).resolve()
    if not directory.is_dir():
        raise RunthereError(f"{directory} is not a directory")
    if directory in (Path.home().resolve(), Path(directory.anchor)):
        raise RunthereError("refusing to upload a whole home or root directory; cd into a project")
    outputs = [archive.safe_relative(path) for path in args.output]

    worker = connect(args)
    sent = worker.submit(directory, command, parse_env(args.env), args.timeout,
                         args.no_queue, args.new, args.max_wait)
    job = sent.job
    say(f"runthere: uploaded {directory.name}/: {sent.sent_files} of {sent.files} files "
        f"({size_text(sent.sent_bytes)} sent)")
    if sent.skipped:
        say(f"runthere: not uploaded (links or special files): {', '.join(sent.skipped[:5])}")
    if sent.existing:
        say(f"runthere: job {job['id']} already has this command and these files "
            f"({job['state']}); attaching to it. Use --new to run another.")
    say(f"runthere: job {job['id']} on {worker.host}: {shlex.join(command)}")
    into = None if directory == Path.cwd().resolve() else str(directory)
    again = wait_command(job["id"], args.host, outputs, into)
    if args.detach:
        print(job["id"])
        say(f"runthere: detached. Follow it with: {again}")
        return 0

    try:
        exit_code = follow(worker, job["id"], args.max_wait)
    except KeyboardInterrupt:
        if sent.existing:  # another run started it and may still be waiting for it
            say(f"\nrunthere: stopped watching. To stop the job: runthere cancel {job['id']}")
        else:
            worker.cancel(job["id"])
            say(f"\nrunthere: cancelled job {job['id']}")
        return EXIT_INTERRUPTED

    if exit_code is None:
        return still_running(job["id"], again)
    return download(worker, job["id"], outputs, directory, exit_code)


def cmd_wait(args) -> int:
    """Block until a job ends, then show the end of its output and fetch results."""
    outputs = [archive.safe_relative(path) for path in args.output]
    worker = connect(args)
    deadline = None if args.max_wait is None else time.monotonic() + args.max_wait
    failures = 0
    while True:
        try:
            job = worker.job(args.job_id)
        except Unreachable:
            failures += 1
            if failures > 10:
                raise
            time.sleep(3)
            continue
        failures = 0
        if job["state"] in FINISHED or (deadline is not None and time.monotonic() >= deadline):
            break
        time.sleep(1)
    print_tail(worker, args.job_id, args.tail)
    if job["state"] not in FINISHED:
        into = None if args.into == "." else args.into
        return still_running(args.job_id, wait_command(args.job_id, args.host, outputs, into))
    say(f"runthere: job {args.job_id} {job['state']}")
    code = exit_status(job["state"], job["exit_code"])
    return download(worker, args.job_id, outputs, Path(args.into), code)


def print_tail(worker: Worker, job_id: str, lines: int) -> None:
    if lines <= 0:
        return
    data = worker.read_log(job_id, -LOG_CHUNK, wait=0)[0]
    sys.stdout.buffer.write(b"".join(data.splitlines(keepends=True)[-lines:]))
    sys.stdout.buffer.flush()


def cmd_jobs(args) -> int:
    jobs = connect(args).jobs()
    if args.json:
        print(json.dumps(jobs))
        return 0
    if not jobs:
        say("No jobs.")
        return 0
    print(f"{'ID':<14}{'STATE':<11}{'CREATED':<18}COMMAND")
    for job in jobs:
        print(f"{job['id']:<14}{job['state']:<11}{when(job['created']):<18}{shlex.join(job['command'])[:60]}")
    return 0


def cmd_logs(args) -> int:
    worker = connect(args)
    if args.follow:
        try:
            return follow(worker, args.job_id)
        except KeyboardInterrupt:
            return EXIT_INTERRUPTED
    if args.tail is not None:
        print_tail(worker, args.job_id, args.tail)
        return 0
    offset = 0
    while True:
        data, offset, state, _ = worker.read_log(args.job_id, offset, wait=0)
        sys.stdout.buffer.write(data)
        # A short read means we have caught up with a job that is still writing.
        if len(data) < LOG_CHUNK:
            return 0


def cmd_pull(args) -> int:
    worker = connect(args)
    for path in args.paths:
        files = worker.pull(args.job_id, path, Path(args.into))
        say(f"Downloaded {path} ({len(files)} file(s)) into {args.into}")
    return 0


def cmd_cancel(args) -> int:
    connect(args).cancel(args.job_id)
    say(f"Cancel requested for {args.job_id}.")
    return 0


def cmd_rm(args) -> int:
    connect(args).remove(args.job_id)
    say(f"Removed {args.job_id} from the worker.")
    return 0


# --- parser -----------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="runthere",
        description="Run heavy commands on another machine you own.",
    )
    parser.add_argument("--version", action="version", version=f"runthere {__version__}")
    commands = parser.add_subparsers(dest="action", required=True, metavar="command")

    def command(name: str, handler, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text, description=help_text)
        sub.set_defaults(handler=handler)
        return sub

    def code_options(sub) -> None:
        sub.add_argument("--code-ttl", type=int, default=600, help="seconds the code stays valid (default 600)")
        sub.add_argument("--token-days", type=float, default=30, help="token lifetime; 0 means no expiry (default 30)")

    def remote(name: str, handler, help_text: str) -> argparse.ArgumentParser:
        sub = command(name, handler, help_text)
        sub.add_argument("--host", help="saved worker to use instead of the default")
        return sub

    sub = command("serve", cmd_serve, "[worker] share this machine's compute")
    sub.add_argument("--bind", default="0.0.0.0", help="address to listen on (127.0.0.1 for tunnel only)")
    sub.add_argument("--port", type=int, default=DEFAULT_PORT)
    sub.add_argument("--slots", type=int, default=1, help="jobs to run at once (default 1)")
    sub.add_argument("--docker", metavar="IMAGE", help="run every job inside this container image")
    sub.add_argument("--docker-gpus", action="store_true", help="give containers the GPUs")
    sub.add_argument("--max-upload-mb", type=int, default=4096,
                     help="largest project accepted (default 4096)")
    sub.add_argument("--keep-days", type=float, default=7, help="delete finished jobs after this long (default 7)")
    sub.add_argument("--no-code", action="store_true", help="do not open pairing on start")
    code_options(sub)

    code_options(command("code", cmd_code, "[worker] show a new pairing code"))
    sub = command("new-token", cmd_new_token, "[worker] create a token to paste on another machine")
    sub.add_argument("--name", help="what the token is for, shown by `runthere tokens`")
    sub.add_argument("--ip", help="address the other machine will use (default: detected)")
    sub.add_argument("--port", type=int, help="default: the port `runthere serve` uses")
    sub.add_argument("--token-days", type=float, default=30, help="token lifetime; 0 means no expiry (default 30)")
    command("tokens", cmd_tokens, "[worker] list issued tokens")
    sub = command("revoke", cmd_revoke, "[worker] revoke a token")
    sub.add_argument("token_id", nargs="?")
    sub.add_argument("--all", action="store_true")
    sub = command("tunnel", cmd_tunnel, "[worker] let an SSH server reach this machine")
    sub.add_argument("target", help="user@server, as you would give it to ssh")
    sub.add_argument("--port", type=int, default=DEFAULT_PORT)

    sub = command("pair", cmd_pair, "connect to a worker with its IP and pairing code")
    sub.add_argument("--ip")
    sub.add_argument("--port", type=int, default=DEFAULT_PORT)
    sub.add_argument("--code", help="pairing code; visible to other users of this machine, "
                                    "so leave it out to be asked")
    sub.add_argument("--name", help="what to call this worker (default: its hostname)")
    sub = command("login", cmd_login, "save a token obtained elsewhere")
    sub.add_argument("token", nargs="?", help="visible to other users of this machine as an "
                                             "argument, so leave it out to be asked")
    sub.add_argument("--name")
    remote("token", cmd_token, "print a saved token")
    command("hosts", cmd_hosts, "list saved workers")
    command("use", cmd_use, "choose the default worker").add_argument("name")
    command("forget", cmd_forget, "delete a saved worker").add_argument("name")

    sub = command("skill", cmd_skill, "print or install instructions for AI coding agents")
    sub.add_argument("--install", action="store_true", help="install as a Claude Code skill")
    sub.add_argument("--dir", default="~/.claude/skills", help="skills folder (default: ~/.claude/skills)")

    sub = remote("status", cmd_status, "show what the worker has and whether it is free")
    sub.add_argument("--json", action="store_true", help="machine-readable output")
    sub = remote("run", cmd_run, "run a command on the worker")
    sub.add_argument("--dir", default=".", help="project to upload (default: current directory)")
    sub.add_argument("-o", "--output", action="append", default=[], metavar="PATH",
                     help="file or folder to download afterwards; repeatable")
    sub.add_argument("--env", action="append", default=[], metavar="KEY[=VALUE]",
                     help="set a variable for the job; repeatable. KEY=VALUE is visible to "
                          "other users of this machine, so use KEY alone for secrets")
    sub.add_argument("--timeout", type=int, help="stop the job after this many seconds")
    sub.add_argument("-d", "--detach", action="store_true", help="submit, print the job ID and return")
    sub.add_argument("--no-queue", action="store_true", help="fail instead of queueing if busy")
    sub.add_argument("--new", action="store_true",
                     help="start another job even if the same one is unfinished")
    sub.add_argument("--max-wait", type=float, metavar="SECONDS",
                     help="stop watching after this long and exit 75; the job keeps running")
    sub.add_argument("command", nargs=argparse.REMAINDER, help="-- command and arguments")

    sub = remote("jobs", cmd_jobs, "list your jobs")
    sub.add_argument("--json", action="store_true", help="machine-readable output")
    sub = remote("wait", cmd_wait, "wait for a detached job and fetch its results")
    sub.add_argument("job_id")
    sub.add_argument("--max-wait", type=float, metavar="SECONDS", help="give up after this long and exit 75")
    sub.add_argument("--tail", type=int, default=40, help="lines of output to show (default 40)")
    sub.add_argument("-o", "--output", action="append", default=[], metavar="PATH",
                     help="file or folder to download; repeatable")
    sub.add_argument("--into", default=".")
    sub = remote("logs", cmd_logs, "print a job's output")
    sub.add_argument("job_id")
    sub.add_argument("-f", "--follow", action="store_true")
    sub.add_argument("--tail", type=int, metavar="N", help="only the last N lines")
    sub = remote("pull", cmd_pull, "download results from a finished job")
    sub.add_argument("job_id")
    sub.add_argument("paths", nargs="+")
    sub.add_argument("--into", default=".")
    remote("cancel", cmd_cancel, "stop a job").add_argument("job_id")
    remote("rm", cmd_rm, "delete a finished job from the worker").add_argument("job_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        code = args.handler(args)
        sys.stdout.flush()  # surface a closed pipe here, not during interpreter exit
        return code
    except RunthereError as exc:
        say(f"runthere: {exc}")
        return EXIT_RUNTHERE_ERROR
    except (KeyboardInterrupt, EOFError):
        say()
        return EXIT_INTERRUPTED
    except BrokenPipeError:  # for example `runthere logs ID | head`
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 128 + signal.SIGPIPE
    except (OSError, tarfile.TarError) as exc:
        # Never exit 1 here: that would look like the job itself failing.
        say(f"runthere: {exc}")
        return EXIT_RUNTHERE_ERROR
