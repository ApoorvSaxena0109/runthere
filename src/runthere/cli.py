"""The `runthere` command."""

from __future__ import annotations

import argparse
import codecs
import contextlib
import copy
import datetime
import difflib
import errno
import getpass
import glob
import ipaddress
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import (DEFAULT_PORT, OutOfTime, RunthereError, __version__, access, agent, check,
               download, limits, manifest, owner, portable, reach, records, report, route, security,
               service, system, upload, wake)
from .auth import DamagedTokens, WorkerAuth
from .awake import Keeper
from .client import ADDRESS_REPLACED, Unreachable, Worker, pair, split_address
from .jobs import (DOCKER_NETWORKS, FINISHED, SECRET_NAME, check_docker_shm_size, docker_notes,
                   find_docker, job_environment)
from .hosts import (changing_hosts, client_secret, damaged_message, left_behind, load_hosts,
                    plain_name, put_first, saved_wake,
                    require_host, save_host, say_if_another_machine as say_if_another_machine)
from .store import read_json, server_dir, user_home, write_json

EXIT_USAGE = 2
EXIT_RUNTHERE_ERROR = 125
EXIT_TIMEOUT = 124
EXIT_INTERRUPTED = 130
EXIT_STILL_RUNNING = 75
EXIT_NO_ANSWER = 69  # `wake --wait`: the worker did not answer in time
LOG_CHUNK = 64 * 1024  # most the worker returns per log request
EXIT_PIPE_CLOSED = 141  # as a shell reports SIGPIPE
INTERRUPT_SECONDS = 2.0  # Windows: how long a long poll may hold Ctrl+C up
SHOWN = 20  # entries of a list of files
QUEUED_AFTER = 1.0  # seconds in the queue before that is mentioned
TAIL = 40  # lines of output `wait` shows
SEEN_BYTES = 64  # of followed output, compared after a lost connection
TAIL_REACH = 4 << 20  # the most output that --tail reads back to make up its lines
DOWNLOAD_SECONDS = 5  # the least time given to downloading, however late the job ended
LARGE_UPLOAD = 100 << 20  # bytes sent for which `run` says what was large
CANCEL_SECONDS = 10  # how long `cancel` waits to see the job stop
STATUS_SECONDS = 5  # the most spent asking why a job is queued
HELD_SECONDS = 30  # between asking again, while nothing holds it
# Added when the token in the environment is refused: pairing again would not replace it.
FROM_ENVIRONMENT = ("This token is from RUNTHERE_TOKEN: unset it to use a saved worker, "
                    "or set a new one.")
FIRST_JOB = "mkdir -p ~/runthere-test && cd ~/runthere-test && runthere run -- uname -n"
# One command to a line: Windows PowerShell has no && and no `mkdir -p`.
FIRST_JOB_WINDOWS = "mkdir runthere-test\n    cd runthere-test\n    runthere run -- uname -n"
START_HERE = """Start here:
  runthere serve                  on the machine that will do the work
  runthere pair --ip <address>    on the machine you work on, with what serve prints
  runthere run -- <command>       then, from a project folder
Without a pairing code: `runthere new-token` there, `runthere login` here.
With an SSH login to the worker: `runthere setup user@host` here (experimental).

Guide: https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md
Troubleshooting: https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/troubleshooting.md"""


def needs_host(name: str) -> bool:
    """Would a command for a newly saved worker need to name it explicitly?"""
    return bool(os.environ.get("RUNTHERE_HOST") or os.environ.get("RUNTHERE_TOKEN")
                or load_hosts()["default"] != name)


def first_job(name: str | None = None) -> str:
    """A job to try. `name`, a worker just saved, is named if a plain `run` would go elsewhere."""
    job = FIRST_JOB_WINDOWS if portable.WINDOWS else FIRST_JOB
    if name and needs_host(name):
        job = job.replace("runthere run",
                          portable.join_command(["runthere", "run", "--host", name]))
    return job


mid_line = False  # the last job output written did not end its line


meter_width = 0  # of the progress line now on the terminal
PLAIN_AFTER, PLAIN_EVERY = 10.0, 15.0  # seconds: a pipe hears of a long transfer, not a short one
plain_times: list = []  # when the transfer began, and when a line was last written to a pipe


def meter(verb: str, done: int | None = None, total: int | None = None) -> None:
    """One line on a terminal, rewritten as files move. A pipe or an agent gets a plain line
    only once a transfer has gone on for some seconds, and then every few seconds, so that a
    large upload is not mistaken for a hang."""
    global meter_width, mid_line
    text = f"runthere: {verb}"
    if done is not None:
        text += f" {report.size_text(done)}" + (f" of {report.size_text(total)}" if total else "")
    if not sys.stderr.isatty():
        now = time.monotonic()
        if not plain_times:
            plain_times[:] = [now, None]
        began, last = plain_times
        if now - began >= PLAIN_AFTER and (last is None or now - last >= PLAIN_EVERY):
            plain_times[1] = now
            if mid_line:
                print(file=sys.stderr)
                mid_line = False
            print(text + " ...", file=sys.stderr, flush=True)
        return
    if mid_line:
        print(file=sys.stderr)
        mid_line = False
    print("\r" + text.ljust(meter_width), end="", file=sys.stderr, flush=True)
    meter_width = len(text)


def clear_meter() -> None:
    global meter_width
    if meter_width:
        print("\r" + " " * meter_width + "\r", end="", file=sys.stderr, flush=True)
        meter_width = 0


@contextlib.contextmanager
def transferring(args, worker):
    """Show progress while the block moves files, unless the reply is to be read as JSON."""
    worker.progress = None if args.json else meter
    plain_times.clear()
    try:
        yield
    finally:
        clear_meter()


def say(message: str = "") -> None:
    """Messages from runthere go to stderr, so stdout carries only job output."""
    global mid_line
    clear_meter()
    if mid_line:  # in a terminal or a combined log, do not continue the job's line
        print(file=sys.stderr)
        mid_line = False
    print(message, file=sys.stderr, flush=True)


def show(data: bytes) -> None:
    """Write a job's output to stdout, byte for byte."""
    global mid_line
    if data:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        mid_line = not data.endswith(b"\n")


