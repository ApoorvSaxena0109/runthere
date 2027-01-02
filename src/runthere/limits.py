# The limits the worker's owner puts on jobs.
"""What the owner of a worker allows a job to use.

Each limit is either enforced or `serve` refuses to start: see `cannot_enforce`.
None of them is a barrier against a hostile job without Docker, which runs as the
owner and can undo them.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import errno
import os
import selectors
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import system

CHUNK = 64 * 1024
TAIL_BYTES = 64 * 1024  # of the output past the limit, kept from its end
DRAIN_SECONDS = 5  # after a job ended, for what is still in the pipe
BATTERY_SECONDS = 10  # how long a reading of the power source is believed
PROBE_SECONDS = 20
CGROUP_ROOT = Path("/sys/fs/cgroup")
CONTAINER_PROCESSES = 10_000  # far more than a job needs, far fewer than stop a computer
BATTERY_MESSAGE = ("the worker is on battery power, and its owner does not allow new jobs then. "
                   "Try again once it is plugged in")
# Reads back what the system really set: systemd accepts limits that it cannot apply.
PROBE = (r'''c=/sys/fs/cgroup$(sed -n 's/^0:://p' /proc/self/cgroup); '''
         r'''echo "memory=$(cat "$c/memory.max" 2>/dev/null)"; '''
         r'''echo "cpu=$(cat "$c/cpu.max" 2>/dev/null)"''')


@dataclasses.dataclass(frozen=True)
class Limits:
    log_mb: int = 100  # of one job's output; 0: no limit
    nice: int = 10  # how much lower a job's priority is than usual; 0: not lowered
    max_timeout: int | None = None  # seconds
    job_disk_mb: int | None = None  # of one job's folder
    min_free_mb: int = 1024  # of the disk runthere writes to; 0: not watched
    memory_mb: int | None = None
    cpus: float | None = None
    processes: int | None = None  # threads count too; 0: no limit, None: nothing was asked
    allow_battery: bool = True  # the command line turns this off unless asked
    approve: bool = False  # the owner agrees to each job before it starts

    def public(self) -> dict:
        return dataclasses.asdict(self)

    def summary(self) -> str:
        """One line for the owner."""
        parts = [f"output {self.log_mb} MB a job" if self.log_mb else "output not limited",
                 f"nice {self.nice}" if self.nice else "normal priority"]
        if self.max_timeout:
            parts.append(f"{self.max_timeout} s a job")
        if self.job_disk_mb:
            parts.append(f"{self.job_disk_mb} MB of files a job")
        if self.min_free_mb:
            parts.append(f"jobs stop under {self.min_free_mb} MB of free disk")
        if self.memory_mb:
            parts.append(f"{self.memory_mb} MB of memory a job")
        if self.cpus:
            parts.append(f"{self.cpus:g} CPUs a job")
        if self.processes:
            parts.append(f"{self.processes} processes a job")
        if self.approve:
            parts.append("each job needs your approval")
        parts.append("jobs on battery too" if self.allow_battery else "no new jobs on battery")
        return ", ".join(parts)


# --- the command line -------------------------------------------------------

def _number(kind: type, low: float, high: float, wanted: str):
    def parse(text: str):
        try:
            value = kind(text)
        except ValueError:
            value = None
        if value is None or not low <= value <= high:  # NaN fails both comparisons
            raise argparse.ArgumentTypeError(f"give {wanted}")
        return value
    return parse


def add_options(sub: argparse.ArgumentParser) -> None:
    """The limits, as options of `serve` and `service install`."""
    default = Limits()
    whole = _number(int, 0, 10 ** 9, "a whole number, 0 or more")
    positive = _number(int, 1, 10 ** 9, "a whole number, 1 or more")
    group = sub.add_argument_group("limits on jobs")
    group.add_argument("--max-log-mb", type=whole, default=default.log_mb, metavar="N",
                       help="keep this much of a job's output, and its end; 0: all (default 100)")
    group.add_argument("--nice", type=_number(int, 0, 19, "a number from 0 to 19"),
                       default=default.nice, help="lower the priority of jobs by this; 0: do not "
                                                  "(default 10)")
    group.add_argument("--max-timeout", type=positive, metavar="SECONDS",
                       help="stop every job after this long, whatever it asked for")
    group.add_argument("--max-job-disk-mb", type=positive, metavar="N",
                       help="stop a job whose folder grows past this")
    group.add_argument("--min-free-mb", type=whole, default=default.min_free_mb, metavar="N",
                       help="stop jobs when the disk has less than this free; 0: do not "
                            "(default 1024)")
    group.add_argument("--max-memory-mb", type=positive, metavar="N",
                       help="memory a job may use (Docker, or Linux with systemd)")
    group.add_argument("--max-cpus", type=_number(float, 0.05, 4096, "a number of CPUs above 0"),
                       metavar="N", help="CPUs a job may use (Docker, or Linux with systemd)")
    group.add_argument("--max-processes", type=whole, metavar="N",
                       help="processes and threads a job may have at once (Docker); 0: no limit "
                            f"(default {CONTAINER_PROCESSES})")
    group.add_argument("--allow-battery", action="store_true",
                       help="take new jobs while this computer runs on battery")
    group.add_argument("--approve", action="store_true",
                       help="start a job only after you agreed to it, with `runthere worker approve`")


# Each option of `add_options`, and the field of `Limits` that it sets.
OPTIONS = {"max_log_mb": "log_mb", "nice": "nice", "max_timeout": "max_timeout",
           "max_job_disk_mb": "job_disk_mb", "min_free_mb": "min_free_mb",
           "max_memory_mb": "memory_mb", "max_cpus": "cpus",
           "max_processes": "processes", "allow_battery": "allow_battery",
           "approve": "approve"}


def given(args) -> dict:
    """The limits named on a command line whose options default to None."""
    return {field: getattr(args, option) for option, field in OPTIONS.items()
            if getattr(args, option) is not None}


def from_args(args) -> Limits:
    return Limits(args.max_log_mb, args.nice, args.max_timeout, args.max_job_disk_mb,
                  args.min_free_mb, args.max_memory_mb, args.max_cpus, args.max_processes,
                  args.allow_battery, args.approve)


def flags(limits: Limits) -> list[str]:
    """The options that give these limits; none for what `serve` does anyway."""
    usual = Limits(allow_battery=False)
    words = []
    for name, option in (("log_mb", "--max-log-mb"), ("nice", "--nice"),
                         ("max_timeout", "--max-timeout"), ("job_disk_mb", "--max-job-disk-mb"),
                         ("min_free_mb", "--min-free-mb"), ("memory_mb", "--max-memory-mb"),
                         ("cpus", "--max-cpus"), ("processes", "--max-processes")):
        value = getattr(limits, name)
        if value is not None and value != getattr(usual, name):
            words += [option, f"{value:g}" if isinstance(value, float) else str(value)]
    if limits.allow_battery:
        words.append("--allow-battery")
    if limits.approve:
        words.append("--approve")
    return words


# --- memory and CPU ---------------------------------------------------------

def find_systemd_run() -> str | None:
    """The systemd-run command, never one found relative to the current folder."""
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    safe = os.pathsep.join(entry for entry in entries if os.path.isabs(entry))
    return shutil.which("systemd-run", path=safe) if safe else None


def scope(limits: Limits, program: str) -> list[str]:
    """What goes in front of a command to hold it, and what it starts, to the limits."""
    argv = [program, "--user", "--scope", "--quiet", "--collect"]
    if limits.memory_mb:
        argv += ["-p", f"MemoryMax={limits.memory_mb}M", "-p", "MemorySwapMax=0"]
    if limits.cpus:
        argv += ["-p", f"CPUQuota={max(1, round(limits.cpus * 100))}%"]
    return argv + ["--"]


def cannot_enforce(limits: Limits, docker_image: str | None, env: dict,
                   platform: str = sys.platform) -> str | None:
    """Why a limit that was asked for would not hold here, or None if it does."""
    if limits.processes and not docker_image:
        return "--max-processes needs --docker IMAGE. Use it, or leave out --max-processes."
    wanted = [option for option, value in (("--max-memory-mb", limits.memory_mb),
                                           ("--max-cpus", limits.cpus)) if value]
    if not wanted or docker_image:  # Docker is given them
        return None
    names = " and ".join(wanted)
    instead = f"Use --docker IMAGE, or leave out {names}."
    if not platform.startswith("linux"):
        return ("this system has no way to hold a job and everything it starts to a memory or "
                f"CPU limit. {instead}")
    program = find_systemd_run()
    controllers = CGROUP_ROOT / "cgroup.controllers"
    if not program or not controllers.exists():
        return f"{names} needs systemd and cgroup v2, which this system does not have. {instead}"
    try:
        offered = controllers.read_text().split()
    except OSError:
        offered = None  # the probe below still tells whether the limit holds
    if limits.memory_mb and offered is not None and "memory" not in offered:
        return ("the kernel does not offer the memory controller that --max-memory-mb needs here. It "
                "may need enabling on the boot command line (for example `cgroup_enable=memory`), then "
                "a restart; in a container, the host may not have passed it down. Use --docker IMAGE, "
                "or leave out --max-memory-mb.")
    try:
        done = subprocess.run([*scope(limits, program), "/bin/sh", "-c", PROBE], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=PROBE_SECONDS)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"systemd-run did not work ({exc}). {instead}"
    if done.returncode:
        said = "".join(ch for ch in done.stderr.strip()[:200] if ch.isprintable())
        return f"systemd-run --user did not work ({said}). {instead}"
    found = dict(line.partition("=")[::2] for line in done.stdout.splitlines())
    ignored = []
    if limits.memory_mb and found.get("memory", "").strip() in ("", "max"):
        ignored.append("--max-memory-mb")
    if limits.cpus and found.get("cpu", "").split(" ")[0].strip() in ("", "max"):
        ignored.append("--max-cpus")
    if ignored:
        return (f"this system accepts {' and '.join(ignored)} but does not apply it: your user "
                "has not been delegated that cgroup controller (systemd's `Delegate=` for "
                f"user@.service, which needs an administrator). Use --docker IMAGE, or leave out "
                f"{' and '.join(ignored)}.")
    return None


def for_docker(limits: Limits, docker: str) -> Limits:
    """The limits of jobs that run in containers: the number of processes is bounded unless
    the owner chose otherwise, or a job that starts them without end stops the computer."""
    if limits.processes is not None:
        return limits
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        said = subprocess.run([docker, "info", "--format", "{{.PidsLimit}}"], capture_output=True,
                              text=True, timeout=PROBE_SECONDS)
        if said.stdout.strip() == "false":  # it would say so in the output of every job
            return limits
    return dataclasses.replace(limits, processes=CONTAINER_PROCESSES)


def docker_flags(limits: Limits) -> list[str]:
    argv = []
    if limits.memory_mb:
        argv += ["--memory", f"{limits.memory_mb}m", "--memory-swap", f"{limits.memory_mb}m"]
    if limits.cpus:
        argv += ["--cpus", f"{limits.cpus:g}"]
    if limits.processes:
        argv += ["--pids-limit", str(limits.processes)]
    if limits.nice:  # niceness does not reach into a container; its share of a busy CPU does
        argv += ["--cpu-shares", str(max(2, round(1024 / 1.25 ** limits.nice)))]
    return argv


def check_program(name: str, folder: str, env: dict) -> None:
    """FileNotFoundError if there is no such program: behind `systemd-run`, a missing
    command would not be told apart from one that failed."""
    places = [name] if os.sep in name else [
        os.path.join(entry or ".", name) for entry in env.get("PATH", os.defpath).split(os.pathsep)]
    for place in places:
        path = os.path.join(folder, place)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return
    raise FileNotFoundError(errno.ENOENT, "not found", name)


# --- priority ---------------------------------------------------------------

def _lower_group(group: int, nice: int) -> None:
    """Lower a process group, and look whether that worked. A process that is just then
    replacing itself with another program, as `python` of python.org does on macOS, can be
    passed over."""
    for pause in (0.01, 0.03, 0.06, 0):  # short: a job that has already ended is not there either
        with contextlib.suppress(ProcessLookupError):
            os.setpriority(os.PRIO_PGRP, group, nice)
            if os.getpriority(os.PRIO_PROCESS, group) >= nice:
                return
        time.sleep(pause)


def lower_priority(group: int, nice: int, proc: Path = Path("/proc")) -> None:
    """Give a job's process group a lower priority. Best effort, never raises."""
    if not nice:
        return
    with contextlib.suppress(OSError, AttributeError):
        if nice > os.getpriority(os.PRIO_PROCESS, 0):  # never above the worker's own
            _lower_group(group, nice)
    # With Linux's session autogroups, niceness inside a job's own session counts
    # only against that session: the group as a whole has to be lowered too.
    for attempt in range(30):  # several jobs may start at once
        try:
            with open(proc / str(group) / "autogroup", "r+") as handle:
                handle.write(str(nice))
            return
        except BlockingIOError:  # the kernel allows one change in a short while
            time.sleep(0.11 + 0.01 * (group % 7))  # so that two waiters drift apart
        except OSError:
            return


