"""Finding everything a job started, not only what stayed in its process group.

A job starts its own session, so whatever it runs belongs to that session even from
another process group (GNU `timeout` makes one). On Linux, a process that left the
session still carries the job's RUNTHERE_JOB_ID in its environment.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

PROC = Path("/proc")
LINUX = os.path.isdir("/proc/self")
KILL_SECONDS = 2  # a process stuck in the kernel must not hold up the queue for ever


def _stat(pid: int) -> list[bytes] | None:
    """The fields of /proc/PID/stat that follow the name: state, ppid, pgrp, session..."""
    try:
        return (PROC / str(pid) / "stat").read_bytes().rpartition(b")")[2].split()
    except OSError:
        return None


def _ps(*arguments: str) -> str:
    try:
        return subprocess.run(["/bin/ps", *arguments], capture_output=True, text=True,
                              env={"LC_ALL": "C"}, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _live() -> list[tuple[int, int]]:
    """`(pid, session)` of every process that has not ended yet."""
    found = []
    if LINUX:
        for name in os.listdir(PROC):
            fields = _stat(int(name)) if name.isdigit() else None
            if fields and fields[0] not in (b"Z", b"X"):
                found.append((int(name), int(fields[3])))
        return found
    for line in _ps("-A", "-o", "pid=,stat=").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and not parts[1].startswith("Z"):
            try:
                found.append((int(parts[0]), os.getsid(int(parts[0]))))
            except OSError:
                continue
    return found


def started(pid: int) -> str | None:
    """When a process started: with its number, this tells it from a later one."""
    if LINUX:
        fields = _stat(pid)
        try:
            boot = (PROC / "sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            return None
        return f"{boot}:{int(fields[19])}" if fields else None
    return _ps("-o", "lstart=", "-p", str(pid)).strip() or None


def marked(pid: int, marker: bytes) -> bool:
    """Whether `marker` is in the environment the process was started with (Linux)."""
    try:
        return marker in (PROC / str(pid) / "environ").read_bytes().split(b"\0")
    except OSError:  # another user's process, or no /proc
        return False


def of_job(job_id: str, session: int | None) -> list[int]:
    """The live processes of a job. `session` is its first process, if still known."""
    marker = f"RUNTHERE_JOB_ID={job_id}".encode()
    return [pid for pid, sid in _live()
            if pid != os.getpid() and (sid == session or marked(pid, marker))]


def send(pids: list[int], signum: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, signum)
        except (ProcessLookupError, PermissionError):
            pass


def kill_job(job_id: str, session: int | None) -> None:
    """SIGKILL a job's processes until none is left, including ones forked meanwhile."""
    deadline = time.monotonic() + KILL_SECONDS
    if session is not None:
        try:
            os.killpg(session, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    while True:
        pids = of_job(job_id, session)
        if not pids or time.monotonic() >= deadline:
            return
        send(pids, signal.SIGKILL)
        time.sleep(0.02)