def ask(prompt: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return input().strip()
    except (EOFError, RuntimeError):  # RuntimeError: stdin was closed
        say()
        raise RunthereError("no terminal input. Pairing is done by a person: run `runthere pair` "
                            "in your own terminal and type the code when asked", "usage") from None


def when(timestamp: float | None) -> str:
    if not timestamp:
        return "never"
    return datetime.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def announce(name: str) -> None:
    say(f"Saved worker '{name}'.")
    config = load_hosts()
    default = config["default"]
    if default != name:
        say(f"The default is still '{default}'. Switch with: "
            + portable.join_command(["runthere", "use", name]))
    old = left_behind(config, name)
    if old:  # never replaced unasked: it may as well be another machine
        steps = f"`{portable.join_command(['runthere', 'forget', old])}`"
        if old == default:
            steps = f"`{portable.join_command(['runthere', 'use', name])}`, then {steps}"
        say(f"runthere: '{old}' is saved at this address with another certificate, and was left "
            "as it is. If this is that machine after `runthere worker reset`, replace the old "
            f"entry with this one: {steps}.")
    warn_worker_override()


def warn_worker_override() -> None:
    if os.environ.get("RUNTHERE_HOST"):
        say("runthere: note: RUNTHERE_HOST is set, so commands without --host still use "
            "the worker it names. Unset it to use the saved default.")
    elif os.environ.get("RUNTHERE_TOKEN"):
        say("runthere: note: RUNTHERE_TOKEN is set, so commands without --host still use it, "
            "not a saved worker. Unset it to use the saved ones.")


def resolve_token(name: str | None) -> str:
    if not name and os.environ.get("RUNTHERE_TOKEN"):
        return os.environ["RUNTHERE_TOKEN"]
    config = load_hosts()
    return config["hosts"][require_host(config, name)]["token"]


def saved_worker(config: dict, name: str, override: bool | None = None) -> Worker:
    """The saved worker `name`, found at whichever of its addresses answers."""
    entry = config["hosts"][name]
    if override is None:  # the address override is for the default worker
        override = name == config["default"]
    address = os.environ.get("RUNTHERE_ADDRESS") if override else None

    def moved(host: str, port: int) -> None:
        say(f"runthere: {name} answers at {host}:{port} now; trying that first from here on")
        with contextlib.suppress(OSError):  # only a convenience
            put_first(name, (host, port))

    find = portable.join_command(["runthere", "find", name])
    change = portable.join_command(["runthere", "address", name])
    worker = Worker(entry["token"], address, addresses=reach.saved(entry), on_move=moved,
                    hint=f"If its address changed: `{find}` (searches "
                         "the local network, so an agent asks its user first), or "
                         f"`{change} <address>`.")
    if address:  # finding or setting the saved address would change nothing now
        worker.hint = ADDRESS_REPLACED
    elif saved_wake(entry):
        worker.hint += "\nIt may be asleep: " + portable.join_command(
            ["runthere", "wake", name, "--wait", "60"])
    again = portable.join_command(["runthere", "pair", "--name", name])
    worker.certificate_hint = f"To pair the saved worker '{name}' again after that: `{again}`."
    worker.notice = lambda text: say(f"runthere: {text}")
    return worker


def connect(args) -> Worker:
    # The address override is for the default worker or the token in the environment:
    # applied to a worker named with --host, it would reach the wrong certificate.
    if not args.host and os.environ.get("RUNTHERE_TOKEN"):
        try:
            worker = Worker(os.environ["RUNTHERE_TOKEN"], os.environ.get("RUNTHERE_ADDRESS"))
        except RunthereError as exc:
            if exc.kind != "auth":  # it is the address that is wrong
                raise
            raise RunthereError(f"{exc}. {FROM_ENVIRONMENT}", "auth") from exc
        worker.auth_hint = FROM_ENVIRONMENT
        worker.notice = lambda text: say(f"runthere: {text}")
        return worker
    config = load_hosts()
    return saved_worker(config, require_host(config, args.host), override=not args.host)


def several_workers(args, config: dict) -> bool:
    """Whether a command given no --host should ask every saved worker."""
    return (not args.host and len(config["hosts"]) > 1
            and not os.environ.get("RUNTHERE_TOKEN"))


def worker_name(host: str | None, token: str) -> str:
    """What job records call the worker a command talks to."""
    config = load_hosts()
    if host:
        return host
    if not os.environ.get("RUNTHERE_TOKEN"):
        return config["default"]
    return next((name for name, entry in config["hosts"].items() if entry["token"] == token),
                "@" + security.decode_token(token)["fingerprint"][:12])


def saved_name(args, record: dict | None = None) -> str | None:
    """The saved name of the worker a command talks to, for `job.worker` in `--json`;
    None for a token from the environment that no saved worker has."""
    hosts = load_hosts()["hosts"]
    name = args.host or (record or {}).get("host")
    if name not in hosts:
        name = worker_name(args.host, resolve_token(args.host))
    return name if name in hosts else None


def connect_for(args, job_id: str) -> tuple[Worker, dict | None]:
    """The worker a job is on, as far as this machine knows, and the job's record."""
    record = records.find(download.check_job_id(job_id))
    config = load_hosts()
    if args.host or not record or record["host"] not in config["hosts"]:
        return connect(args), record
    return saved_worker(config, record["host"]), record


def hint_host(args, record: dict | None = None) -> str | None:
    """The --host to put into a suggested command: needed once there are several."""
    if args.host:
        return args.host
    config = load_hosts()
    if len(config["hosts"]) < 2:
        return None
    if record and record["host"] in config["hosts"]:
        name = record["host"]
    elif os.environ.get("RUNTHERE_TOKEN"):
        return None
    else:
        name = config["default"]
    # --host would turn RUNTHERE_ADDRESS off; without it the default is found all the same.
    if name == config["default"] and os.environ.get("RUNTHERE_ADDRESS"):
        return None
    return name


@contextlib.contextmanager
def known_job(args, job_id: str):
    """When a job is not found, say what is known of where it is and name the other machines."""
    try:
        yield
    except RunthereError as exc:
        if getattr(exc, "status", None) != 404 or args.host:
            raise
        config = load_hosts()
        asked = None if os.environ.get("RUNTHERE_TOKEN") else config["default"]
        others = [name for name in config["hosts"] if name != asked]
        choices = f"add --host NAME ({', '.join(others)})"
        record = records.find(job_id)
        if not record and others:
            raise RunthereError(
                f"{exc}. This machine has no record of the job; if it is on another worker, "
                f"{choices}", "not_found"
            ) from None
        # "@..." stands for a token from the environment, which was never saved.
        if record and record["host"] not in config["hosts"] and not record["host"].startswith("@"):
            advice = (f"If you saved that worker under another name, {choices}; otherwise pair "
                      "with it again" if others else "Pair with that worker again to reach it")
            raise RunthereError(
                f"{exc}. The job was sent to '{record['host']}', which is no longer saved here. "
                f"{advice}", "not_found"
            ) from None
        raise


# --- commands on the worker ------------------------------------------------

def print_code(code: str, ttl: int, terms: str) -> None:
    say(f"\n    Pairing code:  {code}\n")
    minutes, seconds = divmod(ttl, 60)
    lasts = []
    if minutes:
        lasts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    if seconds or not lasts:
        lasts.append(f"{seconds} second{'s' if seconds != 1 else ''}")
    duration = " ".join(lasts)
    say(f"    Works once, for {duration}. Get another with `runthere code`.")
    say(f"    Whoever pairs with it gets access that {terms}.")


def open_pairing(auth: WorkerAuth, args) -> None:
    """A new code, shown with what it grants before anybody uses it."""
    renew = not args.no_renew
    code = auth.create_code(args.code_ttl, args.token_days, args.max_days, renew)
    made = access.new_fields("pair", args.token_days, args.max_days, renew, now=time.time())
    print_code(code, args.code_ttl,
               access.terms(made["expires"], made["hard_expires"], made["window"]))


def serve_hints(bind: str, addresses: list, port: int, wsl: bool = False) -> list:
    """What `serve` and `code` say to do next, under the pairing code."""
    option = "" if port == DEFAULT_PORT else f" --port {port}"
    if bind == "localhost" or bind.startswith("127."):
        return ["\n  Only this machine can connect. To let an SSH server in, run here, "
                "in another terminal:",
                f"      runthere tunnel user@that-machine{option}",
                f"  then, on that machine:  runthere pair --ip 127.0.0.1{option}"]
    if addresses[0].startswith("127."):
        return ["\n  No network address was found. Connect to a network and start "
                "`runthere serve` again."]
    tailscale = [a for a in addresses if route.is_tailscale(a)]
    plain = [a for a in addresses if not route.is_tailscale(a)]
    if tailscale and plain:  # one command that works from this network and from any other
        both = ",".join([plain[0], tailscale[0]])
        lines = ["\n  On the other machine (install runthere there first):  "
                 f"runthere pair --ip {both}{option}",
                 f"  {plain[0]} works on this network; {tailscale[0]} is Tailscale, and works "
                 "from any network where Tailscale is signed in to the same account. `pair` uses "
                 "the first that answers."]
    else:
        lines = ["\n  On the other machine (install runthere there first):  "
                 f"runthere pair --ip {addresses[0]}{option}"]
        if len(addresses) > 1:
            lines.append("  If that address does not connect, use another one listed above.")
    lines.append(f"  If it cannot connect at all, allow TCP port {port} through this machine's "
                 "firewall.")
    if wsl:
        lines.append(f"  This is WSL: from Windows on this PC use --ip 127.0.0.1{option}. Another "
                     "computer may not reach the address above; see Windows in the guide.")
    return lines


def on_wsl() -> bool:
    return "microsoft" in os.uname().release.lower()


def service_command(args) -> str:
    """The `service install` that shares this machine the way `serve` was asked to."""
    parts = ["runthere", "service", "install"]
    if args.docker:
        parts += ["--docker", args.docker]
    if args.docker_gpus:
        parts.append("--docker-gpus")
    if args.docker_network:
        parts += ["--docker-network", args.docker_network]
    if args.docker_shm_size is not None:
        parts += ["--docker-shm-size", args.docker_shm_size]
    if args.slots != 1:
        parts += ["--slots", str(args.slots)]
    if args.stay_awake:
        parts.append("--stay-awake")
    return shlex.join(parts + limits.flags(limits.from_args(args)))


def cmd_serve(args) -> int:
    from .server import WorkerServer

    check_docker_shm_size(args.docker_shm_size, args.docker)
    directory = server_dir()
    instance = open(directory / "serve.lock", "a")
    if not owner.acquire_serve_lock(instance):  # retried: `worker status` probes it
        raise RunthereError("`runthere serve` is already running on this machine (the "
                            "background service, if `runthere service status` says so). For a "
                            "new pairing code:  runthere code")
    control = owner.Control(directory)
    control.clear_stop()  # a request meant for an earlier server
    control.clear_running()

    if args.docker and not find_docker():
        raise RunthereError("--docker was given but the docker command is not installed; "
                            "install Docker or leave --docker out")
    if args.docker_gpus and not args.docker:
        raise RunthereError("--docker-gpus only makes sense together with --docker")
    if args.docker_network and not args.docker:
        raise RunthereError("--docker-network only makes sense together with --docker")

    bounded = limits.from_args(args)
    problem = limits.cannot_enforce(bounded, args.docker, job_environment())
    if problem:  # never run jobs as if a limit held when it does not
        raise RunthereError(problem)
    if args.docker:
        bounded = limits.for_docker(bounded, find_docker())

    keeper = None if args.no_keep_awake else Keeper(args.stay_awake)
    try:
        server = WorkerServer(
            (args.bind, args.port), directory, slots=args.slots, docker_image=args.docker,
            docker_gpus=args.docker_gpus, max_upload_mb=args.max_upload_mb,
            keep_days=args.keep_days, keeper=keeper, limits=bounded,
            docker_network=args.docker_network, docker_shm_size=args.docker_shm_size,
        )
    except OSError as exc:
        other = (f". Try another port:  runthere serve --port {args.port + 1}"
                 if exc.errno == errno.EADDRINUSE else "")
        raise RunthereError(f"cannot listen on {args.bind}:{args.port}: {exc.strerror}{other}") \
            from exc
    write_json(directory / "listen.json", {"bind": args.bind, "port": args.port})

    addresses = [args.bind] if args.bind != "0.0.0.0" else system.local_addresses()
    say(f"runthere {__version__} is sharing this machine ({socket.gethostname()})")
    say(f"  address      {', '.join(addresses)}   port {args.port}")
    offline = ", no network" if args.docker_network == "none" else ""
    say(f"  isolation    {'Docker image ' + args.docker + offline if args.docker else 'none: jobs run as ' + portable.user_name()}")
    say(f"  fingerprint  {server.fingerprint[:16]}...")
    say(f"  sleep        {keeper.startup_line() if keeper else 'not managed (--no-keep-awake)'}")
    say(f"  limits       {bounded.summary()}")
    if args.docker:
        for note_ in docker_notes(find_docker(), args.docker, args.docker_gpus):
            say(f"  warning      {note_}")
    if server.jobs.holding_for_power():
        say("  power        on battery: no new jobs until it is plugged in (--allow-battery)")
    paused = control.paused()
    if paused is not None:  # the pause outlasts `serve`, and may be forgotten
        ends = (f"{when(paused['until'])}, or until" if "until" in paused else "")
        say(f"  paused       no new jobs until {ends + ' ' if ends else ''}you run "
            "`runthere worker resume`")
    if not args.no_code:
        open_pairing(server.auth, args)
        for line in serve_hints(args.bind, addresses, args.port, on_wsl()):
            say(line)
    say("\n  Or create a token here and paste it there:  runthere new-token")
    if sys.stderr.isatty():  # not when a service or a log file is reading
        say("  To keep it running after you close this window: Ctrl+C, then "
            + service_command(args))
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
    control.mark_running(args.bind, server.server_port, bounded.summary(),
                         {"code_ttl": args.code_ttl, "token_days": args.token_days,
                          "max_days": args.max_days, "renew": not args.no_renew})
    control.log("serve", bind=args.bind, port=server.server_port, pid=os.getpid())
    try:
        server.serve_forever()
        # Only the owner's `worker stop` ends the loop. A signal must not cut the clean-up short.
        for each in stops:
            signal.signal(each, lambda *_: None)
        with contextlib.suppress(OSError):
            say("\nStopped by `runthere worker stop`; running jobs are being cancelled.")
    except KeyboardInterrupt:
        with contextlib.suppress(OSError):  # the terminal may be gone
            say("\nStopping; running jobs are being cancelled.")
    finally:
        server.server_close()
        control.clear_running()
        control.log("stopped", pid=os.getpid())
    return 0


def inherited_code_options(args, running: dict | None) -> None:
    """Fill what `code` was not told from how `serve` was started, then from the usual values.
    An owner who started `serve --token-days 7` must not hand out 30 days an hour later.
    Only what is explicit on the command line can widen it."""
    kept = (running or {}).get("pairing") or {}
    for name, usual in (("code_ttl", 600), ("token_days", access.DEFAULT_TOKEN_DAYS),
                        ("max_days", access.DEFAULT_MAX_DAYS)):
        if getattr(args, name) is None:
            value = kept.get(name, usual)
            setattr(args, name, int(value) if name == "code_ttl" else value)
    if args.no_renew is None:
        args.no_renew = not kept.get("renew", True)


def cmd_code(args) -> int:
    directory = server_dir()
    control = owner.Control(directory)
    # Only a server that is running says how it was started: a crashed one leaves its file.
    inherited_code_options(args, control.running_info() if control.is_serving() else None)
    open_pairing(WorkerAuth(directory), args)
    control.log("code-open")
    if not control.is_serving():
        say("    Note: `runthere serve` is not running here; start it before pairing. Started by "
            "hand, it shows a new code, which replaces this one.")
        return 0
    running = control.running_info() or {}
    bind, port = running.get("bind"), running.get("port")
    if bind and port:  # not yet recorded for a moment while `serve` starts
        addresses = [bind] if bind != "0.0.0.0" else system.local_addresses()
        say(f"\n  address      {', '.join(addresses)}   port {port}")
        for line in serve_hints(bind, addresses, port, on_wsl()):
            say(line)
    return 0


def cmd_new_token(args) -> int:
    directory = server_dir()
    listen = {"bind": "0.0.0.0", "port": DEFAULT_PORT}
    try:  # a file cut short by a crash is not a reason to stop: use the usual values
        found = read_json(directory / "listen.json", listen)
        found["bind"], found["port"]
        listen = found
    except (ValueError, KeyError, TypeError):
        pass
    ip, others = args.ip, []
    port = args.port or listen["port"]
    if ip:
        ip, port = split_address(ip, port)  # --ip may carry the port, as in pair/address
    else:
        ip, *others = (system.local_addresses() if listen["bind"] == "0.0.0.0"
                       else [listen["bind"]])
    fingerprint = security.ensure_certificate(directory)[2]
    label = args.name or "created on this machine"
    token_id, secret, expires = WorkerAuth(directory).issue(label, args.token_days)
    owner.Control(directory).log("new-token", token=token_id, label=label)

    say(f"Token {token_id} for {ip}:{port}; it {access.terms(expires, None, None)}. "
        "It is shown only once.\n")
    print(security.encode_token(ip, port, fingerprint, secret), flush=True)
    if others:
        say(f"\nThis machine also has {', '.join(others)}. If the other machine cannot reach {ip}, "
            "make a token with --ip.")
    say("\nOn the machine that will use it:  runthere login    (then paste the token)")
    say("Keep `runthere serve` running here.")
    return 0


def cmd_tokens(args) -> int:
    tokens = WorkerAuth(server_dir()).list_tokens()
    if args.json:
        args.out.data = {"tokens": access.token_rows(tokens, time.time())}
        return 0
    if not tokens:
        say("No tokens have been issued.")
        return 0
    print(access.table(tokens, time.time()))
    return 0


def cmd_revoke(args) -> int:
    auth = WorkerAuth(server_dir())
    if bool(args.token_ids) + args.all + args.expired != 1:
        raise RunthereError("give token IDs, --expired or --all (`runthere tokens` lists them)")
    if args.same_client and not args.token_ids:
        raise RunthereError("--same-client goes with token IDs, not with --all or --expired", "usage")
    if args.all:
        auth.close_pairing()  # first, or a waiting code could issue a token just afterwards
        try:
            auth.list_tokens()
        except DamagedTokens:  # nothing in it can be read, and all of it is to go
            auth.forget_all()
            owner.Control(server_dir()).log("revoke", token="all", reason="damaged token list")
            say("Discarded the damaged token list. Every computer has to pair again: "
                "run `runthere code` here.")
            return 0
    tokens = auth.list_tokens()
    # Before anything is revoked: revoking forgets which computer an ended token was of.
    now, relatives = time.time(), access.same_client(tokens)
    if args.expired:  # an ended token never comes back, so none of these can be in use
        targets = [token_id for token_id, entry in tokens.items() if not access.is_live(entry, now)]
        if not targets:
            say("No expired tokens.")
    else:
        targets = list(tokens) if args.all else list(args.token_ids)
        if args.same_client:
            targets += [other for token_id in args.token_ids for other in relatives.get(token_id, [])]
    targets = list(dict.fromkeys(targets))  # each once
    unknown = []
    for token_id in targets:
        if not auth.revoke(token_id):
            unknown.append(token_id)
            continue
        owner.Control(server_dir()).log("revoke", token=token_id)
        say(f"Revoked {token_id}.")
    active = [other for other in tokens if other not in targets and access.is_live(tokens[other], now)
              and any(other in relatives.get(token_id, []) for token_id in args.token_ids)]
    if active:
        say(f"The same computer has other active tokens, not revoked: {', '.join(active)}. "
            f"To revoke them: runthere revoke {' '.join(active)} --same-client")
    if unknown:
        raise RunthereError(f"no token with ID {', '.join(unknown)} (see `runthere tokens`)")
    return 0


def served_port() -> int:
    """The port `serve` last listened on here, or the usual one."""
    try:
        port = read_json(server_dir() / "listen.json", {})["port"]
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_PORT
    return port if type(port) is int and 0 < port < 65536 else DEFAULT_PORT


def cmd_tunnel(args) -> int:
    if not shutil.which("ssh"):  # before any instructions that could not work
        raise RunthereError("`runthere tunnel` needs the ssh command, which is not installed")
    port = args.port or served_port()
    try:
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
    except OSError:
        say(f"runthere: warning: nothing answers on 127.0.0.1 port {port}, where the tunnel "
            "leads. Start `runthere serve` here on that port; the tunnel starts anyway.")
    forward = f"127.0.0.1:{port}:127.0.0.1:{port}"
    option = "" if port == DEFAULT_PORT else f" --port {port}"
    say(f"Forwarding port {port} on {args.target} back to this machine.")
    say(f"On {args.target}, run:  runthere pair --ip 127.0.0.1{option}")
    say("A second machine that tunnels into the same server needs a different port, given to "
        "both:\n  runthere serve --bind 127.0.0.1 --port 7723  and  "
        f"runthere tunnel {shlex.quote(args.target)} --port 7723")
    say("Keep this running; Ctrl+C closes it.")
    os.execvp("ssh", [
        "ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
        "-R", forward, "--", args.target,
    ])


# --- commands on the client ------------------------------------------------

def warn_visible(advice: str) -> None:
    say("runthere: note: command-line arguments are visible to other users of this machine. "
        + advice)


def pair_and_save(ip: str, port: int, code: str, label: str, secret: str,
                  wanted: str | None) -> tuple[str, str, dict]:
    """Trade a code for a token and save it: (saved name, token, the worker's answer)."""
    token, result = pair(ip, port, code, label, secret)
    try:
        hostname = Worker(token).status().get("hostname")
    except RunthereError:  # the code is used up: the token must not be lost
        hostname = None
    token_id = str(result.get("token_id"))  # suggested in a command later: hex digits only
    name = save_host(wanted or plain_name(hostname) or ip, token, replace=bool(wanted),
                     hostname=hostname,
                     token_id=token_id if re.fullmatch(r"[0-9a-f]{1,32}", token_id) else None,
                     wake_macs=result.get("wake"))
    return name, token, result


def check_host_name(name: str) -> None:
    """A name that cannot be used in a command is refused before the code is. Spaces and
    punctuation are allowed: the commands runthere suggests quote them."""
    if (not name.strip() or name.startswith("-") or len(name) > 100
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise RunthereError(f"{name!r} is not a usable name: it must not be empty, start with "
                            "a dash or hold control characters, such as `--name build-box`",
                            "usage")


def check_code_shape(code: str | None) -> None:
    """Said here, so that a slip of the hand does not use up one of the worker's tries."""
    if not code:
        raise RunthereError("the pairing code is needed; `runthere serve` or `runthere code` on "
                            "the other machine shows it", "usage")
    typed = security.normalize_code(code)
    if len(typed) != security.CODE_LENGTH or set(typed) - set(security.CODE_ALPHABET):
        raise RunthereError(f"that is not a pairing code: it has {security.CODE_LENGTH} letters "
                            "and digits, never I, O, 0 or 1. Check the other machine and try again",
                            "usage")


def cmd_pair(args) -> int:
    load_hosts()  # a damaged file must be reported before the code is used up
    secret = client_secret()
    if args.code:
        warn_visible("Leave out --code to be asked for it instead.")
    if args.name is not None:
        check_host_name(args.name)  # before the code is asked for or used
    if args.code:
        check_code_shape(args.code)
    ip = args.ip or ask("IP address of the machine to use: ")
    entries = [item.strip() for item in (ip or "").split(",") if item.strip()]
    if not entries:
        raise RunthereError("give the IP address of the worker; `runthere serve` on the other "
                            "machine shows it", "usage")
    candidates = [split_address(item, args.port) for item in entries]
    for host, _ in candidates:
        if route.invalid_address(host):
            raise RunthereError(f"{host!r} is not a valid IP address or name; `runthere serve` "
                                "on the other machine shows the right one", "usage")
    tailscale_here = route.have_tailscale(system.local_addresses())
    if len(candidates) > 1:
        ip, port = route.choose(candidates, tailscale_here, say=say)
    else:
        ip, port = candidates[0]
        # Before the code is asked for, so that a wrong address or port costs no typing.
        if route.stage(ip, port) != "ok":
            more = route.advice(ip, port, tailscale_here)
            raise Unreachable(f"cannot reach the worker at {ip} port {port}"
                              + (f"\n{more}" if more else ""))
    code = args.code or ask("Pairing code shown on that machine: ")
    check_code_shape(code)
    label = f"{portable.user_name()}@{socket.gethostname()}"
    say(f"runthere: connecting to {ip} port {port} ...")
    try:
        name, _, result = pair_and_save(ip, port, code, label, secret, args.name)
    except Unreachable as exc:
        more = route.advice(ip, port, tailscale_here)
        if more:
            raise Unreachable(f"{exc}\n{more}") from exc
        raise
    terms = access.terms(result.get("expires"), result.get("hard_expires"), result.get("window"))
    say(f"\nPaired. Token {result['token_id']}: access {terms}.")
    if result.get("resumed") is True:
        say("The worker knows this computer from before: its cache, uploaded files and jobs "
            "there carry over.")
    announce(name)
    # Not printed: a terminal log, a recording or an agent reading this would keep it.
    # Without --host, `token` prints the one in the environment if there is one.
    plain = not needs_host(name)
    command = portable.join_command(["runthere", "token"] + ([] if plain else ["--host", name]))
    say(f"Its token is saved on this computer. `{command}` prints it, should you need "
        "it elsewhere; keep it secret.")
    say(f"\nNext, try it from an empty folder:\n    {first_job(name)}")
    say("Compare the two machines:  runthere check")
    say("So that coding agents here know about it:  runthere agent install")
    return 0


def cmd_setup(args) -> int:
    from . import remote  # which imports this module

    return remote.setup(args)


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
    hostname = worker.status().get("hostname")
    name = save_host(args.name or plain_name(hostname) or worker.host, token,
                     replace=bool(args.name), hostname=hostname)
    announce(name)
    return 0


def cmd_agent_install(args) -> int:
    done = agent.install(Path.cwd() if args.project else None, args.dir)
    args.out.data["installed"] = done
    words = {"written": "written", "copy": "copied", "link": "linked",
             "shared": "the same folder"}
    for entry in done:
        say(f"runthere: agent skill {words[entry['how']]}: {entry['path']}")
    say("runthere: start a new agent session, then ask: "
        "\"Run this project's tests on another machine with runthere.\"")
    return 0


def cmd_agent_show(args) -> int:
    text = agent.SHORT if args.short else agent.SKILL.read_text(encoding="utf-8")
    args.out.data["skill"] = text
    if not args.json:
        print(text, end="")
    return 0


def cmd_mcp(args) -> int:
    from . import mcp  # only this command needs it
    if args.worker and args.worker.startswith("-"):
        raise RunthereError(f"--worker {args.worker!r}: a worker's name does not start with '-'; "
                            "see `runthere hosts`", "usage")
    return mcp.serve(mcp.Settings(read_only=args.read_only, worker=args.worker))


def cmd_token(args) -> int:
    print(resolve_token(args.host))
    return 0


def cmd_hosts(args) -> int:
    config = load_hosts()
    warn_worker_override()
    for name, entry in config["damaged"].items():
        say(f"runthere: {damaged_message(name, entry)}")
    found = []
    for name, entry in config["hosts"].items():
        addresses = reach.saved(entry)
        found.append({"name": name, "host": addresses[0][0], "port": addresses[0][1],
                      "addresses": [reach.text(address) for address in addresses],
                      "default": name == config["default"]})
    args.out.data["hosts"] = found
    if args.json:
        return 0
    if not found:
        say("No saved workers. Run `runthere pair`.")
    for host in found:
        marker = "*" if host["default"] else " "
        print(f"{marker} {host['name']:<23} {host['host']}:{host['port']}")
    return 0


def cmd_use(args) -> int:
    with changing_hosts() as config:
        if args.name not in config["hosts"]:
            raise RunthereError(f"no saved worker called {args.name!r} (see `runthere hosts`)", "usage")
        config["default"] = args.name
    say(f"Default worker is now '{args.name}'.")
    warn_worker_override()
    return 0


def cmd_rename(args) -> int:
    with changing_hosts() as config:
        require_host(config, args.old)
        check_host_name(args.new)
        if args.new in config["hosts"] or args.new in config["damaged"]:
            raise RunthereError(f"a worker called {args.new!r} is already saved "
                                "(see `runthere hosts`)", "usage")
        records.rename(args.old, args.new)  # first: after an error the command can be run again
        config["hosts"] = {args.new if name == args.old else name: entry
                           for name, entry in config["hosts"].items()}
        if config["default"] == args.old:
            config["default"] = args.new
    say(f"'{args.old}' is now called '{args.new}'.")
    warn_worker_override()
    return 0


def cmd_forget(args) -> int:
    with changing_hosts() as config:
        if (config["hosts"].pop(args.name, None) is None
                and config["damaged"].pop(args.name, None) is None):
            raise RunthereError(f"no saved worker called {args.name!r} (see `runthere hosts`)", "usage")
        changed = config["default"] == args.name
        if changed:
            config["default"] = next(iter(config["hosts"]), None)
    if changed:
        if config["default"] is None:
            say("No default worker remains.")
        else:
            say(f"Default worker is now '{config['default']}'.")
    label = f"{portable.user_name()}@{socket.gethostname()}"
    say(f"Forgot '{args.name}'. Its token stays valid until revoked. To end this machine's "
        "access too, run on that machine:\n"
        f"    runthere tokens         (if you paired by code, this one is {label})\n"
        "    runthere revoke <ID>")
    return 0


def cmd_address(args) -> int:
    """Show or set where a saved worker is."""
    config = load_hosts()
    name = require_host(config, args.name)
    entry = config["hosts"][name]
    details = security.decode_token(entry["token"])
    if args.reset and args.addresses:
        raise RunthereError("give addresses or --reset, not both", "usage")
    if not args.reset and not args.addresses:
        for address in reach.saved(entry):
            print(reach.text(address))
        return 0
    wanted = [split_address(given, details["port"]) for given in args.addresses]
    wanted = list(dict.fromkeys(wanted)) or reach.defaults(entry["token"], entry.get("hostname"))
    # Asked before anything is written; only the certificate is looked at.
    answers = [(address, reach.probe(address, details["fingerprint"], timeout=5))
               for address in wanted]
    for address, answer in answers:
        if answer == "other" and args.addresses:
            raise RunthereError(
                f"a different machine answers at {reach.text(address)} (its certificate is not "
                f"that of '{name}'). Nothing was saved.", "certificate")
    with changing_hosts() as config:
        if name in config["hosts"]:
            config["hosts"][name]["addresses"] = [list(address) for address in wanted]
    say(f"'{name}' is now looked for at, in this order:")
    words = {"yes": "the worker answers there",
             "no": "no answer now; saved all the same",
             "other": "a different machine answers there now"}
    for address, answer in answers:
        say(f"  {reach.text(address):<32}{words[answer]}")
    return 0


def cmd_find(args) -> int:
    """Look for a saved worker whose address changed, by its certificate."""
    config = load_hosts()
    name = require_host(config, args.name)
    entry = config["hosts"][name]
    fingerprint = security.decode_token(entry["token"])["fingerprint"]
    addresses = reach.saved(entry)
    given = [reach.network(text) for text in args.network]
    found = None
    other_certificate = None
    if not given:  # a network that was asked for is searched, whatever else answers
        for address in addresses:
            answer = reach.probe(address, fingerprint, timeout=5)
            if answer == "yes":
                found = address
                break
            if answer == "other" and other_certificate is None:
                other_certificate = address
    certificate_error = None
    if other_certificate:
        pair_command = portable.join_command(["runthere", "pair", "--name", name])
        certificate_error = (
            f"a different certificate answers at saved address "
            f"{reach.text(other_certificate)}. If '{name}' was reset, pair again with "
            f"`{pair_command}` to replace the saved entry. Find out why the certificate differs "
            "first: another machine may now have that address, or someone is intercepting the "
            "connection. If the worker only moved, set its new address with "
            f"`{portable.join_command(['runthere', 'address', name])} <address>`.")
    if not found:
        ports = [args.port] if args.port else list(dict.fromkeys(p for _, p in addresses))[:2]
        # Not every interface: nobody asked to have a VPN or a second network searched.
        networks = given or reach.nearby(system.local_addresses(every_interface=False)
                                         + [h for h, _ in addresses])
        if not networks:
            if certificate_error:
                raise RunthereError(certificate_error, "certificate")
            raise RunthereError("this computer has no private network address to search from; "
                                "connect to the network, or give --network", "unreachable")
        say(f"runthere: looking for '{name}' on {', '.join(map(str, networks))}, port "
            f"{', '.join(map(str, ports))}. Each address gets a TLS greeting and nothing else.")
        found = reach.search(fingerprint, ports, networks)
    if not found:
        if certificate_error:
            raise RunthereError(certificate_error, "certificate")
        change = portable.join_command(["runthere", "address", name])
        raise RunthereError(
            f"'{name}' was not found. Check that `runthere serve` is running there and listens "
            "on the network (not only 127.0.0.1), and that its firewall lets this computer in. "
            "On another network, give --network, or set the address: "
            f"{change} <address>", "unreachable")
    put_first(name, found)
    say(f"'{name}' is at {reach.text(found)}; saved.")
    return 0


# --- waking a sleeping worker ----------------------------------------------

WAKE_LIMITS = (
    "Wake-on-LAN works only if the packet is sent from the worker's own network (it does not "
    "cross Tailscale or the internet) and the worker is set to listen for it: usually wired "
    "Ethernet only, with \"Wake for network access\" on a Mac or Wake-on-LAN enabled in the "
    "BIOS or with ethtool on a PC; Wi-Fi is unreliable. A MacBook on battery may wake, but "
    "takes no jobs until it is plugged in.")
WAKE_HELP = "Steps for each system: docs/troubleshooting.md#the-worker-is-asleep"


def resolve_ipv4(host: str) -> str | None:
    """`host` as an IPv4 address, or None when it is not one and cannot be resolved."""
    try:
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        pass
    try:
        return socket.gethostbyname(host)
    except (OSError, UnicodeError):
        return None


def send_wake(name: str | None, addresses: list, macs: list, given: str | None = None) -> list:
    """Send a magic packet for each of `macs`, to the broadcast address `given` or those
    worked out from the worker's saved `addresses`. Says what was sent, and says plainly
    when the packet probably cannot arrive. Returns the broadcast addresses used."""
    hosts = [host for host, _ in addresses]
    resolved = [found for found in map(resolve_ipv4, hosts) if found]
    networks = system.local_networks()
    if given:
        broadcasts = [given]
    else:
        broadcasts = wake.broadcast_addresses(resolved, networks)
        place = wake.where(resolved, networks)
        if place == "away" or (place != "local" and any(route.is_tailscale(h) for h in hosts)):
            say(f"runthere: this computer is probably not on the network of '{name}' "
                f"({', '.join(hosts)}), and a wake packet reaches only computers on the same "
                "network: it does not cross Tailscale or the internet. It is sent anyway, but "
                "it will most likely not arrive. Run `runthere wake` from a computer on the "
                f"worker's network instead, with `--mac {macs[0]}` if it is not paired there.")
    destinations = wake.targets(broadcasts)
    sent, failed = 0, []
    for mac in macs:
        more, problems = wake.send(wake.magic_packet(mac), destinations)
        sent, failed = sent + more, failed + problems
    if not sent:
        raise RunthereError("could not send the wake packet: " + "; ".join(failed[:3])
                            + ". Is this computer connected to a network?", "unreachable")
    ports = ", ".join(str(port) for port in dict.fromkeys(port for _, port in destinations))
    say(f"runthere: sent a wake packet for {', '.join(macs)} to {', '.join(broadcasts)} "
        f"(UDP ports {ports})")
    return broadcasts


def wait_for_worker(name: str, addresses: list, seconds: float) -> tuple | None:
    """Wait for the worker to answer a TLS handshake; where, or None if it did not."""
    say(f"runthere: waiting up to {seconds:g} seconds for '{name}' to answer ...")
    found = wake.wait_until_answers(addresses, seconds, say=lambda text: say(f"runthere: {text}"))
    if found:
        say(f"runthere: '{name}' answers at {found[0]}:{found[1]}")
    return found


def no_answer_text(name: str, seconds: float) -> str:
    return (f"'{name}' did not answer within {seconds:g} seconds of the wake packet. It may not "
            "have received it, may not be set to wake, or may have woken without a running "
            f"`runthere serve`, or with another address (`runthere find {name}`). "
            f"{WAKE_LIMITS} {WAKE_HELP}")


def cmd_wake(args) -> int:
    """Send a Wake-on-LAN packet to a saved worker, and optionally wait for it."""
    config = load_hosts()
    name = entry = None
    if args.name or config["default"] or not args.mac:
        name = require_host(config, args.name or os.environ.get("RUNTHERE_HOST") or None)
        entry = config["hosts"][name]
    macs = list(dict.fromkeys(wake.parse_mac(given) for given in args.mac)) \
        or (saved_wake(entry) if entry else [])
    if not macs:
        raise RunthereError(
            f"no wake address is saved for '{name}': its worker did not tell one when it was "
            f"paired (an older runthere, or no network card found). Give it: runthere wake {name} "
            f"--mac {wake.EXAMPLE}. On the worker, `runthere worker status` shows the MAC "
            "addresses of its network cards; so do its network settings (macOS: System Settings, "
            "Network, the connection, Details, Hardware; Linux: `ip link`)", "usage")
    addresses = reach.saved(entry) if entry else []
    if args.broadcast is not None:
        try:
            ipaddress.IPv4Address(args.broadcast)
        except ValueError:
            raise RunthereError(f"--broadcast {args.broadcast!r} is not an IPv4 address, such as "
                                "192.168.1.255", "usage") from None
    if args.wait is not None and not addresses:
        raise RunthereError("--wait needs a saved worker to watch for. Name one (see `runthere "
                            "hosts`), or leave --wait out and check later", "usage")
    where = f"'{name}'" if name else "the computer with that MAC address"
    broadcasts = send_wake(name, addresses, macs, args.broadcast)
    args.out.host = name if len(config["hosts"]) > 1 else None
    args.out.data["wake"] = {"worker": name, "mac": macs, "broadcast": broadcasts,
                             "ports": list(dict.fromkeys(port for _, port in wake.targets(broadcasts))),
                             "answered": None}
    if args.wait is None:
        again = ["runthere", "check"] + (["--host", name] if len(config["hosts"]) > 1 else [])
        say(f"runthere cannot tell whether {where} woke. Give it up to a minute, then run "
            f"`{portable.join_command(again)}`, or run this again with --wait 60.")
        return 0
    found = wait_for_worker(name, addresses, args.wait)
    args.out.data["wake"]["answered"] = bool(found)
    if found:
        return 0
    message = no_answer_text(name, args.wait)
    say(f"runthere: {message}")
    args.out.fail("unreachable", message)
    return EXIT_NO_ANSWER


def wake_first(args, worker: Worker) -> None:
    """`--wake` of `run` and `check`: if the worker does not answer, wake it and wait."""
    if args.wake_wait is not None and not args.wake:
        raise RunthereError("--wake-wait needs --wake", "usage")
    if not args.wake or any(route.stage(host, port, 2.0) == "ok" for host, port in worker.addresses):
        return
    name = saved_name(args)
    entry = load_hosts()["hosts"].get(name) if name else None
    macs = saved_wake(entry) if entry else []
    if not macs:
        say("runthere: --wake: no wake address is saved for this worker, so it cannot be woken "
            "from here. See `runthere wake --help`.")
        return
    seconds = 60.0 if args.wake_wait is None else args.wake_wait
    say(f"runthere: '{name}' does not answer; sending a wake packet")
    send_wake(name, worker.addresses, macs)
    if not wait_for_worker(name, worker.addresses, seconds):
        raise Unreachable(no_answer_text(name, seconds))


def report_outdated_skills(data: dict) -> None:
    outdated = agent.outdated(Path.cwd())
    if outdated:
        data["outdated_skills"] = outdated
        for skill in outdated:
            say(f"runthere: installed skill at {skill['path']} is out of date; run {skill['command']}")


def cmd_check(args) -> int:
    config = load_hosts()
    if args.wake and several_workers(args, config):
        raise RunthereError("--wake wakes one worker: name it with --host", "usage")
    if several_workers(args, config):
        return check_all(args, config)
    worker = connect(args)
    wake_first(args, worker)
    name = worker_name(args.host, resolve_token(args.host))
    args.out.data = check.detail(worker, name, Path.cwd())
    report_outdated_skills(args.out.data)
    if not args.json:
        print("\n".join(check.render(args.out.data)))
    return 0


def check_all(args, config: dict) -> int:
    workers = [(name, name == config["default"], lambda name=name: saved_worker(config, name))
               for name in config["hosts"]]
    data = args.out.data = check.overview(workers, Path.cwd())
    report_outdated_skills(data)
    if not args.json:
        print("\n".join(check.render_overview(data)))
    if any(not worker["error"] for worker in data["workers"]):
        return 0
    kinds = {w["error_type"] for w in data["workers"]}
    kind = kinds.pop() if len(kinds) == 1 else "internal"
    args.out.fail(kind, "no saved worker could be asked")
    say("runthere: no saved worker could be asked")
    return EXIT_RUNTHERE_ERROR


def exit_status(state: str, code: int | None) -> int:
    """The exit code runthere itself returns for a finished job."""
    if state == "succeeded":
        return 0
    if state == "timeout":
        return EXIT_TIMEOUT
    if state == "cancelled":
        return EXIT_INTERRUPTED
    if code is None or (state == "failed" and code == 0):  # 0.1.1 workers can report that
        return EXIT_RUNTHERE_ERROR
    return code if code >= 0 else 128 - code


def set_budget(args, worker: Worker) -> None:
    """--max-wait is for the whole command, counted from its start."""
    if args.max_wait is not None:
        worker.deadline = args.began + args.max_wait


def approve_command(job_id: str) -> str:
    return f"its owner has to approve it: `runthere worker approve {job_id}` on that machine"


def why_held(worker: Worker, job_id: str) -> str | None:
    """Why the worker does not start this queued job, if it says. Never outlasts the deadline."""
    left = worker.remaining()
    quiet = copy.copy(worker)  # asking must change nothing about the wait
    quiet.notice = quiet.on_move = None
    answer: list = []

    def ask() -> None:
        with contextlib.suppress(Exception):  # only an explanation
            status = quiet.status()
            if status.get("paused") is True:
                answer.append("the worker's owner has paused it; "
                              "it starts after they resume the worker")
            elif status.get("refusing_on_battery") is True:
                answer.append("the worker is on battery power; "
                              "it starts when mains power is back")
            elif (isinstance(status.get("limits"), dict) and status["limits"].get("approve")
                  and quiet.job(job_id).get("waits_for") == "approval"):
                answer.append(approve_command(job_id))

    # In a thread: a socket's time limit is for each step, not for the whole request.
    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    asking.join(STATUS_SECONDS if left is None else min(STATUS_SECONDS, left))
    return answer[0] if answer else None


def say_queued(worker: Worker, job_id: str, asked: float) -> float:
    """Say that a job is queued, and why if the worker holds it. `asked` is what this
    returned last, 0 the first time; the result is when to ask again."""
    why = why_held(worker, job_id)
    if why or not asked:
        say(f"runthere: job {job_id} is queued; {why or 'waiting for the worker to start it'}")
    return float("inf") if why else time.monotonic() + HELD_SECONDS


def may_still_run(exc: Unreachable, again: str) -> Unreachable:
    """Losing the worker does not stop a job: say how to pick it up."""
    return Unreachable(f"{exc}\nThe job may still be running. Resume with: {again}")


def resume_command(args, job_id: str, host: str | None, outputs: list, into: str | None) -> str:
    """The `wait` to give in an error message; with --json, in the form an agent runs."""
    max_wait = report.MAX_WAIT if args.json and args.max_wait is None else args.max_wait
    return report.wait_command(job_id, host, outputs, into, args.changed, json=args.json,
                               max_wait=max_wait, tail=args.tail)


def say_not_answering(out, again: str) -> None:
    """The time ran out while the worker was not answering: what is reported about the
    job is old, and must not pass for news."""
    out.fail("unreachable", "the worker is not answering; `state` is the last it reported "
                            f"and the job may still be running. Resume with: {again}")


def follow(worker: Worker, job_id: str, again: str,
           start: int = 0, seen: bytes = b"") -> tuple[str | None, int | None]:
    """Stream a job's output. Returns its state and exit status; the status is None
    if the time ran out first. `again` is how to resume. `seen` is the end of the
    output that was read before `start`."""
    offset, failures, state, said = start, 0, None, 0.0
    cut = False  # it has been said that some of the output is gone
    while True:
        remaining = worker.remaining()
        pause = None if remaining is None else min(remaining, 20)
        if portable.WINDOWS:  # Ctrl+C is not seen until a blocked read returns
            pause = INTERRUPT_SECONDS if pause is None else min(pause, INTERRUPT_SECONDS)
        if not said and state in (None, "queued"):  # soon know whether it has to wait
            pause = QUEUED_AFTER if pause is None else min(pause, QUEUED_AFTER)
        # After a lost connection the worker may have restarted: read the end again, since
        # a power cut takes the last of the output with it.
        again_from = len(seen) if failures else 0
        try:
            data, end, state, code = worker.read_log(job_id, offset - again_from, pause)
            if data[:again_from] != seen[len(seen) - again_from:]:
                if not cut:
                    say("\nrunthere: the worker lost some of this job's output when it stopped; "
                        "what it has now ends:")
                    cut = True
                offset, seen = print_tail(worker, job_id, TAIL)
                failures, cut = 0, False
                continue
            failures = 0
        except OutOfTime:
            worker.dropped = True  # it did not answer in the time there was
            return state, None
        except Unreachable as exc:
            failures += 1
            if failures > 10:
                raise may_still_run(exc, again) from exc
            worker.retrying()
            time.sleep(3 if remaining is None else min(3, remaining))
            continue
        short = len(data) < LOG_CHUNK  # of the whole reply, with what was read again
        offset, data = end, data[again_from:]
        seen = (seen + data)[-SEEN_BYTES:]
        if state == "queued" and time.monotonic() >= said:
            said = say_queued(worker, job_id, said)
        show(data)
        if state in FINISHED:
            # The worker reads the state before the log, so a short chunk is the last one.
            if short:
                say(f"runthere: job {job_id} {outcome(state, code)}")
                return state, exit_status(state, code)
        if worker.out_of_time():
            return state, None


def await_job(worker: Worker, job_id: str, job: dict | None = None) -> dict:
    """The job once it has ended, or as it was when the time ran out; `worker.dropped`
    then says whether that is old news. `job` is what is known of it already, and an
    Unreachable raised here carries, as `job`, what was known last."""
    failures, pause, said = 0, 0.05, 0.0
    shown = time.monotonic() + QUEUED_AFTER
    while True:
        try:
            job = worker.job(job_id)
            failures = 0
        except OutOfTime:
            if job:
                worker.dropped = True  # it did not answer in the time there was
                return job
            raise
        except Unreachable as exc:
            failures += 1
            if worker.out_of_time() and worker.contacted and job:
                worker.dropped = True
                return job
            if failures > 10 or worker.out_of_time():
                exc.job = job
                raise
            worker.retrying()
            time.sleep(min(3, worker.patience(3, 0)))
            continue
        if job["state"] in FINISHED or worker.out_of_time():
            return job
        if job["state"] == "queued" and time.monotonic() >= max(shown, said):
            said = say_queued(worker, job_id, said)
        time.sleep(worker.patience(pause, 0))
        pause = min(1.0, pause * 2)


def add_tail(args, worker: Worker, job_id: str, state: str | None,
             lines: int | None = None) -> None:
    """The end of a job's output, for --json."""
    finished = state in FINISHED
    count = lines if lines is not None else (report.TAIL_LINES if finished
                                             else report.RUNNING_LINES)
    if not finished:
        count, limit = min(count, report.RUNNING_LINES), report.RUNNING_BYTES
    else:
        limit = LOG_CHUNK if count > report.TAIL_LINES else report.TAIL_BYTES
    data, end = worker.read_log(job_id, -LOG_CHUNK, wait=0)[:2]
    short = end > len(data)
    if short:  # the chunk most likely begins inside a line: leave that line out
        first = data.find(b"\n")
        # With a redraw in it, only what was drawn last is kept, and that is whole.
        if 0 <= first < len(data) - 1 and b"\r" not in data[:first].rstrip(b"\r"):
            data = data[first + 1:]
    args.out.output_tail, cut = report.tail_text(data, count, limit)
    args.out.truncated = cut or short


def set_job(args, job: dict, **more) -> None:
    args.out.job = report.job_facts({**job, **more})
    args.out.state = args.out.job["state"]


# The job ran on the worker, but `signal.Signals` knows only this computer's: Windows
# lacks SIGKILL, and macOS numbers some differently from Linux. These agree on both.
SIGNAL_NAMES = {1: "SIGHUP", 2: "SIGINT", 3: "SIGQUIT", 4: "SIGILL", 5: "SIGTRAP",
                6: "SIGABRT", 8: "SIGFPE", 9: "SIGKILL", 11: "SIGSEGV", 13: "SIGPIPE",
                14: "SIGALRM", 15: "SIGTERM"}


def outcome(state: str, code: int | None) -> str:
    """How a job ended, as a person reads it: a failure with its exit code."""
    if state == "lost":  # the one state whose name does not say what happened
        return ("lost (`serve` stopped or the worker restarted before it finished; run it again "
                "if that is safe)")
    if state == "failed" and type(code) is int and code < 0:
        name = SIGNAL_NAMES.get(-code, f"signal {-code}")
        return f"failed (killed by {name}, exit {exit_status(state, code)})"
    return f"{state} (exit {code})" if state == "failed" and type(code) is int else state


def still_running(out, job_id: str, state: str | None, again: str,
                  silent: bool = False) -> int:
    out.unfinished = True
    if state in FINISHED:
        say(f"runthere: job {job_id} {state}, but the time ran out before all of its output "
            f"was read. See it with: {again}")
    else:
        word = "queued" if state == "queued" else "running"
        now = f"was {word} when the worker last answered" if silent else f"is still {word}"
        say(f"runthere: job {job_id} {now}. Check again with: {again}")
    return EXIT_STILL_RUNNING


def say_list(heading: str, lines: list[str]) -> None:
    say(f"runthere: {heading}")
    for line in lines[:SHOWN]:
        say(f"  {download.printable(line)}")
    if len(lines) > SHOWN:
        say(f"  ... and {len(lines) - SHOWN} more")


def note(out: report.Outcome, found: download.Report | None) -> None:
    """Record what a download did, as far as it got."""
    if not found:
        return
    out.downloaded = sorted(found.written)
    out.conflicts = [{"path": path, "reason": why} for path, why in found.conflicts]
    out.skipped = [{"path": path, "reason": why}
                   for path, why in [*found.skipped, *found.refused]]
    out.unchanged = found.unchanged
    out.data["into"] = str(found.into)
    for key in ("replaced", "deleted", "recased", "listed", "unmatched", "unreadable", "links", "no_files"):
        if getattr(found, key):
            out.data[key] = getattr(found, key)


def note_problems(out: report.Outcome, found: download.Report, succeeded: bool) -> None:
    """Why a download is not complete, as the error of --json."""
    note(out, found)
    if found.conflicts:
        out.fail("conflict", f"{len(found.conflicts)} file(s) were not written; see conflicts[].reason")
    if found.refused:
        out.fail("conflict", f"{len(found.refused)} file(s) have names this computer cannot hold "
                             "and were not written")
    linked, missing = asked_links(found)
    if missing:
        why = "" if succeeded else " (the job did not succeed: its output says why)"
        out.fail("not_found", f"nothing in the job matches {', '.join(missing[:5])}{why}")
    if linked:
        out.fail("not_found", "not downloaded, being or lying behind links or special files: "
                              + ", ".join(linked[:5]))
    if found.unreadable:
        out.fail("not_found", "the worker cannot read (permissions): "
                              + ", ".join(found.unreadable[:5]))
    if found.too_large:
        out.fail("too_large", found.too_large)


def asked_links(found: download.Report) -> tuple[list, list]:
    """What was asked for and not found: the links among it, and the rest."""
    linked = [path for path in found.unmatched if path in found.links]
    return linked, [path for path in found.unmatched if path not in found.links]


def say_links(paths: list) -> None:
    if paths:
        say(f"runthere: not downloaded (links or special files): {left_out_text(paths)}")


def tell(report_: download.Report, job_id: str, host: str | None, outputs: list[str],
         changed: bool, job: dict) -> None:
    """What was downloaded, and what was not and why."""
    if report_.written:
        say(f"runthere: downloaded {len(report_.written)} file(s) into {report_.into}")
    if report_.replaced:
        say_list("replaced files that were here and not uploaded:", report_.replaced)
    if report_.no_files:
        say_list("no files to download in:", report_.no_files)
    if report_.unchanged:
        say(f"runthere: {report_.unchanged} file(s) left as they are: identical already, "
            "or not changed by the job")
    if report_.conflicts:
        say_list("NOT written:",
                 [f"{path}: {why}" for path, why in report_.conflicts])
        paths = [path for path, _ in report_.conflicts]
        if len(paths) > SHOWN or not all(path.isprintable() for path in paths):
            paths = outputs
        else:
            changed = False
        elsewhere = str(report_.into.parent / f"{report_.into.name}-{job_id}")
        say("  Fetch the job's versions somewhere else with: "
            + report.pull_command(job_id, host, paths, changed, elsewhere))
    if report_.skipped:
        say_list("not written:", [f"{path}: {why}" for path, why in report_.skipped])
        say(f"  To get a protected file, name it: {report.pull_command(job_id, host, [])} PATH")
    if report_.listed:
        say_list("the job did not succeed, so --changed wrote nothing. It changed:",
                 report_.listed)
        say(f"  Fetch what you want anyway with: {report.pull_command(job_id, host, [])} PATH")
    if report_.refused:
        say_list("not written, this computer cannot hold them:",
                 [f"{path}: {why}" for path, why in report_.refused])
    if report_.too_large:
        say(f"runthere: {report_.too_large}")
    if report_.deleted:
        say_list("deleted by the job and kept here:", report_.deleted)
    if report_.recased:
        say_list("renamed by the job in capitals only; the old name stays here:", report_.recased)
    if report_.unreadable:
        say_list("could not download, the worker cannot read these (permissions):",
                 report_.unreadable)
    linked, missing = asked_links(report_)
    say_links([path for path in report_.links if path not in linked])
    if linked:
        say_list("could not download, these are or lie behind links or special files:", linked)
    if missing:
        say_list("could not download, nothing in the job matches:", missing)
    if report_.unmatched and not report.nothing_to_list(job.get("state"), job, report_.links):
        jobs = ["runthere", "jobs", job_id, *(["--host", host] if host else [])]
        say(f"  See what the job changed: {portable.join_command(jobs)}")


def fetch_results(args, worker: Worker, job_id: str, into: Path, outputs: list[str],
                  exit_code: int, submitted: float | None, uploaded: dict | None,
                  lost: bool) -> int:
    out, late = args.out, False
    if worker.deadline is not None:
        now = time.monotonic()
        late = worker.deadline - now < args.max_wait / 2  # most of the time went on the job
        worker.deadline = max(worker.deadline, now + DOWNLOAD_SECONDS)
    try:
        with transferring(args, worker):
            found = download.download(worker, job_id, into, paths=outputs, changed=args.changed,
                                      succeeded=exit_code == 0, submitted=submitted,
                                      uploaded=uploaded, deadline=worker.deadline, lost=lost)
    except OutOfTime as exc:
        note(out, getattr(exc, "report", None))
        if exc.progress or late:  # waiting again will have more of its time for this
            say(f"runthere: --max-wait ran out while downloading; {len(out.downloaded)} file(s) "
                "written so far. Get the rest with: "
                + report.wait_command(job_id, out.host, outputs, out.into, args.changed,
                                      max_wait=args.max_wait, tail=args.tail))
            out.unfinished = True
            return EXIT_STILL_RUNNING
        message = "nothing could be downloaded within --max-wait; raise it"
        say(f"runthere: {message}")
        out.fail("transfer", message)
        return exit_code or EXIT_RUNTHERE_ERROR
    except (RunthereError, OSError) as exc:
        say(f"runthere: could not download the results: {exc}")
        note(out, getattr(exc, "report", None))
        out.progress = bool(out.downloaded)
        out.fail(getattr(exc, "kind", "transfer"), str(exc))
        return exit_code or EXIT_RUNTHERE_ERROR
    job = {}
    with contextlib.suppress(RunthereError):
        job = worker.job(job_id)  # `run` has only the job as it was submitted
    tell(found, job_id, out.host, outputs, args.changed, job)
    say_unlisted(job)
    note_problems(out, found, exit_code == 0)
    # A job that failed keeps its own exit code.
    return exit_code if found.complete else exit_code or EXIT_RUNTHERE_ERROR


def say_unlisted(job: dict) -> None:
    """What the worker could not list is in no list and in no download."""
    count = (job.get("changes") or {}).get("unlisted")
    if count:
        say(f"runthere: {count} item(s) could not be listed (permissions, or a name that cannot "
            "be sent) and were not downloaded")


def mention_changes(worker: Worker, job_id: str, host: str | None) -> None:
    """Results that nobody asked for must not pass unnoticed."""
    try:
        job = worker.job(job_id)
        say_unlisted(job)
        found = job.get("changes")
        added, modified, deleted = (int(found[key]) for key in ("added", "modified", "deleted"))
    except (RunthereError, TypeError, KeyError, ValueError):
        return
    if added or modified or deleted:
        fetch = report.pull_command(job_id, host, [], True)
        if job.get("state") != "succeeded":  # --changed writes nothing then
            fetch = f"{report.pull_command(job_id, host, [])} PATH"
        again = f" Download: {fetch}" if added or modified else ""
        if note := check.retention(job):
            say(f"runthere: {note}")
        say(f"runthere: on the worker the job added {added}, changed {modified} and deleted "
            f"{deleted} file(s). See them: runthere jobs {job_id}.{again}")


# A URL with a password in it, such as postgres://user:password@host/db.
# The scheme is not matched: searching for one first takes quadratic time in a long value.
URL_PASSWORD = re.compile(r"://[^/?#\s:@]*:[^/?#\s]+@")


def parse_env(items: list[str]) -> dict:
    env = {}
    for item in items:
        key, separator, value = item.partition("=")
        if not re.fullmatch(r"[A-Za-z_]\w*", key):  # the worker's rule
            raise RunthereError(f"--env {key!r}: that is not a variable name", "usage")
        if not separator:
            if key not in os.environ:
                raise RunthereError(f"--env {key}: that variable is not set here; set it in this "
                                     "shell first", "usage")
            value = os.environ[key]
        elif (SECRET_NAME.search(key) or "PAT" in key.upper().split("_")
              or URL_PASSWORD.search(value)):
            warn_visible(f"If {key} is secret, set it in your shell and use `--env {key}`.")
        env[key] = value
    return env


def parse_env_file(path: str) -> dict:
    """Read job variables from a local KEY=VALUE file without echoing its contents."""
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        why = "it is not UTF-8 text" if isinstance(exc, UnicodeError) else exc.strerror
        raise RunthereError(f"--env-file {path!r}: could not read the environment file: {why}",
                            "usage") from exc
    env = {}
    for number, line in enumerate(lines, 1):
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        key, separator, value = item.partition("=")
        if not re.fullmatch(r"[A-Za-z_]\w*", key):
            raise RunthereError(f"--env-file {path!r}: invalid variable name on line {number}",
                                "usage")
        if not separator:
            if key not in os.environ:
                raise RunthereError(f"--env-file {path!r}: line {number} names a variable "
                                    "that is not set in this shell", "usage")
            value = os.environ[key]
        env[key] = value
    return env


def run_environment(env_file: str | None, items: list[str]) -> dict:
    env = parse_env_file(env_file) if env_file else {}
    env.update(parse_env(items))
    return env


def note_windows_habits(directory: Path, command: list[str]) -> None:
    """Point out what will not work once a Windows project runs on Linux or macOS."""
    for word in command:
        try:
            local = directory / word
            if not local.is_file():
                continue
            with open(local, "rb") as handle:
                head = handle.read(4096)
        except (OSError, ValueError):
            continue
        if "\\" in word:
            say(f"runthere: note: the worker does not read \\ as a folder separator; "
                f"write {portable.typed_path(word)}")
        # PowerShell 5.1 can write UTF-16 or put a byte order mark before the shebang.
        # Decode only the preview. The worker receives the original file.
        encoding = None
        if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
        elif head.startswith(codecs.BOM_UTF8):
            encoding = "utf-8-sig"
        elif head.startswith(b"#\x00!\x00"):
            encoding = "utf-16-le"
        elif head.startswith(b"\x00#\x00!"):
            encoding = "utf-16-be"
        if encoding:
            head = head.decode(encoding, errors="replace").encode("utf-8")
        if not (word.lower().endswith(".sh") or head.startswith(b"#!")):
            continue
        if encoding:
            say(f"runthere: note: the worker may not read {word} as a script; "
                "save it as UTF-8 without a byte order mark")
        if b"\r\n" in head:
            say(f"runthere: note: {word} has Windows line endings, which shells on the worker "
                "read as part of each line; save it with LF line endings")


def left_out_text(paths: list, most: int = 20) -> str:
    """The ones nearest the top of the project first. A list that fits is never cut short:
    "and 1 more" would hide the very name a person looks for."""
    ordered = sorted(paths, key=lambda path: (path.rstrip("/").count("/"), path))
    shown = ", ".join(download.printable(path) for path in ordered[:most])
    return shown + (f", and {len(paths) - most} more (`runthere run --dry-run` lists them all)"
                    if len(paths) > most else "")


SECRET_WORDS = re.compile(r"secret|credential|passw(or)?d|(?<![a-z])tokens?(?![a-z])|api[-_.]?key|private[-_.]?key"
                          r"|\.env$",
                          re.IGNORECASE)


def secret_looking(paths) -> list:
    """Names that were sent although they look like secrets: the default rules keep out
    the usual key and environment files, not every name a person may give one."""
    found = [path for path in paths if SECRET_WORDS.search(path.rsplit("/", 1)[-1])]
    return sorted(found, key=lambda path: (path.count("/"), path))


def warn_of_secrets(project: upload.Project) -> None:
    found = secret_looking(project.files)
    if found:
        say(f"runthere: warning: the name looks like a secret: {left_out_text(found, 5)}. To keep "
            f"such a file off the worker, add its name to {manifest.IGNORE_FILE}.")


def cancel_interrupted(args, worker: Worker, job_id: str) -> None:
    """Ctrl+C in `run` cancels its job. When that cannot be done, say so."""
    out = args.out
    worker.deadline = None
    say(f"\nrunthere: cancelling job {job_id} (Ctrl+C again to give up)")
    try:
        job = worker.cancel(job_id)
    except (RunthereError, KeyboardInterrupt) as exc:
        host = ["--host", out.host] if out.host else []
        message = (f"job {job_id} was NOT cancelled and may still be running. When connected, "
                   "run: " + portable.join_command(["runthere", "cancel", job_id, *host]))
        if isinstance(exc, RunthereError):
            say(f"runthere: {exc}")
        say(f"runthere: {message}")
        out.fail(getattr(exc, "kind", None) or "unreachable", message)
    else:
        out.state = "cancelled"
        say(f"runthere: cancelled job {job_id}")
        if args.json:  # `job` must say what became of it, not how it was when sent
            worker.deadline = time.monotonic() + CANCEL_SECONDS
            with contextlib.suppress(RunthereError, KeyboardInterrupt):
                job = await_job(worker, job_id, job)
            set_job(args, job, worker=(out.job or {}).get("worker"))
            if job["state"] not in FINISHED:  # it is still stopping: the cancel was taken
                out.state = "cancelled"


def look_first(host: str | None) -> str:
    """What to do when a job may or may not have been created."""
    command = ["runthere", "jobs", *(["--host", host] if host else [])]
    return f"look with `{portable.join_command(command)}` before running it again"


def project_folder(args) -> Path:
    """The folder `run` sends, refusing what is not a project."""
    directory = Path(args.dir).resolve()
    if not directory.is_dir():
        raise RunthereError(f"{directory} is not a directory", "usage")
    user = user_home()  # None where it cannot be found: then only the root is refused
    if directory in ((user.resolve(),) if user else ()) or directory == Path(directory.anchor):
        raise RunthereError("refusing to upload a whole home or root directory; cd into a "
                            f"project, or try it:\n    {first_job()}", "usage")
    if held := manifest.home_held(directory):
        raise RunthereError(
            f"refusing to upload {directory}: your home directory is inside it. cd into a "
            "project; or, if this is the project, leave your home directory out with the "
            f"line /{glob.escape(held)}/ in {directory / manifest.IGNORE_FILE}", "usage")
    return directory


def preview_upload(args) -> int:
    """`run --dry-run`: what `run` would send. No worker is asked, so it needs no pairing."""
    out = args.out
    directory = project_folder(args)
    project = upload.Project(directory, notice=lambda text: say(f"runthere: {text}"))
    files = sorted(((entry[0], entry[1]) for entry in project.files.values()),
                   key=lambda file: (-file[1], file[0]))
    if args.json:
        out.data["project"] = report.upload_facts(str(directory), len(files), project.left_out,
                                                  project.skipped)
        out.data["files"] = [{"path": path, "bytes": size} for path, size in files]
        out.data["bytes"] = project.size()
        return 0
    for path, size in files:
        print(f"{report.size_text(size):>10}  {download.printable(path)}")
    print(f"{len(files)} file(s), {report.size_text(project.size())} in total, "
          f"from {download.printable(str(directory))}")
    for heading, names in (("ignore rules", project.left_out),
                           ("links or special files", project.skipped)):
        if names:
            print(f"\nnot uploaded ({heading}):")
            for name in sorted(names):
                print(f"  {download.printable(name)}")
    sys.stdout.flush()  # the list comes before the lines below in a combined log
    warn_of_secrets(project)
    say("runthere: dry run: nothing was sent and no job was made")
    return 0


def cmd_run(args) -> int:
    out = args.out
    out.state = "not_submitted"
    if args.dry_run:  # before anything that needs a worker
        return preview_upload(args)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not command[0]:
        raise RunthereError("nothing to run. Example: runthere run -- python3 train.py", "usage")
    resolve_token(args.host)  # not paired is the first thing to say, wherever this is run
    directory = project_folder(args)
    outputs = [download.requested(path) for path in args.output]
    for path in outputs:
        if download.is_version_control(path):
            raise RunthereError(f"-o {path}: results are never written into .git, .hg or .svn",
                                "usage")
    if portable.WINDOWS:
        note_windows_habits(directory, command)

    out.host = args.host
    env = run_environment(args.env_file, args.env)
    worker = connect(args)
    wake_first(args, worker)
    name = worker_name(args.host, resolve_token(args.host))
    known = saved_name(args)
    out.host = hint_host(args, {"host": name})
    set_budget(args, worker)
    started = time.time()
    try:
        with transferring(args, worker):
            if worker.progress:
                meter("reading the project")
            sent = worker.submit(directory, command, env, args.timeout, args.no_queue, args.new,
                                 args.workspace, warn_of_secrets)
    except (RunthereError, KeyboardInterrupt) as exc:
        if getattr(exc, "unanswered", False):
            out.state = None  # not "not_submitted": the job may exist
            out.unanswered = True
            may = f"the job may have been created; {look_first(out.host)}"
            if isinstance(exc, KeyboardInterrupt):
                say(f"\nrunthere: {may}")
                out.fail("transfer", may)
            elif not isinstance(exc, OutOfTime):  # `ran_out` has its own words for that
                exc.args = (f"{exc}\nNo answer came, so {may}.",)
        raise
    job = sent.job
    job_id = download.check_job_id(job["id"])
    try:
        # Which folder went, for a caller that reads only the reply: the wrong one is easy to miss.
        out.data["project"] = report.upload_facts(str(directory), sent.files, sent.left_out, sent.skipped)
        out.data["attached"] = sent.existing
        set_job(args, job, worker=known)
        out.into = str(directory)
        record = records.find(job_id)
        saved = True
        if not record:  # of a job that was there already, the time it was sent is unknown
            record = {"host": name, "root": str(directory),
                      "submitted": None if sent.existing else started}
            saved = records.save(name, job_id, directory, record["submitted"], sent.manifest)
        if sent.interrupted:
            raise KeyboardInterrupt
        say(f"runthere: uploaded {directory.name}/: {sent.sent_files} of {sent.files} files "
            f"({report.size_text(sent.sent_bytes)} sent)")
        if sent.skipped:
            say("runthere: not uploaded (links or special files): "
                f"{left_out_text(sent.skipped, 5)}")
        if sent.left_out:
            say(f"runthere: not uploaded (ignore rules): {left_out_text(sent.left_out)}")
        if sent.sent_bytes >= LARGE_UPLOAD:
            say(f"runthere: the largest in this project: {upload.sizes_text(sent.largest)}. Leave "
                f"out what the job does not need with a {manifest.IGNORE_FILE} file.")
        if args.workspace and not job.get("workspace"):
            say("runthere: this worker cannot keep a workspace; the job runs in a fresh folder")
        if sent.existing:
            say(f"runthere: job {job_id} already has this command and these files "
                f"({job['state']}); attaching to it. Use --new to run another.")
        several = len(load_hosts()["hosts"]) > 1
        where = f"{known} ({worker.host})" if known and several else worker.host
        say(f"runthere: job {job_id} on {where}: {shlex.join(command)}")
        # From the status that was asked for before the upload: no request of its own.
        token = access.token_report({"token": sent.token}, time.time())
        if token and token["warning"]:
            say(f"runthere: {token['warning']}")
            out.data["token"] = token
        # Left out only if `wait`, run here, would find this folder by itself.
        found = saved and record["root"] == str(directory)
        into = None if found and directory == Path.cwd().resolve() else str(directory)
        again = report.wait_command(job_id, out.host, outputs, into, args.changed,
                                    max_wait=args.max_wait, tail=args.tail)
        if args.detach:
            if not args.json:
                print(job_id)
            say(f"runthere: detached. Follow it with: {again}")
            return 0
        say("runthere: Ctrl+C cancels the job; if only the connection drops it keeps running; "
            f"pick the job up with: {again}")

        if args.json or args.tail is not None:  # nothing is streamed
            try:
                job = await_job(worker, job_id, job)
            except Unreachable as exc:
                set_job(args, getattr(exc, "job", None) or job, worker=known)
                raise may_still_run(
                    exc, resume_command(args, job_id, out.host, outputs, into)) from exc
            state = job["state"]
            exit_code = exit_status(state, job["exit_code"]) if state in FINISHED else None
            if exit_code is not None:
                say(f"runthere: job {job_id} {outcome(state, job['exit_code'])}")
        else:
            state, exit_code = follow(worker, job_id, again)
    except KeyboardInterrupt:
        if sent.existing:  # another run started it and may still be waiting for it
            say(f"\nrunthere: stopped watching. To stop the job: runthere cancel {job_id}")
        else:
            cancel_interrupted(args, worker, job_id)
        return EXIT_INTERRUPTED

    if args.json:
        set_job(args, job, worker=known)
        if exit_code is None and worker.dropped:
            say_not_answering(args.out, resume_command(args, job_id, out.host, outputs, into))
        with contextlib.suppress(RunthereError):  # the job's outcome matters more
            add_tail(args, worker, job_id, state, args.tail)
    elif args.tail is not None:
        with contextlib.suppress(RunthereError):
            print_tail(worker, job_id, args.tail)
    if exit_code is None:
        return still_running(out, job_id, state, again, worker.dropped)
    if outputs or args.changed:
        submitted = record["submitted"] if record["root"] == str(directory) else None
        return fetch_results(args, worker, job_id, directory, outputs, exit_code,
                             submitted, sent.manifest, state == "lost")
    mention_changes(worker, job_id, out.host)
    return exit_code


def destination(args, record: dict | None) -> Path:
    """Where `wait` and `pull` put files: --into, else the project the job came from."""
    if args.into:
        into = Path(args.into)
    elif record:
        into = Path(record["root"])
        if not into.is_dir():
            raise RunthereError(f"the project folder {into} is gone; give --into DIR", "usage")
    elif args.changed:
        raise RunthereError("this machine has no record of the job's project, so --changed "
                            "needs --into DIR", "usage")
    else:
        into = Path(".")
    if args.changed:
        download.check_destination(into)
    return into


def submitted_to(into: Path, record: dict | None) -> float | None:
    """When the job was sent, if `into` is the folder it was sent from. In any other
    folder, an old file is not an earlier result of this project."""
    if record and Path(into).resolve() == Path(record["root"]).resolve():
        return record["submitted"]
    return None


def cmd_wait(args) -> int:
    """Block until a job ends, then show the end of its output and fetch results."""
    out = args.out
    outputs = [download.requested(path) for path in args.output]
    wanted = bool(outputs or args.changed)
    if args.into is not None and not wanted:
        raise RunthereError("wait --into needs -o PATH or --changed to select files", "usage")
    worker, record = connect_for(args, args.job_id)
    out.host = hint_host(args, record)
    into = destination(args, record) if wanted else None
    if wanted:
        out.into = str(into.resolve())
    set_budget(args, worker)
    known = saved_name(args, record)  # the saved workers may change during the wait
    where = str(Path(args.into).resolve()) if args.into else None
    with known_job(args, args.job_id):
        try:
            job = await_job(worker, args.job_id)
        except Unreachable as exc:
            if getattr(exc, "job", None):
                set_job(args, exc.job, worker=known)
            raise may_still_run(
                exc, resume_command(args, args.job_id, out.host, outputs, where)) from exc
    set_job(args, job, worker=known)
    state = job["state"]
    silent = state not in FINISHED and worker.dropped
    if silent and args.json:
        say_not_answering(out, resume_command(args, args.job_id, out.host, outputs, where))
    with contextlib.suppress(RunthereError):
        if args.json:
            add_tail(args, worker, args.job_id, state, args.tail)
        else:
            print_tail(worker, args.job_id, TAIL if args.tail is None else args.tail)
    if state not in FINISHED:
        return still_running(out, args.job_id, state, report.wait_command(
            args.job_id, out.host, outputs, where, args.changed, max_wait=args.max_wait,
            tail=args.tail), silent)
    say(f"runthere: job {args.job_id} {outcome(state, job['exit_code'])}")
    code = exit_status(state, job["exit_code"])
    if not wanted:
        mention_changes(worker, args.job_id, out.host)
        return code
    return fetch_results(args, worker, args.job_id, into, outputs, code,
                         submitted_to(into, record), records.uploaded(args.job_id), state == "lost")


def print_tail(worker: Worker, job_id: str, lines: int) -> tuple[int, bytes]:
    """Print the last `lines` lines. Returns where in the output they end, and its last
    bytes, for `follow` to go on from."""
    data, end = worker.read_log(job_id, -LOG_CHUNK, wait=0)[:2]
    if lines > 0:
        data = reaching_back(worker, job_id, data, end, lines)
        # A carriage return redraws a line; keep its original bytes for the terminal.
        start = len(data) - data.endswith(b"\n")
        for _ in range(lines):
            start = data.rfind(b"\n", 0, start)
            if start < 0:
                break
        show(data[start + 1:])
    return end, data[-SEEN_BYTES:]


def reaching_back(worker: Worker, job_id: str, data: bytes, end: int, lines: int) -> bytes:
    """`data`, which ends at `end` of a job's output, with enough of what came before
    it to hold `lines` whole lines, or all of the output. Stops after TAIL_REACH bytes, or
    when the time of --max-wait is up, and says so."""
    chunks, start, breaks = [data], end - len(data), data.count(b"\n")
    needed = lines + data.endswith(b"\n")  # the trailing newline belongs to the last line
    while breaks < needed and start > 0:
        if end - start >= TAIL_REACH or worker.out_of_time():
            say(f"runthere: only the last {report.size_text(end - start)} of the output are shown; "
                f"`runthere logs {job_id}` prints all of it")
            break
        offset = max(0, start - LOG_CHUNK)
        earlier = worker.read_log(job_id, offset, wait=0)[0][:start - offset]
        if len(earlier) != start - offset:
            break
        breaks += earlier.count(b"\n")
        chunks.append(earlier)
        start = offset
    return b"".join(reversed(chunks))


def command_text(job: dict) -> str:
    return download.printable(shlex.join(job["command"]))


def print_jobs(jobs: list, width: int = 0) -> None:
    prefix = f"{'WORKER':<{width}}" if width else ""
    print(f"{prefix}{'ID':<14}{'STATE':<11}{'CREATED':<18}{'EXIT':<7}{'TIME':<9}COMMAND")
    for job in jobs:
        prefix = f"{job['worker']:<{width}}" if width else ""
        start, end = job.get("started"), job.get("finished")
        elapsed = owner.duration(end - start) if start is not None and end is not None else ""
        code = job.get("exit_code")
        print(f"{prefix}{job['id']:<14}{job['state']:<11}{when(job['created']):<18}"
              f"{code if code is not None else '':<7}{elapsed:<9}{command_text(job)[:60]}")


def listed_jobs(jobs: list[dict], newest: int | None = None,
                projects: dict[str, str] | None = None) -> list[dict]:
    facts = [report.job_facts(job) for job in jobs]
    visible = report.visible_jobs(facts, newest)
    if projects is None:
        projects = records.projects({job["id"] for job in visible if job["id"]})
    for job in visible:
        job["project"] = projects.get(job["id"])
    return facts


def cmd_jobs(args) -> int:
    if args.job_id:
        return show_job(args)
    config = load_hosts()
    if several_workers(args, config):
        return all_jobs(args, config)
    return show_jobs(args, connect(args).jobs())


def show_jobs(args, jobs: list[dict], width: int = 0) -> int:
    """Filter the combined history before applying the display limit."""
    if args.state:
        jobs = [job for job in jobs if job["state"] in args.state]
    projects = None
    if args.here:
        projects = records.projects({job["id"] for job in jobs if job["id"]})
        here = str(Path.cwd().resolve())
        jobs = [job for job in jobs if projects.get(job["id"]) == here]
    if args.json:
        args.out.newest_jobs = args.newest
        args.out.data["jobs"] = listed_jobs(jobs, args.newest, projects)
        return 0
    if not jobs:
        say("No jobs.")
        return 0
    # As in --json: the newest 20, and every running or queued job, so that a long history
    # does not push the job a person looks for off the screen.
    shown = report.visible_jobs(jobs, args.newest)
    print_jobs(shown, width)
    if len(shown) < len(jobs):
        say(f"({len(jobs) - len(shown)} older jobs not shown; "
            f"`runthere jobs -n {len(jobs)}` lists all)")
    return 0


def all_jobs(args, config: dict) -> int:
    """The jobs on every saved worker; one that cannot be asked is noted and left out."""
    def ask_worker(name: str):
        try:
            worker = saved_worker(config, name)
            return worker.fingerprint, worker.jobs(), None
        except RunthereError as exc:
            return None, [], exc

    names = list(config["hosts"])
    with ThreadPoolExecutor(max_workers=min(8, len(names))) as pool:
        answers = list(pool.map(ask_worker, names))
    jobs = []
    positions = {}
    for name, (fingerprint, found, error) in zip(names, answers):
        if error:
            say(f"runthere: skipped {name}: {error}")
        # Each token may see different jobs, even when it reaches the same worker.
        for job in found:
            key = (fingerprint, job["id"])
            row = {"worker": name, **job}
            if key in positions:
                if name == config.get("default"):
                    jobs[positions[key]] = row
            else:
                if job["id"]:
                    positions[key] = len(jobs)
                jobs.append(row)
    jobs.sort(key=lambda job: job["created"] or 0)
    args.out.data["skipped_workers"] = [{"name": name, "error": str(error)}
                                        for name, (_, _, error) in zip(names, answers) if error]
    if all(error for _, _, error in answers):
        if args.json:
            args.out.data["jobs"] = []
        args.out.fail(answers[0][2].kind, "no saved worker could be asked")
        return EXIT_RUNTHERE_ERROR
    width = max(8, *(len(name) + 2 for name in names))
    return show_jobs(args, jobs, width)


def show_job(args) -> int:
    """One job and what it changed."""
    worker, record = connect_for(args, args.job_id)
    args.out.host = hint_host(args, record)
    with known_job(args, args.job_id):
        job = worker.job(args.job_id)
    set_job(args, job)
    finished = job["state"] in FINISHED
    if not args.json:
        code = "" if job["exit_code"] is None else f" (exit {job['exit_code']})"
        print(f"job {args.job_id}: {job['state']}{code}")
        print(f"  command  {command_text(job)}")
        print(f"  created  {when(job['created'])}")
    if not finished:
        if not args.json:
            say("Changed files are listed once the job has ended.")
        return 0
    files, deleted, links = download.changes(worker, args.job_id)
    args.out.data.update(files=files, deleted=deleted)
    if links:
        args.out.data["links"] = links
    if args.json:
        return 0
    say_unlisted(job)
    say_links(links)
    if not files and not deleted:
        if not (job.get("changes") or {}).get("unlisted"):
            print("The job changed no files.")
    else:
        print("changed files:")
        for entry in files:
            print(f"  {entry['status']:<10}{download.printable(entry['path'])}  "
                  f"({report.size_text(entry['size'])})")
        for path in deleted:
            print(f"  {'deleted':<10}{download.printable(path)}")
    return 0


def cmd_logs(args) -> int:
    worker, record = connect_for(args, args.job_id)
    args.out.host = hint_host(args, record)
    with known_job(args, args.job_id):
        if args.json:
            job = worker.job(args.job_id)
            set_job(args, job)
            add_tail(args, worker, args.job_id, job["state"], args.tail)
            return 0
        if args.follow:
            host = ["--host", args.out.host] if args.out.host else []
            again = portable.join_command(["runthere", "logs", args.job_id, *host, "-f"])
            try:
                start, seen = 0, b""
                if args.tail is not None:
                    start, seen = print_tail(worker, args.job_id, args.tail)
                return follow(worker, args.job_id, again, start, seen)[1]
            except KeyboardInterrupt:
                return EXIT_INTERRUPTED
        if args.tail is not None:
            print_tail(worker, args.job_id, args.tail)
            return 0
        offset = 0
        while True:
            data, offset, state, _ = worker.read_log(args.job_id, offset, wait=0)
            show(data)
            # A short read means we have caught up with a job that is still writing.
            if len(data) < LOG_CHUNK:
                return 0


def cmd_pull(args) -> int:
    out = args.out
    outputs = [download.requested(path) for path in args.paths]
    if not outputs and not args.changed:
        raise RunthereError("name the files or folders to download, or use --changed", "usage")
    worker, record = connect_for(args, args.job_id)
    out.host = hint_host(args, record)
    into = destination(args, record)
    out.into = str(into.resolve())
    set_budget(args, worker)
    with known_job(args, args.job_id):
        job = worker.job(args.job_id)
    set_job(args, job)
    if job["state"] not in FINISHED:
        raise RunthereError(f"job {args.job_id} is still running; "
                            f"use `runthere wait {args.job_id}`", "busy")
    try:
        with transferring(args, worker):
            found = download.download(worker, args.job_id, into, paths=outputs, changed=args.changed,
                                      succeeded=job["state"] == "succeeded",
                                      submitted=submitted_to(into, record),
                                      uploaded=records.uploaded(args.job_id),
                                      deadline=worker.deadline, lost=job["state"] == "lost")
    except OutOfTime as exc:
        note(out, getattr(exc, "report", None))
        if not exc.progress:
            raise  # `ran_out` says that nothing got further
        out.unfinished = True
        say(f"runthere: --max-wait ran out while downloading; {len(out.downloaded)} file(s) "
            "written so far. Get the rest with: "
            + report.next_command(args, out, EXIT_STILL_RUNNING))
        return EXIT_STILL_RUNNING
    tell(found, args.job_id, out.host, outputs, args.changed, job)
    say_unlisted(job)
    note_problems(out, found, job["state"] == "succeeded")
    if found.listed:
        out.fail("conflict", "the job did not succeed, so --changed wrote nothing")
    return 0 if found.complete and not found.listed else EXIT_RUNTHERE_ERROR


def see_cancelled(worker: Worker, job_id: str, job: dict, deadline: float) -> tuple[dict, str]:
    """After the request: the job as last seen, and whether it is `cancelled`, was
    `finished` before, or is still `stopping` at the deadline."""
    if job["state"] in FINISHED - {"cancelled"}:
        say(f"Job {job_id} had already finished ({job['state']}); there is nothing to cancel.")
        return job, "finished"
    if job["state"] not in FINISHED:  # "running" in the reply would read as not cancelled
        worker.deadline = deadline
        with contextlib.suppress(RunthereError):  # the request itself got through
            job = await_job(worker, job_id, job)
        if job["state"] in FINISHED - {"cancelled"}:
            say(f"Job {job_id} finished ({job['state']}) before it could be cancelled.")
            return job, "finished"
    if job["state"] == "cancelled":
        say(f"Cancelled {job_id}.")
        return job, "cancelled"
    say(f"Cancel requested for {job_id}; it is still stopping.")
    return job, "stopping"


def cmd_cancel(args) -> int:
    if len(args.job_ids) == 1:
        job_id = args.job_ids[0]
        worker, _ = connect_for(args, job_id)
        with known_job(args, job_id):
            job = worker.cancel(job_id)
        job, _ = see_cancelled(worker, job_id, job, time.monotonic() + CANCEL_SECONDS)
        set_job(args, job)
        return 0

    listed = None
    job_ids = list(dict.fromkeys(args.job_ids))
    if args.all:
        listed = connect(args)
        jobs = [job for job in listed.jobs() if job["state"] not in FINISHED]
        # Queued jobs first, or one could start when a running job makes room for it.
        jobs.sort(key=lambda job: job["state"] != "queued")
        job_ids = [job["id"] for job in jobs]
        if not job_ids:
            say("You have no unfinished jobs on this worker.")

    # Every request goes out before any job is waited for, so all of them stop at once.
    asked = []
    failed = []
    for job_id in job_ids:
        try:
            # With --all, on the worker that was listed, whatever the local record says.
            worker = listed or connect_for(args, job_id)[0]
            with known_job(args, job_id):
                asked.append((worker, job_id, worker.cancel(job_id)))
        except (RunthereError, OSError) as exc:
            if isinstance(exc, OSError) and portable.closed_pipe(exc):
                raise
            failed.append({"id": job_id, "message": str(exc)})
            say(f"runthere: {job_id}: {exc}")
    seen: dict[str, list[str]] = {"cancelled": [], "finished": [], "stopping": []}
    deadline = time.monotonic() + CANCEL_SECONDS
    for worker, job_id, job in asked:
        seen[see_cancelled(worker, job_id, job, deadline)[1]].append(job_id)
    args.out.data.update(seen, failed=failed)
    if failed:
        raise RunthereError(f"Could not cancel {len(failed)} of {len(job_ids)} jobs.", "conflict")
    return 0


def remove_job(args, job_id: str) -> None:
    worker, _ = connect_for(args, job_id)
    with known_job(args, job_id):
        worker.remove(job_id)
    records.forget(job_id)
    say(f"Removed {job_id} from the worker.")


@contextlib.contextmanager
def needs_newer(worker: Worker, command: str, version: str):
    """Say which worker is too old for `command`: it answers only "not found"."""
    try:
        yield
    except RunthereError as exc:
        if getattr(exc, "status", None) != 404:
            raise
        theirs = str(worker.status().get("version") or "an older version")
        raise RunthereError(f"{worker.host} runs runthere {theirs}; `runthere {command}` needs "
                            f"{version} or newer there. "
                            f"{check.version_advice(__version__, theirs)}", exc.kind) from exc


def cmd_files(args) -> int:
    """What the worker keeps for you, and (with `free`) deleting it."""
    worker = connect(args)
    if args.action == "free":
        return free_files(args, worker)
    with needs_newer(worker, "files", "0.1.6"):
        found = worker.storage()
    cache, rows = found["cache"], found["jobs"]
    args.out.data.update(found)
    if args.json:
        return 0
    measured = [row for row in rows if row["bytes"] is not None]
    total = sum(row["bytes"] for row in measured)
    say(f"Uploaded files kept for reuse: {cache['files']} files, "
        f"{report.size_text(cache['bytes'])}.  Free them with: runthere files free --cache")
    unfinished = sum(1 for row in rows if row["state"] not in FINISHED)
    say(f"Your jobs: {len(rows)} ({unfinished} not finished), {report.size_text(total)} in their "
        "folders" + (f"; {len(rows) - len(measured)} too slow to measure" if len(measured) < len(rows)
                     else "") + ".")
    if measured:
        print(f"{'ID':<14}{'STATE':<11}{'CREATED':<18}{'SIZE':<11}NOTE")
        for row in sorted(measured, key=lambda row: -row["bytes"])[:10]:
            note = "holds a workspace" if row["workspace"] else ""
            print(f"{row['id']:<14}{row['state']:<11}{when(row['created']):<18}"
                  f"{report.size_text(row['bytes']):<11}{note}")
        if len(measured) > 10:
            say(f"(the 10 largest of {len(measured)}; `runthere jobs` lists them all)")
    if found["disk_free"] is not None:
        say(f"Free disk on the worker: {report.size_text(found['disk_free'])}.")
    say("To delete finished jobs and what they hold: runthere files free --jobs")
    return 0


def free_files(args, worker: Worker) -> int:
    if args.cache:
        with needs_newer(worker, "files", "0.1.6"):
            freed = worker.free_cache()
        args.out.data["cache_freed"] = freed
        say(f"Deleted {freed['files']} uploaded files ({report.size_text(freed['bytes'])}) "
            "from the worker. The next run sends what it needs again.")
    if args.jobs:
        args.finished, args.job_ids = True, []
        return cmd_rm(args)
    return 0


def cmd_rm(args) -> int:
    if args.finished:
        worker = connect(args)
        jobs = worker.jobs()
        finished = [job["id"] for job in jobs if job["state"] in FINISHED]
        removed = []
        failed = []
        for job_id in finished:
            try:
                # On the worker that was listed, whatever the local record of the job says.
                with known_job(args, job_id):
                    worker.remove(job_id)
                records.forget(job_id)
            except (RunthereError, OSError) as exc:
                if isinstance(exc, OSError) and portable.closed_pipe(exc):
                    raise
                failed.append({"id": job_id, "message": str(exc)})
                say(f"runthere: {job_id}: {exc}")
            else:
                removed.append(job_id)
                say(f"Removed {job_id} from the worker.")
        args.out.data.update(removed=removed, failed=failed)
        say(f"Removed {len(removed)} finished job(s).")
        if failed:
            raise RunthereError(f"Could not remove {len(failed)} of {len(finished)} finished jobs.",
                                "conflict")
        return 0

    if len(args.job_ids) == 1:
        remove_job(args, args.job_ids[0])
        args.out.data["removed"] = args.job_ids[0]
        return 0

    removed = []
    failed = []
    for job_id in args.job_ids:
        try:
            remove_job(args, job_id)
        except (RunthereError, OSError) as exc:
            if isinstance(exc, OSError) and portable.closed_pipe(exc):
                raise
            failed.append({"id": job_id, "message": str(exc)})
            say(f"runthere: {job_id}: {exc}")
        else:
            removed.append(job_id)
    args.out.data.update(removed=removed, failed=failed)
    if failed:
        raise RunthereError(f"Could not remove {len(failed)} of {len(args.job_ids)} jobs.", "conflict")
    return 0


WORKER_COMMANDS = (cmd_serve, cmd_code, cmd_new_token, cmd_tokens, cmd_revoke, cmd_tunnel,
                   *owner.COMMANDS, *service.COMMANDS)


def refuse_on_windows(args) -> None:
    if portable.WINDOWS and args.handler in WORKER_COMMANDS:
        raise RunthereError(
            f"`runthere {args.action}` is for the worker, and the worker needs Linux or macOS. "
            "To share this PC's compute, install runthere inside WSL2 and run it there. "
            "Windows itself can be the client: pair, login, run, wait, logs, pull.",
            "usage",
        )


# --- parser -----------------------------------------------------------------

class UsageExit(Exception):
    """The command line could not be understood."""


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        self.print_usage(sys.stderr)
        say(f"{self.prog}: error: {message}")
        raise UsageExit(message)


class StoreOnce(argparse.Action):
    """Store an option once and reject repeats instead of silently losing values."""

    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f"{option_string or self.dest} may only be specified once")
        setattr(namespace, self.dest, values)


def nonempty(text: str) -> str:
    if not text:
        raise argparse.ArgumentTypeError("give a non-empty value")
    return text


def number(kind: type, low: float, high: float, wanted: str):
    """An argparse type that accepts only numbers that can work."""
    def parse_number(text: str):
        try:
            value = kind(text)
        except ValueError:
            value = None
        if value is None or not low <= value <= high:  # NaN fails both comparisons
            raise argparse.ArgumentTypeError(f"give {wanted}")
        return value
    return parse_number


LARGEST = 10 ** 9  # more seconds, days or jobs than anyone means; infinity is refused
seconds = number(float, 0, LARGEST, "a number of seconds, 0 or more")
port_number = number(int, 1, 65535, "a port from 1 to 65535")
token_days = number(float, 0, 100_000, "a number of days; 0 means no expiry")
max_days = number(float, 0.001, 100_000, "a number of days above 0")  # renewal cannot be endless
line_count = number(int, 0, LARGEST, "a number of lines, 0 or more")


def json_option(sub) -> None:
    sub.add_argument("--json", action="store_true",
                     help="print one JSON object on stdout, with the next command to run")


def wake_options(sub) -> None:
    sub.add_argument("--wake", action="store_true",
                     help="if the worker does not answer, send it a Wake-on-LAN packet and wait "
                          "for it (only from the worker's own network)")
    sub.add_argument("--wake-wait", type=seconds, metavar="SECONDS",
                     help="how long --wake waits for the worker (default 60)")


JOB_ID = "the ID `run` printed (`runthere jobs` lists them)"


def build_parser() -> Parser:
    parser = Parser(
        prog="runthere",
        description="Run heavy commands on another machine you own.",
        epilog=START_HERE,
        formatter_class=lambda prog: argparse.RawDescriptionHelpFormatter(
            prog, max_help_position=22),  # or `check (status)` takes a line of its own
    )
    parser.add_argument("--version", action="version", version=f"runthere {__version__}")
    commands = parser.add_subparsers(dest="action", required=True, metavar="command")

    def command(name: str, handler, help_text: str,
                aliases: tuple = ()) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text, description=help_text,
                                  aliases=list(aliases))
        sub.set_defaults(handler=handler, command_name=name)
        return sub

    def code_options(sub, inherit: bool = False) -> None:
        # For `code`, left unset means "as `serve` was started" (see `inherited_code_options`).
        def default(value):
            return None if inherit else value

        sub.add_argument("--code-ttl", type=number(int, 1, LARGEST, "a number of seconds, 1 or more"),
                         default=default(600), help="seconds the code stays valid (default 600)")
        sub.add_argument("--token-days", type=token_days, default=default(access.DEFAULT_TOKEN_DAYS),
                         help="a paired token ends after this many days without use; "
                              "0 means no expiry (default 30)")
        sub.add_argument("--max-days", type=max_days, default=default(access.DEFAULT_MAX_DAYS),
                         help="however much it is used, it ends this many days after pairing "
                              "(default 180)")
        sub.add_argument("--no-renew", action="store_true", default=default(False),
                         help="fixed end date: using the token does not extend it")

    def remote(name: str, handler, help_text: str, aliases: tuple = (),
               *, examples: tuple = ()) -> argparse.ArgumentParser:
        sub = command(name, handler, help_text, aliases)
        if examples:
            sub.formatter_class = argparse.RawDescriptionHelpFormatter
            sub.epilog = "Examples:\n  " + "\n  ".join(examples)
        sub.add_argument("--host", type=nonempty, default=os.environ.get("RUNTHERE_HOST") or None,
                         help="saved worker to use (overrides RUNTHERE_HOST)")
        return sub

    sub = command("serve", cmd_serve, "[worker] share this machine's compute")
    sub.add_argument("--bind", default="0.0.0.0", help="address to listen on (127.0.0.1 for tunnel only)")
    sub.add_argument("--port", type=port_number, default=DEFAULT_PORT,
                     help=f"TCP port to listen on (default {DEFAULT_PORT})")
    sub.add_argument("--slots", type=number(int, 1, 1000, "a number of jobs, 1 or more"), default=1,
                     help="jobs to run at once (default 1)")
    sub.add_argument("--docker", metavar="IMAGE", help="run every job inside this container image")
    sub.add_argument("--docker-gpus", action="store_true", help="give containers the GPUs")
    sub.add_argument("--docker-network", choices=DOCKER_NETWORKS,
                     help="none: containers get no network")
    sub.add_argument("--docker-shm-size", metavar="SIZE",
                     help="size of a container's /dev/shm (for example 1g)")
    sub.add_argument("--max-upload-mb", default=4096,
                     type=number(int, 1, LARGEST, "a number of megabytes, 1 or more"),
                     help="largest project accepted (default 4096)")
    sub.add_argument("--keep-days", type=number(float, 0, 100_000, "a number of days, 0 or more"),
                     default=7, help="delete finished jobs after this long (default 7)")
    sub.add_argument("--no-code", action="store_true", help="do not open pairing on start")
    awake = sub.add_mutually_exclusive_group()
    awake.add_argument("--stay-awake", action="store_true",
                       help="do not sleep while on mains power, even when idle")
    awake.add_argument("--no-keep-awake", action="store_true",
                       help="leave sleep alone, even while a job runs")
    code_options(sub)
    limits.add_options(sub)

    code_options(command("code", cmd_code, "[worker] show a new pairing code"), inherit=True)
    sub = command("new-token", cmd_new_token, "[worker] create a token to paste on another machine")
    sub.add_argument("--name", help="what the token is for, shown by `runthere tokens`")
    sub.add_argument("--ip", help="address the other machine will use (default: detected)")
    sub.add_argument("--port", type=port_number, help="default: the port `runthere serve` uses")
    sub.add_argument("--token-days", type=token_days, default=access.DEFAULT_TOKEN_DAYS,
                     help="fixed lifetime; 0 means no expiry (default 30)")
    json_option(command("tokens", cmd_tokens, "[worker] list issued tokens"))
    sub = command("revoke", cmd_revoke, "[worker] revoke tokens")
    sub.add_argument("token_ids", nargs="*", metavar="token_id",
                     help="one or more, as `runthere tokens` shows them")
    sub.add_argument("--all", action="store_true",
                     help="every token, and close an open pairing code")
    sub.add_argument("--expired", action="store_true",
                     help="every token that has ended; this also gives up the 30 days in which a "
                          "computer that pairs again can take over the old cache")
    sub.add_argument("--same-client", action="store_true",
                     help="also the other tokens paired by the same computers")
    owner.add_parser(commands)
    background = "[worker] keep the worker running in the background (opt-in)"
    sub = commands.add_parser("service", help=background, description=background)
    sub.set_defaults(command_name="service")
    service.add_arguments(sub)
    sub = command("tunnel", cmd_tunnel, "[worker] let an SSH server reach this machine")
    sub.add_argument("target", help="user@server, as you would give it to ssh")
    sub.add_argument("--port", type=port_number,
                     help="port `runthere serve` listens on here (default: the port it last used, "
                          f"else {DEFAULT_PORT})")

    sub = command("pair", cmd_pair, "connect to a worker with its IP and pairing code")
    sub.add_argument("--ip", help="address that `runthere serve` showed (asked for if left out); several, separated by commas, are tried in order and the first that answers is used")
    sub.add_argument("--port", type=port_number, default=DEFAULT_PORT, help="port, if `serve` showed one")
    sub.add_argument("--code", help="pairing code; visible to other users of this machine, "
                                    "so leave it out to be asked")
    sub.add_argument("--name", help="what to call this worker (default: its hostname)")
    sub = command("setup", cmd_setup, "(experimental) set up a worker over your SSH login, "
                                      "and pair with it; asks first")
    sub.add_argument("target", help="user@host, as you would give it to ssh")
    sub.add_argument("--name", help="what to call this worker (default: its hostname)")
    sub.add_argument("--ip", help="address to reach the worker at (default: the one ssh uses)")
    sub.add_argument("--port", type=port_number, help="port for a new background service")
    sub.add_argument("--boot", action="store_true",
                     help="Linux: the service also runs from boot and after logout")
    sub.add_argument("--docker", metavar="IMAGE", help="the service runs every job in this image")
    sub.add_argument("--no-service", action="store_true",
                     help="do not install a background service there")
    sub.add_argument("--source", metavar="SPEC",
                     help="what uv or pipx installs there if runthere is missing "
                          "(default: the latest release on PyPI)")
    sub = command("login", cmd_login, "save a token obtained elsewhere")
    sub.add_argument("token", nargs="?", help="visible to other users of this machine as an "
                                             "argument, so leave it out to be asked")
    sub.add_argument("--name", help="what to call this worker (default: its hostname)")
    remote("token", cmd_token, "print a saved token")
    json_option(command("hosts", cmd_hosts, "list saved workers"))
    command("use", cmd_use, "choose the default worker").add_argument(
        "name", help="saved worker (see `runthere hosts`)")
    sub = command("rename", cmd_rename, "give a saved worker another name")
    sub.add_argument("old", type=nonempty, help="saved worker (see `runthere hosts`)")
    sub.add_argument("new", type=nonempty, help="what to call it from now on")
    command("forget", cmd_forget, "delete a saved worker").add_argument(
        "name", help="saved worker (see `runthere hosts`)")
    sub = command("address", cmd_address, "show or set where a saved worker is")
    sub.add_argument("name", help="saved worker (see `runthere hosts`)")
    sub.add_argument("addresses", nargs="*", metavar="address",
                     help="host or host:port, the first tried first; replaces the saved ones")
    sub.add_argument("--reset", action="store_true",
                     help="go back to the address it was paired with, and its .local name")
    sub = command("find", cmd_find, "look on the local network for a worker whose address changed")
    sub.add_argument("name", nargs="?", help="saved worker (default: the default one)")
    sub.add_argument("--network", action="append", default=[], metavar="CIDR",
                     help="private network to search, such as 192.168.5.0/24; repeatable "
                          "(default: the /24 around this computer and the saved addresses)")
    sub.add_argument("--port", type=port_number, help="default: the saved one")

    sub = command("wake", cmd_wake, "wake a sleeping worker with a Wake-on-LAN packet "
                                    "(from a computer on its network)")
    sub.add_argument("name", nargs="?", help="saved worker (default: the default one)")
    sub.add_argument("--mac", action="append", default=[], metavar="AA:BB:CC:DD:EE:FF",
                     help="the worker's MAC address, if none is saved or to use another")
    sub.add_argument("--broadcast", metavar="ADDRESS",
                     help="IPv4 broadcast address to send to, such as 192.168.1.255 "
                          "(default: worked out from the worker's address)")
    sub.add_argument("--wait", type=seconds, metavar="SECONDS",
                     help="then wait this long for the worker to answer; exit 69 if it does not")
    json_option(sub)

    help_text = "teach AI coding agents to use runthere"
    sub = commands.add_parser("agent", help=help_text, description=help_text)
    sub.set_defaults(command_name="agent")
    actions = sub.add_subparsers(dest="agent_action", required=True, metavar="action")
    for name, handler, help_text in (("install", cmd_agent_install, "install the agent skill"),
                                     ("show", cmd_agent_show, "print the agent skill")):
        sub = actions.add_parser(name, help=help_text, description=help_text)
        sub.set_defaults(handler=handler)
        json_option(sub)
    actions.choices["show"].add_argument(
        "--short", action="store_true", help="print a few lines for an instruction file")
    where = actions.choices["install"].add_mutually_exclusive_group()
    where.add_argument("--project", action="store_true",
                       help="for agents working in the current directory, not for all of yours")
    where.add_argument("--dir", help="write one copy into this skills folder")

    sub = command("mcp", cmd_mcp, "serve runthere to MCP clients (coding agents) on stdin and stdout")
    sub.add_argument("--read-only", action="store_true",
                     help="offer only workers, check, jobs, logs and wait without downloads: "
                          "no run, pull or cancel")
    sub.add_argument("--worker", metavar="NAME", type=nonempty,
                     help="always use this saved worker; the agent cannot choose another")

    sub = remote("check", cmd_check, "compare this machine with the worker (alias: status)",
                 aliases=("status",))
    json_option(sub)
    wake_options(sub)
    sub = remote("run", cmd_run, "run a command on the worker", examples=(
        "runthere run -o dist/ -- make release",
        "runthere run --detach -- python3 train.py",
    ))
    sub.add_argument("--dir", default=".", help="project to upload (default: current directory)")
    sub.add_argument("--dry-run", action="store_true",
                     help="list what would be uploaded, largest first; send nothing")
    sub.add_argument("-o", "--output", action="append", default=[], metavar="PATH",
                     help="file or folder to download afterwards; repeatable")
    sub.add_argument("--env", action="append", default=[], metavar="KEY[=VALUE]",
                     help="set a variable for the job; repeatable. KEY=VALUE is visible to "
                          "other users of this machine, so use KEY alone for secrets")
    sub.add_argument("--env-file", metavar="FILE", action=StoreOnce, type=nonempty,
                     help="read job variables from this local KEY=VALUE file; only "
                          "once; --env values take precedence")
    sub.add_argument("--changed", action="store_true",
                     help="download everything the job added or modified, if it succeeds")
    sub.add_argument("--timeout", type=number(int, 1, LARGEST, "a number of seconds, 1 or more"),
                     help="stop the job after this many seconds")
    sub.add_argument("-d", "--detach", action="store_true", help="submit, print the job ID and return")
    sub.add_argument("--no-queue", action="store_true", help="fail instead of queueing if busy")
    sub.add_argument("--new", action="store_true",
                     help="start another job even if the same one is unfinished")
    sub.add_argument("--workspace", action="store_true",
                     help="keep this project's folder on the worker from run to run")
    sub.add_argument("--tail", type=line_count, metavar="N",
                     help="do not stream the output; show its last N lines at the end")
    sub.add_argument("--max-wait", type=seconds, metavar="SECONDS",
                     help="return after this long in all (upload, watching and download) with "
                          "exit 75; the job keeps running")
    json_option(sub)
    wake_options(sub)
    sub.add_argument("command", nargs=argparse.REMAINDER, help="-- command and arguments")

    sub = remote("jobs", cmd_jobs, "list your jobs, or show one and what it changed")
    sub.add_argument("job_id", nargs="?", help="one job (default: list them)")
    sub.add_argument("--state", choices=report.STATES, action="append",
                     help="show jobs in this state (repeat for several states)")
    sub.add_argument("-n", dest="newest", metavar="N", type=number(int, 1, LARGEST, "a positive job count"),
                     help="show only the newest N matching jobs")
    sub.add_argument("--here", action="store_true",
                     help="only jobs recorded on this computer for the current folder")
    json_option(sub)
    sub = remote("wait", cmd_wait, "wait for a detached job and fetch its results", examples=(
        "runthere wait JOB_ID",
        "runthere wait JOB_ID -o checkpoints/",
    ))
    sub.add_argument("job_id", help=JOB_ID)
    sub.add_argument("--max-wait", type=seconds, metavar="SECONDS",
                     help="return after this long in all with exit 75")
    sub.add_argument("--tail", type=line_count, help="lines of output to show (default 40; "
                                              "with --json 100)")
    json_option(sub)
    sub.add_argument("-o", "--output", action="append", default=[], metavar="PATH",
                     help="file or folder to download; repeatable")
    sub.add_argument("--changed", action="store_true",
                     help="download everything the job added or modified, if it succeeded")
    sub.add_argument("--into", type=nonempty, metavar="DIR",
                     help="where to download to (default: the project the job came from)")
    sub = remote("logs", cmd_logs, "print a job's output")
    sub.add_argument("job_id", help=JOB_ID)
    sub.add_argument("-f", "--follow", action="store_true",
                     help="keep printing until the job ends")
    sub.add_argument("--tail", type=line_count, metavar="N", help="only the last N lines")
    json_option(sub)
    sub = remote("pull", cmd_pull, "download results from a finished job", examples=(
        "runthere pull JOB_ID dist/",
        "runthere pull JOB_ID --changed",
    ))
    sub.add_argument("job_id", help=JOB_ID)
    sub.add_argument("paths", nargs="*", default=[], metavar="path",  # or 3.11 requires it
                     help="file or folder to download (omit with --changed)")
    sub.add_argument("-o", "--output", action="append", default=[], dest="also", metavar="PATH",
                     help="the same, as `run` and `wait` take it; may be repeated")
    sub.add_argument("--changed", action="store_true",
                     help="download everything the job added or modified, if it succeeded")
    sub.add_argument("--into", type=nonempty, metavar="DIR",
                     help="where to download to (default: the project the job came from)")
    sub.add_argument("--max-wait", type=seconds, metavar="SECONDS",
                     help="return after this long in all with exit 75; pull again for the rest")
    json_option(sub)
    sub = remote("files", cmd_files, "see what the worker keeps for you, and free it", examples=(
        "runthere files",
        "runthere files free --cache",
        "runthere files free --jobs",
    ))
    sub.add_argument("action", nargs="?", choices=("free",),
                     help="free: delete what the options below name")
    sub.add_argument("--cache", action="store_true",
                     help="with free: delete the uploaded files the worker keeps for reuse")
    sub.add_argument("--jobs", action="store_true",
                     help="with free: delete your finished jobs and their folders")
    json_option(sub)
    for name, handler, help_text in (("cancel", cmd_cancel, "stop jobs"),
                                     ("rm", cmd_rm, "delete finished jobs from the worker")):
        sub = remote(name, handler, help_text)
        sub.add_argument("job_ids", metavar="JOB_ID", nargs="*", help=JOB_ID)
        if name == "rm":
            sub.add_argument("--finished", action="store_true",
                             help="remove every finished job on the chosen worker")
        else:
            sub.add_argument("--all", action="store_true",
                             help="cancel all your unfinished jobs on the chosen worker")
        json_option(sub)
    parser.commands = commands.choices
    return parser