# --- output -----------------------------------------------------------------

class LogKeeper:
    """Copies a job's output from a pipe to its log: the first `limit` bytes as they
    come, and once the job has ended, the end of the rest."""

    def __init__(self, descriptor: int, path: Path, limit_mb: int):
        self.descriptor, self.path, self.limit = descriptor, path, limit_mb << 20
        self.limit_mb = limit_mb
        self.tail = bytearray()
        self.over = 0  # bytes past the limit
        self.ended = threading.Event()
        self.deadline = None
        try:
            self.log = open(path, "ab", buffering=0)
        except BaseException:
            os.close(descriptor)  # the caller could not close it: it never got the keeper
            raise
        self.written = self.log.tell()
        self.thread = threading.Thread(target=self._copy, daemon=True)
        self.thread.start()

    def _copy(self) -> None:
        with selectors.DefaultSelector() as selector:
            selector.register(self.descriptor, selectors.EVENT_READ)
            while True:
                if not selector.select(0.1):
                    if self.ended.is_set():
                        return  # quiet, and nobody is left who should be writing
                    continue
                data = os.read(self.descriptor, CHUNK)
                if not data:
                    return
                self._keep(data)
                if self.ended.is_set() and time.monotonic() > self.deadline:
                    return  # something that got away is still writing

    def _write(self, data: bytes) -> None:
        with contextlib.suppress(OSError):  # a full disk must not stall the job
            view = memoryview(data)
            while view:
                view = view[self.log.write(view):]

    def _keep(self, data: bytes) -> None:
        room = max(0, self.limit - self.written)
        if room:
            self._write(data[:room])
            self.written += len(data[:room])
        rest = data[room:]
        if not rest:
            return
        if not self.over:
            self._write(f"\nrunthere: the worker's owner keeps {self.limit_mb} MB of a job's "
                        "output; the rest is left out, but for its end once the job is "
                        "over\n".encode())
        self.over += len(rest)
        self.tail += rest
        del self.tail[:-TAIL_BYTES]

    def finish(self) -> None:
        """Take what is left, after the job's processes have ended."""
        self.deadline = time.monotonic() + DRAIN_SECONDS
        self.ended.set()
        self.thread.join(DRAIN_SECONDS + 5)
        if self.over:
            left_out = self.over - len(self.tail)
            if left_out:
                self._write(f"runthere: [{left_out} bytes left out]\n".encode())
            self._write(bytes(self.tail))
        self.log.close()
        os.close(self.descriptor)