def expand_short_form(argv: list[str]) -> list[str]:
    """`runthere [run options] -- cmd` is `runthere run [run options] -- cmd`."""
    if "--" not in argv:
        return argv
    options = set(build_parser().commands["run"]._option_string_actions) - {"-h", "--help"}
    first = argv[0]
    short = first == "--" or first.split("=")[0] in options or first[:2] == "-o"
    return ["run", *argv] if short else argv


def parse(argv: list[str]) -> argparse.Namespace:
    parser = build_parser()
    if argv and argv[0] == "help":
        rest = argv[1:]
        if not rest:
            parser.parse_args(["--help"])
        if len(rest) == 1 and not rest[0].startswith("-"):
            if rest[0] in parser.commands:
                parser.parse_args([rest[0], "--help"])
            close = difflib.get_close_matches(rest[0], parser.commands, n=1)
            hint = f" Did you mean 'runthere help {close[0]}'?" if close else ""
            parser.error(f"{rest[0]!r} is not a runthere command.{hint} (see runthere --help)")
        parser.parse_args([*rest, "--help"])
    if argv and not argv[0].startswith("-") and argv[0] not in parser.commands:
        close = difflib.get_close_matches(argv[0], parser.commands, n=1)
        hint = f" Did you mean 'runthere {close[0]}'?" if close else ""
        parser.error(f"{argv[0]!r} is not a runthere command.{hint} "
                     "To run a program on the worker: "
                     "runthere run -- PROGRAM ARGS (see runthere --help)")
    args, extra = parser.parse_known_args(argv)
    # argparse takes the paths of `pull` in one run only: also accept them after an option.
    if extra and args.command_name == "pull" and not any(word.startswith("-") for word in extra):
        args.paths += extra
    elif extra:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    if args.command_name == "pull":  # one list, so suggested commands keep them all
        args.paths += args.also
    if args.command_name == "logs" and args.follow and args.json:
        parser.error("--json prints one object at the end; leave out --follow")
    if args.command_name == "jobs" and args.job_id and (args.state or args.newest or args.here):
        parser.error("--state, -n and --here filter a list; leave out the job ID")
    if args.command_name == "files":
        if args.action == "free" and not (args.cache or args.jobs):
            parser.error("free needs --cache, --jobs or both")
        if args.action != "free" and (args.cache or args.jobs):
            parser.error("--cache and --jobs go with `free`: runthere files free --cache")
    if args.command_name == "rm":
        if args.finished and args.job_ids:
            parser.error("name job IDs or use --finished, not both")
        if not args.finished and not args.job_ids:
            parser.error("name one or more job IDs, or use --finished")
    if args.command_name == "cancel":
        if args.all and args.job_ids:
            parser.error("name job IDs or use --all, not both")
        if not args.all and not args.job_ids:
            parser.error("name one or more job IDs, or use --all")
    return args