# --- disk and power ---------------------------------------------------------

SCAN_CHECK_ENTRIES = 1000  # how many entries `folder_bytes` looks at between two asks to stop


def folder_bytes(top: Path, seen_limit: int = 10 ** 7, stop=lambda: False) -> int:
    """The disk space the files under `top` take. Links are not followed. If `stop()`
    becomes true, the scan ends at once and the total so far (too small) is returned."""
    total, pending, linked, until_check = 0, [str(top)], set(), SCAN_CHECK_ENTRIES
    while pending and seen_limit:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen_limit -= 1
                    until_check -= 1
                    if not until_check:
                        until_check = SCAN_CHECK_ENTRIES
                        if stop():
                            return total
                    with contextlib.suppress(OSError):
                        info = entry.stat(follow_symlinks=False)
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        elif info.st_nlink > 1:
                            if (info.st_dev, info.st_ino) in linked:
                                continue
                            linked.add((info.st_dev, info.st_ino))
                        blocks = getattr(info, "st_blocks", None)
                        total += info.st_size if blocks is None else blocks * 512
        except OSError:
            continue
    return total


def free_bytes(folder: Path) -> int | None:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


class Power:
    """Whether this computer runs on battery, read at most every few seconds."""

    def __init__(self, read=None):
        self.read = read or (lambda: system.power().get("source"))
        self.lock = threading.Lock()
        self.until, self.value = 0.0, False

    def on_battery(self) -> bool:
        with self.lock:
            if time.monotonic() >= self.until:
                try:
                    self.value = self.read() == "battery"
                except Exception:  # not knowing is no reason to refuse work
                    self.value = False
                self.until = time.monotonic() + BATTERY_SECONDS
            return self.value