def usage_error(argv: list[str], message: str) -> int:
    """With --json, an unusable command line is answered with an object too."""
    words = argv[:argv.index("--")] if "--" in argv else argv
    if "--json" in words:
        name = words[0] if words and words[0] in build_parser().commands else None
        out = report.Outcome("check" if name == "status" else name)
        out.fail("usage", message)
        print(json.dumps(out.envelope(EXIT_USAGE)))
    return EXIT_USAGE


def ran_out(args, exc: OutOfTime) -> int:
    """--max-wait ran out before there was a job to wait for."""
    out = args.out
    if getattr(exc, "unanswered", False):  # neither "not submitted" nor safe to run again
        message = ("--max-wait ran out while the worker was taking the job; it may have been "
                   f"created, {look_first(out.host)}")
        say(f"runthere: {message}")
        out.fail("transfer", message)
        return EXIT_RUNTHERE_ERROR
    if exc.progress:
        if out.job is None:
            out.state = "uploading"
        out.unfinished = True
        again = report.next_command(args, out, EXIT_STILL_RUNNING)
        say("runthere: --max-wait ran out before the job was submitted."
            + (f" Continue with: {again}" if again else ""))
        return EXIT_STILL_RUNNING
    message = "nothing got further within --max-wait; raise it"
    say(f"runthere: {message}")
    out.fail("transfer", message)
    return EXIT_RUNTHERE_ERROR


def run_command(args) -> int:
    out = args.out
    try:
        refuse_on_windows(args)
        return args.handler(args)
    except OutOfTime as exc:
        return ran_out(args, exc)
    except RunthereError as exc:
        say(f"runthere: {exc}")
        note(out, getattr(exc, "report", None))
        out.progress = getattr(exc, "progress", False) or bool(out.downloaded)
        out.unpaired = getattr(exc, "unpaired", False)
        out.fail(exc.kind, str(exc))
        return EXIT_RUNTHERE_ERROR
    except (KeyboardInterrupt, EOFError):
        say()
        return EXIT_INTERRUPTED
    except OSError as exc:
        if portable.closed_pipe(exc):  # `main` deals with it
            raise
        # Never exit 1 here: that would look like the job itself failing.
        say(f"runthere: {exc}")
        out.fail("internal", str(exc))
        return EXIT_RUNTHERE_ERROR
    except Exception as exc:  # a fault of runthere's own
        traceback.print_exc()
        say("runthere: internal error. Please report it, with the lines above and no secrets: "
            "https://github.com/ApoorvSaxena0109/runthere/issues")
        out.fail("internal", f"{type(exc).__name__}: {exc}")
        return EXIT_RUNTHERE_ERROR


def main(argv: list[str] | None = None) -> int:
    began = time.monotonic()
    # A launcher may close a standard stream: Python then has None in its place, and
    # messages would go to stdout, or reading would crash. An empty stream stands in.
    for name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, mode, encoding="utf-8"))
    # A character that the output cannot encode, as in a job's command, must not crash us.
    # Other error handlers stay: the C locale's passes on bytes of names as they are.
    for stream in (sys.stdout, sys.stderr):
        if not hasattr(stream, "reconfigure"):
            continue
        # On Windows, pipes and files can default to a code page that loses file names.
        if portable.WINDOWS and hasattr(stream, "isatty") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="replace")
        elif portable.WINDOWS or stream.errors == "strict":
            stream.reconfigure(errors="replace")
    supplied = sys.argv[1:] if argv is None else list(argv)
    argv = expand_short_form(supplied)
    if not argv:
        build_parser().print_help(sys.stderr)
        return EXIT_USAGE
    try:
        args = parse(argv)
        # Expansion inserted a subcommand; a second, misplaced ``run`` before
        # the delimiter must not become the name of a program on the worker.
        if argv != supplied and args.command[:1] == ["run"]:
            build_parser().commands["run"].error(
                "put 'run' before its options or omit it; "
                "to run a program named 'run', use '-- run'"
            )
    except UsageExit as exc:
        return usage_error(argv, str(exc))
    args.began = began
    args.out = report.Outcome(args.command_name)
    try:
        code = run_command(args)
        if getattr(args, "json", False):
            print(json.dumps(args.out.envelope(
                code, report.next_command(args, args.out, code))))
        sys.stdout.flush()  # surface a closed pipe here, not during interpreter exit
        return code
    except OSError as exc:
        if not portable.closed_pipe(exc):
            raise
        # For example `runthere logs ID | head`.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        try:  # what it still holds would fail at exit, and make that 120
            sys.stderr.flush()
        except OSError:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stderr.fileno())
        return EXIT_PIPE_CLOSED
