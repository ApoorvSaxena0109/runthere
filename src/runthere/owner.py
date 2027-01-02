"""The owner's view and controls: `runthere worker status|pause|resume|cancel|stop|log`.
`clean` and `reset`, which delete files, are in cleanup.py.

Everything here reads and writes files under the worker's state folder. There is no
network endpoint and no token: whoever may read and write those files is the owner.
Without --docker that includes every job, so none of this contains a hostile job.

The commands talk to a running server through flag files in `server/control/`, which
the server looks at from its accept loop (`apply_flags`) and before it starts a job
(`wait_until_resumed`). Nothing is ever signalled by process number.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import math
import os
import re
import select
import shlex
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

from . import RunthereError, __version__, access, portable, processes, store, system

if os.name != "nt":  # the worker needs Linux or macOS, but tests run one on Windows
    import fcntl

# Not on Windows, where the worker is not supported.
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
NONBLOCK = getattr(os, "O_NONBLOCK", 0)

JOB_ID = re.compile(r"[0-9a-f]{12}")
# The same set as jobs.FINISHED, which cannot be imported: jobs.py imports this module.
FINISHED = frozenset({"succeeded", "failed", "cancelled", "timeout", "lost"})
PAUSED_MESSAGE = "the owner of this machine has paused it"

LOG_BYTES = 1 << 20  # events.log is moved to events.log.1 beyond this
LOG_FIELDS = ("job", "token", "label", "project", "command", "state", "exit_code", "seconds",
              "address", "bind", "port", "pid", "now", "by", "reason")
CANCEL_WAIT = 15.0
STOP_WAIT = 30.0
DISK_SECONDS = 10.0  # a job may leave millions of files; status must still answer
MAX_DEPTH = 128  # one descriptor per level; macOS allows 256 by default
RECORD_BYTES = 8 << 20
SERVICE_REMOVE = "runthere service remove"


# --- text from strangers ----------------------------------------------------

# Only the machinery of a sequence is removed, never the words around it: a command
# must not be able to hide part of itself from the owner inside an escape sequence.
_CSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]{0,32}[@-~]")
_OSC = re.compile(r"(?:\x1b\]|\x9d)(?:[0-9]{1,4};?)?")
_ESC = re.compile(r"\x1b(?:[()][0-~]|[78=>cDEHMPX^_\\])")
_SPACES = re.compile(r" {3,}")


def clean(value, limit: int = 200) -> str:
    """Text from a client or a job, safe to print on one line of a terminal."""
    if value is None:
        return ""
    text = str(value)
    cut = len(text) > limit * 8
    text = text[:limit * 8]
    for pattern in (_CSI, _OSC, _ESC):
        text = pattern.sub("", text)
    text = text.replace("\r\n", "\n").replace("\n", "\\n").replace("\r", "\\r").replace("\t", " ")
    # Controls, format characters (which include the bidirectional overrides),
    # surrogates, unassigned code points and the two Unicode line breaks.
    text = "".join(ch for ch in text
                   if unicodedata.category(ch)[0] != "C"
                   and unicodedata.category(ch) not in ("Zl", "Zp"))
    text = _SPACES.sub("  ", text)
    if len(text) > limit or cut:
        text = text[:max(0, limit - 3)] + "..."
    return text


_SECRET = "KEY|TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE"
_REDACTIONS = (
    (re.compile(r"\brt_[A-Za-z0-9_-]{8,}"), "rt_***"),
    (re.compile(r"(authorization\s*:\s*)(?:(?:bearer|basic|token)\s+)?[^\s\"']+", re.I), r"\1***"),
    (re.compile(r"\b(bearer\s+)[^\s\"'*]+", re.I), r"\1***"),
    (re.compile(r"(://)[^/\s@\"']+@"), r"\1***@"),
    (re.compile(r"((?:%s)[\w.-]{0,40}[\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s\"'&;|,]+)"
                % _SECRET, re.I), r"\1***"),
)
_SECRET_FLAG = re.compile(r"--?[\w-]{0,40}(?:%s)[\w-]{0,40}" % _SECRET, re.I)


def redact(text: str) -> str:
    """Blank what looks like a secret. A best effort: it cannot know every shape."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def command_text(command, limit: int = 500, hide: bool = False) -> str:
    """A job's command as one clean, quoted line."""
    if not isinstance(command, (list, tuple)):
        command = [command]
    parts = [clean(part, limit) for part in command[:limit]]
    if hide:
        follows_flag = False
        for index, part in enumerate(parts):
            parts[index] = "***" if follows_flag else redact(part)
            follows_flag = bool(_SECRET_FLAG.fullmatch(part))
    text = shlex.join(parts)
    return text if len(text) <= limit else text[:limit - 3] + "..."


# --- files ------------------------------------------------------------------

def _load(path: Path, limit: int = 1 << 20):
    """`(data, problem)`. Both are None if there is no file. Never blocks or raises."""
    try:
        descriptor = os.open(path, os.O_RDONLY | NONBLOCK | NOFOLLOW)
    except FileNotFoundError:
        return None, None
    except OSError:
        return None, "cannot be read"
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None, "is not a regular file"
        with open(descriptor, "rb", closefd=False) as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            return None, "is too large to read"
        return json.loads(data), None
    except (OSError, ValueError, RecursionError):
        return None, "is damaged"
    finally:
        os.close(descriptor)


def _object(path: Path, notes: list, limit: int = 1 << 20) -> dict | None:
    data, problem = _load(path, limit)
    if problem is None and data is not None and not isinstance(data, dict):
        problem = "is damaged"
    if problem:
        notes.append(f"skipped {path.name}: it {problem}")
        return None
    return data


def _number(value) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def disk_usage(top: Path, deadline: float, seen: set | None = None) -> tuple[int, bool]:
    """Bytes on disk below `top`, and whether everything was counted.

    Job folders are hostile, so links are counted as links and never followed: each
    folder is opened relative to its parent with O_NOFOLLOW.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW | NONBLOCK
    total, complete = 0, True
    seen = set() if seen is None else seen

    def listing(descriptor: int) -> list:
        nonlocal total, complete
        folders = []
        try:
            with os.scandir(descriptor) as entries:
                for entry in entries:
                    if time.monotonic() > deadline:
                        complete = False
                        break
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
                        if (info.st_dev, info.st_ino) in seen:
                            continue
                        seen.add((info.st_dev, info.st_ino))
                    total += info.st_blocks * 512
                    if stat.S_ISDIR(info.st_mode):
                        folders.append(entry.name)
        except OSError:
            complete = False
        return folders

    try:
        root = os.open(top, flags)
    except FileNotFoundError:
        return 0, True
    except OSError:
        return 0, False
    stack = [(root, listing(root))]
    while stack:
        descriptor, folders = stack[-1]
        if not folders or time.monotonic() > deadline:
            complete = complete and not folders
            os.close(descriptor)
            stack.pop()
            continue
        name = folders.pop()
        if len(stack) >= MAX_DEPTH:
            complete = False
            continue
        try:
            child = os.open(name, flags, dir_fd=descriptor)
        except OSError:
            complete = False
            continue
        stack.append((child, listing(child)))
    return total, complete


def disk_by_token(directory: Path, tokens: list[dict], deadline: float,
                  notes: list) -> None:
    """Add per-token disk estimates without counting a shared store twice."""
    rows = {token["id"]: token for token in tokens}
    totals = {token_id: {"jobs": 0, "cache": 0, "blobs": 0} for token_id in rows}
    stores: dict[str, str] = {}
    token_entries = _object(directory / "tokens.json", notes, RECORD_BYTES) or {}
    if not isinstance(token_entries, dict):
        token_entries = {}
    for token_id in rows:
        entry = token_entries.get(token_id)
        name = entry.get("store") if isinstance(entry, dict) else None
        stores.setdefault(name if isinstance(name, str) and name else token_id, token_id)

    seen: set = set()
    unassigned = False

    def add(folder: Path, kind: str, token_id: str | None) -> None:
        amount, complete = disk_usage(folder, deadline, seen)
        if token_id in totals:
            totals[token_id][kind] += amount
        if not complete:
            notes.append(f"per-token {kind} sizes are minimums: not everything could be counted")

    jobs = directory / "jobs"
    try:
        with os.scandir(jobs) as entries:
            for entry in entries:
                if time.monotonic() > deadline:
                    notes.append("per-token job sizes are minimums: not everything could be counted")
                    break
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISDIR(info.st_mode):
                    continue
                folder = jobs / entry.name
                record = _object(folder / "job.json", notes, RECORD_BYTES)
                token_id = record.get("token_id") if isinstance(record, dict) else None
                if isinstance(token_id, str) and token_id in rows:
                    add(folder, "jobs", token_id)
                else:
                    unassigned = True
                    add(folder, "jobs", None)
    except FileNotFoundError:
        pass
    except OSError:
        notes.append("per-token job sizes are minimums: not everything could be counted")

    for kind, root_name in (("cache", "cache"), ("blobs", "blobs"), ("jobs", "workspaces")):
        root = directory / root_name
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if time.monotonic() > deadline:
                        notes.append(f"per-token {kind} sizes are minimums: not everything could be counted")
                        break
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        token_id = stores.get(entry.name)
                        if token_id is None:
                            unassigned = True
                        add(root / entry.name, kind, token_id)
        except FileNotFoundError:
            pass
        except OSError:
            notes.append(f"per-token {kind} sizes are minimums: not everything could be counted")

    if unassigned:
        notes.append("per-token disk sizes are minimums: some files belong to an expired or unknown token")
    for token in tokens:
        token["disk"] = totals[token["id"]]


def service_file(platform: str | None = None) -> Path | None:
    """The installed background service of the worker, if there is one.

    Keep in step with `service.py`: these are the paths it writes.
    """
    platform = platform or sys.platform
    user_home = Path(os.environ.get("HOME") or Path.home())
    if platform == "darwin":
        paths = [user_home / "Library" / "LaunchAgents" / "runthere.worker.plist"]
    else:
        # The service manager's XDG_CONFIG_HOME need not be this shell's, so look in both.
        config = os.environ.get("XDG_CONFIG_HOME", "")
        bases = [Path(config)] if os.path.isabs(config) else []
        paths = [base / "systemd" / "user" / "runthere.service"
                 for base in [*bases, user_home / ".config"]]
    return next((path for path in paths if path.is_file()), None)


def lingering() -> bool:
    """Whether this user's services run without a login (`loginctl enable-linger`, which
    `service install --boot` turns on). A new login then starts nothing that was stopped."""
    program = sys.platform != "darwin" and portable.find_program("loginctl")
    if not program:
        return False
    try:
        done = subprocess.run([program, "show-user", "-p", "Linger", str(os.geteuid())],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return "Linger=yes" in done.stdout.split()


# --- the worker's state -----------------------------------------------------

def _pairing_options(found) -> dict | None:
    """The pairing options `serve` was started with, each only if it is a sound value."""
    if not isinstance(found, dict):
        return None
    kept = {}
    for name in ("code_ttl", "token_days", "max_days"):
        value = _number(found.get(name))
        if value is not None and value >= 0:
            kept[name] = value
    if isinstance(found.get("renew"), bool):
        kept["renew"] = found["renew"]
    return kept or None


class Control:
    """The owner's flags, the event log and what can be said about the worker."""

    def __init__(self, server_dir: Path):
        self.directory = Path(server_dir)
        self.flags = self.directory / "control"
        self.pause_path = self.flags / "paused"
        self.clean_pause_path = self.flags / "paused-for-cleaning"
        self.stop_path = self.flags / "stop"
        self.cleaned_path = self.flags / "cleaned"
        self.cancel_path = self.flags / "cancel"
        self.approve_path = self.flags / "approve"
        self.active_jobs_path = self.flags / "active-jobs"
        self.running_path = self.directory / "running.json"
        self.lock_path = self.directory / "serve.lock"
        self.log_path = self.directory / "events.log"

    def _write(self, path: Path, data: dict) -> None:
        store.private_dir(self.directory)
        if path.parent != self.directory:
            store.private_dir(self.flags)
            store.private_dir(path.parent)
        store.write_json(path, data)

    def _remove(self, path: Path) -> bool:
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    # Flags. That a flag file exists is what counts: a damaged one still pauses.

    def _read_pause(self, path: Path) -> dict | None:
        if not os.path.lexists(path):
            return None
        data, _ = _load(path)
        since = _number(data.get("since")) if isinstance(data, dict) else None
        until = _number(data.get("until")) if isinstance(data, dict) else None
        if since is None or until is None or until <= since:
            return {"since": since}
        if until <= time.time():
            return None
        return {"since": since, "until": until}

    def paused(self) -> dict | None:
        return self._read_pause(self.pause_path) or self._read_pause(self.clean_pause_path)

    def pause(self, seconds: int | None = None) -> dict:
        previous = self._read_pause(self.pause_path)
        if previous is not None and seconds is None and "until" not in previous and not self._legacy_clean_pause():
            return previous
        now = time.time()
        pause = {"since": now}
        if seconds is not None:
            pause["until"] = now + seconds
        self._write(self.pause_path, pause)
        return pause

    def _legacy_clean_pause(self) -> bool:
        data, _ = _load(self.pause_path)
        return isinstance(data, dict) and data.get("by") == "clean"

    def pause_for_cleaning(self) -> bool:
        """Keep the worker paused during clean even if the owner set an expiring pause."""
        self._write(self.clean_pause_path, {"since": time.time()})
        return True

    def resume_after_cleaning(self) -> None:
        self._remove(self.clean_pause_path)
        if self._legacy_clean_pause():
            self._remove(self.pause_path)

    def note_cleaned(self, uploads: dict) -> None:
        """Tell a running server that files it keeps count of were deleted."""
        self._write(self.cleaned_path, {"uploads": uploads})

    def take_cleaned(self) -> dict | None:
        """What `clean` said it deleted from the uploads, or None if it did not run."""
        if not os.path.lexists(self.cleaned_path):
            return None
        data, _ = _load(self.cleaned_path)
        self._remove(self.cleaned_path)
        uploads = data.get("uploads") if isinstance(data, dict) else None
        return {str(name): size for name, size in uploads.items()
                if type(size) is int} if isinstance(uploads, dict) else {}

    def resume(self) -> bool:
        owner_paused = self._read_pause(self.pause_path) is not None
        removed = self._remove(self.pause_path)
        return removed if owner_paused else self._remove(self.clean_pause_path)

    def request_cancel(self, job_id: str) -> None:
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            raise RunthereError(f"{clean(job_id, 40)!r} is not a job ID "
                                "(`runthere worker status` lists running jobs)")
        self._write(self.cancel_path / job_id, {"requested": time.time()})

    def cancel_requests(self) -> list[str]:
        try:
            names = os.listdir(self.cancel_path)
        except OSError:
            return []
        return sorted(name for name in names if JOB_ID.fullmatch(name))

    def take_cancel_requests(self) -> list[str]:
        taken = []
        for job_id in self.cancel_requests():
            try:
                self._remove(self.cancel_path / job_id)
            except OSError:
                continue  # left there, so not acted on twice for ever
            taken.append(job_id)
        return taken

    def request_approval(self, job_id: str) -> None:
        self._write(self.approve_path / job_id, {"requested": time.time()})

    def take_approvals(self) -> list[str]:
        try:
            names = sorted(name for name in os.listdir(self.approve_path) if JOB_ID.fullmatch(name))
        except OSError:
            return []
        for name in names:
            self._remove(self.approve_path / name)
        return names

    def active_jobs(self) -> set[str] | None:
        """Job IDs the current server still owns, including uploads in progress. None if
        that cannot be told: the server that runs may be an older one that keeps no
        markers, as after an upgrade without a restart, or it is still starting."""
        stamp = _load(self.active_jobs_path / "server")[0]
        running = self.running_info()
        if not (running and isinstance(stamp, dict) and stamp.get("pid") == running["pid"]):
            return None
        try:
            return {name for name in os.listdir(self.active_jobs_path) if JOB_ID.fullmatch(name)}
        except OSError:
            return None

    def clear_active_jobs(self) -> None:
        """Discard markers left by the server that held the lock before this one, and
        note which process writes them from now on."""
        with contextlib.suppress(OSError):
            for name in os.listdir(self.active_jobs_path):
                if JOB_ID.fullmatch(name):
                    with contextlib.suppress(OSError):
                        (self.active_jobs_path / name).unlink()
        with contextlib.suppress(OSError):  # without it, `clean` leaves damaged records
            self._write(self.active_jobs_path / "server", {"pid": os.getpid()})

    def mark_job_active(self, job_id: str, active: bool) -> None:
        """Keep a per-job marker so cleanup can distinguish a live job from a bad record."""
        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
            return
        path = self.active_jobs_path / job_id
        if active:
            store.private_dir(self.active_jobs_path)
            store.write_json(path, {"active": True})
        else:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    def request_stop(self) -> None:
        self._write(self.stop_path, {"requested": time.time()})

    def stop_requested(self) -> bool:
        return os.path.lexists(self.stop_path)

    def clear_stop(self) -> None:
        self._remove(self.stop_path)

    # Whether a server is running.

    def mark_running(self, bind: str, port: int, limits: str = "",
                     pairing: dict | None = None) -> None:
        self._write(self.running_path, {"pid": os.getpid(), "started": time.time(), "bind": bind,
                                        "port": port, "version": __version__, "limits": limits,
                                        "pairing": pairing})

    def clear_running(self) -> None:
        with contextlib.suppress(OSError):
            self.running_path.unlink()

    def running_info(self, notes: list | None = None) -> dict | None:
        data = _object(self.running_path, [] if notes is None else notes)
        if data is None:
            return None
        return {"pid": data.get("pid") if type(data.get("pid")) is int else None,
                "started": _number(data.get("started")),
                "bind": clean(data.get("bind"), 64),
                "port": data.get("port") if type(data.get("port")) is int else None,
                "version": clean(data.get("version"), 32),
                "limits": clean(data.get("limits"), 300),
                "pairing": _pairing_options(data.get("pairing"))}

    def is_serving(self) -> bool:
        """Whether `serve` holds its lock. A process number proves nothing.

        The probe asks for a shared lock, so that two probes never see each other.
        """
        try:
            descriptor = os.open(self.lock_path, os.O_RDONLY | NONBLOCK)
        except OSError:
            return False
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        finally:
            os.close(descriptor)
        return False

    # The event log.

    def log(self, event: str, **fields) -> None:
        """Append one line. Only the named fields are kept, and nothing is ever raised."""
        with contextlib.suppress(Exception):
            record = {"time": round(time.time(), 3), "event": clean(event, 32)}
            for name in LOG_FIELDS:
                value = fields.get(name)
                if value is None:
                    continue
                if name == "command":
                    record[name] = command_text(value, 300, hide=True)
                elif isinstance(value, (bool, int, float)):
                    record[name] = value
                else:
                    record[name] = redact(clean(value, 300))
            self._append((json.dumps(record) + "\n").encode())

    def _append(self, line: bytes) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_CREAT | NOFOLLOW | NONBLOCK
        guard = os.open(self.directory / "events.lock", os.O_WRONLY | flags, 0o600)
        with open(guard, "wb") as guard_file:
            # Never wait for long: the server logs from the thread that accepts.
            held = False
            for _ in range(20):
                try:
                    portable.lock(guard_file, blocking=False)
                    held = True
                    break
                except BlockingIOError:
                    time.sleep(0.005)
            if held:
                with contextlib.suppress(OSError):
                    if os.lstat(self.log_path).st_size + len(line) > LOG_BYTES:
                        # Three older generations, so that a burst of lines does not push
                        # the history out at once.
                        for older in (2, 1):
                            with contextlib.suppress(FileNotFoundError):
                                os.replace(self.log_path.with_name(f"events.log.{older}"),
                                           self.log_path.with_name(f"events.log.{older + 1}"))
                        os.replace(self.log_path, self.log_path.with_name("events.log.1"))
            descriptor = os.open(self.log_path, os.O_RDWR | os.O_APPEND | flags, 0o600)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode):
                    return
                os.fchmod(descriptor, 0o600)
                if info.st_size and os.pread(descriptor, 1, info.st_size - 1) != b"\n":
                    line = b"\n" + line  # do not run into a line that was cut off
                os.write(descriptor, line)
            finally:
                os.close(descriptor)

    def read_log(self, tail: int) -> tuple[list[dict], int]:
        """The last `tail` events, oldest first, and how many damaged lines were skipped."""
        lines: list = []
        for path in (*(self.log_path.with_name(f"events.log.{n}") for n in (3, 2, 1)), self.log_path):
            try:
                descriptor = os.open(path, os.O_RDONLY | NONBLOCK | NOFOLLOW)
            except OSError:
                continue
            with contextlib.suppress(OSError):
                if stat.S_ISREG(os.fstat(descriptor).st_mode):
                    with open(descriptor, "rb", closefd=False) as handle:
                        size = os.fstat(descriptor).st_size
                        handle.seek(max(0, size - 2 * LOG_BYTES))
                        lines += handle.read(2 * LOG_BYTES).splitlines()
            os.close(descriptor)
        entries, skipped = [], 0
        for line in lines:
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict) or "event" not in entry:
                    raise ValueError
            except (ValueError, RecursionError):
                skipped += bool(line.strip())
                continue
            entries.append(entry)
        return entries[-tail:] if tail > 0 else [], skipped

    # What is there.

    def pairing(self, notes: list | None = None) -> dict | None:
        """The pairing code that is waiting, if any: when it ends, never what it is."""
        data = _object(self.directory / "pairing.json", [] if notes is None else notes)
        if not data or (_number(data.get("expires")) or 0) <= time.time():
            return None
        left = data.get("attempts_left")
        return {"expires": data["expires"], "attempts_left": left if type(left) is int else None}

    def job_records(self, notes: list | None = None,
                    damaged: set[str] | None = None) -> dict[str, dict]:
        notes = [] if notes is None else notes
        found = {}
        try:
            names = os.listdir(self.directory / "jobs")
        except FileNotFoundError:
            return found
        except OSError:
            notes.append("the jobs folder cannot be read")
            return found
        for name in names:
            if not JOB_ID.fullmatch(name):
                continue
            data, problem = _load(self.directory / "jobs" / name / "job.json", RECORD_BYTES)
            if data is None and problem is None:
                continue  # being created or removed right now
            if not (isinstance(data, dict) and isinstance(data.get("state"), str)):
                notes.append(f"skipped the record of job {name}: it {problem or 'is damaged'}")
                if damaged is not None:
                    damaged.add(name)
                continue
            found[name] = data
        return found

    def finished_jobs(self) -> dict[str, dict]:
        """The latest finished event for each job, including a result not saved to job.json."""
        entries, _ = self.read_log(100_000)
        found = {}
        for entry in entries:
            job_id = entry.get("job")
            state = entry.get("state")
            if (entry.get("event") == "finished" and isinstance(job_id, str)
                    and isinstance(state, str) and state in FINISHED):
                found[job_id] = entry
        return found

    def unfinished(self, notes: list | None = None) -> dict[str, dict]:
        records = self.job_records(notes)
        return {job_id: record for job_id, record in
                sorted(records.items(), key=lambda item: _number(item[1].get("created")) or 0)
                if record["state"] not in FINISHED}

    def tokens(self, notes: list) -> list[dict]:
        data = _object(self.directory / "tokens.json", notes, RECORD_BYTES) or {}
        now, found = time.time(), []
        others = access.same_client(data)
        for token_id, entry in data.items():
            if not isinstance(entry, dict):
                notes.append(f"skipped a damaged token entry: {clean(token_id, 16)}")
                continue
            expires = _number(entry.get("expires"))
            hard = _number(entry.get("hard_expires"))
            item = {"id": clean(token_id, 16), "label": clean(entry.get("label"), 64),
                    "created": _number(entry.get("created")), "expires": expires,
                    "expired": expires is not None and expires <= now,
                    "same_client": [clean(other, 16) for other in others.get(token_id, [])]}
            if entry.get("window") and hard is not None and expires is not None and hard > expires:
                item["renews_until"] = hard
            if _number(entry.get("last_used")) is not None:
                item["last_used"] = entry["last_used"]
            if entry.get("last_from"):
                item["last_from"] = clean(entry["last_from"], 64)
            found.append(item)
        return sorted(found, key=lambda item: item["created"] or 0)

    def report(self) -> dict:
        notes: list = []
        serving = self.is_serving()
        now = time.time()
        pairing = self.pairing(notes)
        tokens = self.tokens(notes)
        labels = {token["id"]: token["label"] for token in tokens}
        requested = set(self.cancel_requests())
        jobs = []
        for job_id, record in self.unfinished(notes).items():
            token_id = clean(record.get("token_id"), 16)
            created, began = _number(record.get("created")), _number(record.get("started"))
            since = began if record["state"] == "running" and began else created
            job = {
                "id": job_id, "state": clean(record["state"], 16), "token": token_id,
                "label": labels.get(token_id), "project": clean(record.get("project"), 64),
                "created": created, "started": began,
                "age": None if since is None else max(0, round(now - since)),
                "command": command_text(record.get("command", []), 500),
                "cancelling": serving and job_id in requested,
            }
            if waits_for_approval(record):
                job["waits_for"] = "approval"
            if not serving:
                job["alive_pids"] = leftovers(job_id, record)
            jobs.append(job)
        if jobs and not serving:
            notes.append("nothing is serving: these jobs are left over from a worker that stopped "
                         "or crashed, and are marked lost when `runthere serve` next starts")
        disk, deadline = {}, time.monotonic() + DISK_SECONDS
        for name in ("jobs", "workspaces", "cache", "blobs"):
            disk[name], complete = disk_usage(self.directory / name, deadline)
            if not complete:
                notes.append(f"the size of {name} is a minimum: not everything could be counted")
        disk["jobs"] += disk.pop("workspaces")  # a running job's files may be there
        disk_by_token(self.directory, tokens, deadline, notes)
        server = self.running_info(notes) if serving else None
        if server and server["version"] and server["version"] != __version__:
            notes.append(f"the worker runs version {server['version']} but this command is "
                         f"version {__version__}; restart the worker to use the installed version")
        notes[:] = dict.fromkeys(notes)  # one folder after another says the same
        service = service_file()
        return {
            "state_dir": str(self.directory), "serving": serving,
            "server": server,
            "stopping": serving and self.stop_requested(),
            "paused": self.paused(), "pairing": pairing, "tokens": tokens, "jobs": jobs,
            "disk": disk, "service": None if service is None else str(service),
            "lingering": service is not None and lingering(),
            "notes": notes,
        }


def leftovers(job_id: str, record: dict) -> list[int]:
    """The processes of a job that are still alive. Only looks; `serve` does the stopping."""
    if record.get("state") != "running":
        return []
    try:
        pid = record.get("pid")
        same = type(pid) is int and pid > 1 and record.get("born") is not None
        session = pid if same and processes.started(pid) == record["born"] else None
        return sorted(processes.of_job(job_id, session))
    except (OSError, ValueError, IndexError):
        return []


# --- text -------------------------------------------------------------------

def when(timestamp, seconds: bool = False) -> str:
    if _number(timestamp) is None:
        return "-"
    try:
        moment = datetime.datetime.fromtimestamp(timestamp)
    except (OverflowError, ValueError, OSError):
        return "-"
    return moment.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")


def duration(seconds) -> str:
    if _number(seconds) is None:
        return "-"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"
    return f"{seconds // 86400}d{seconds % 86400 // 3600}h"


def size(count: int) -> str:
    for unit, step in (("GB", 30), ("MB", 20), ("KB", 10)):
        if count >= 1 << step:
            return f"{count / (1 << step):.1f} {unit}"
    return f"{count} B"


def render(report: dict) -> str:
    lines = []
    server = report["server"]
    if not report["serving"]:
        serving = "no"
    elif server:
        since = server["started"]
        age = f" ({duration(time.time() - since)})" if since else ""
        serving = (f"yes: PID {server['pid']}, since {when(since)}{age}, "
                   f"listening on {server['bind']} port {server['port']}")
        if server.get("version"):
            serving += f", version {server['version']}"
    else:
        serving = "yes (no details recorded)"
    if report["stopping"]:
        serving += "; stopping"
    lines.append(f"Serving   {serving}")
    if server and server.get("limits"):
        lines.append(f"Limits    {server['limits']}")
    paused = report["paused"]
    if paused is None:
        lines.append("Paused    no")
    else:
        until = paused.get("until")
        end = f"automatically resumes at {when(until, seconds=True)}" if until is not None else "runthere worker resume"
        lines.append(f"Paused    YES, since {when(paused['since'])} ({end})")
    pairing = report["pairing"]
    lines.append("Pairing   " + ("no code is open" if pairing is None else
                                 f"a code is OPEN until {when(pairing['expires'])}"))
    if report.get("wake"):
        lines.append(f"Wake      {', '.join(clean(mac, 17) for mac in report['wake'])} "
                     "(network cards; `runthere wake` on a computer on this network uses them)")
    if report["service"]:
        when_back = "boot" if report.get("lingering") else "login"
        lines.append(f"Service   installed; it starts again at {when_back} "
                     f"(remove: {SERVICE_REMOVE})")

    tokens = report["tokens"]
    lines += ["", f"Tokens that were issued: {len(tokens)}"]
    if tokens:
        lines.append(f"  {'ID':<10}{'CREATED':<18}{'EXPIRES':<18}{'JOBS':>10}{'CACHE':>10}"
                     f"{'UPLOADS':>10}  LABEL")
    for token in tokens:
        expires = "never" if token["expires"] is None else (
            "expired" if token["expired"] else when(token["expires"]))
        used = ""
        if "last_used" in token or "last_from" in token:
            used = f"  (last used {when(token.get('last_used'))}" + (
                f" from {token['last_from']}" if token.get("last_from") else "") + ")"
        if "renews_until" in token and not token["expired"]:
            used += f"  (use renews it, up to {when(token['renews_until'])})"
        if token.get("same_client"):
            used += f"  (same computer as {', '.join(token['same_client'])})"
        disk = token.get("disk", {})
        lines.append(f"  {token['id']:<10}{when(token['created']):<18}{expires:<18}"
                     f"{size(disk.get('jobs', 0)):>10}{size(disk.get('cache', 0)):>10}"
                     f"{size(disk.get('blobs', 0)):>10}  {token['label']}{used}")

    jobs = report["jobs"]
    running = sum(job["state"] == "running" for job in jobs)
    queued = sum(job["state"] == "queued" for job in jobs)
    other = len(jobs) - running - queued
    lines += ["", f"Jobs: {running} running, {queued} queued"
                  + (f", {other} being received" if other else "")]
    asking = sum(job.get("waits_for") == "approval" for job in jobs)
    if asking and report["serving"]:
        lines.append(f"  {_count(asking)} {'waits' if asking == 1 else 'wait'} for your approval: "
                     "runthere worker approve")
    if jobs:
        lines.append(f"  {'ID':<14}{'STATE':<11}{'AGE':<8}TOKEN (LABEL)")
    for job in jobs:
        state = "cancelling" if job["cancelling"] else job["state"]
        label = f" ({clean(job['label'], 40)})" if job["label"] else ""
        lines.append(f"  {job['id']:<14}{state:<11}{duration(job['age']):<8}{job['token']}{label}")
        project = f"[{job['project']}] " if job["project"] else ""
        command = job["command"] if len(job["command"]) <= 100 else job["command"][:97] + "..."
        lines.append(f"      {project}{command}")
        if job.get("alive_pids"):
            lines.append("      still running without a worker: PID "
                         + ", ".join(map(str, job["alive_pids"][:20])))

    disk = report["disk"]
    lines += ["", f"Disk      job files {size(disk['jobs'])}, cache {size(disk['cache'])}, "
                  f"stored uploads {size(disk['blobs'])}",
              f"State     {clean(report['state_dir'], 300)}"]
    if report["notes"]:
        lines.append("")
        lines += [f"Note: {clean(note, 300)}" for note in report["notes"]]
    return "\n".join(lines)


def render_log(entries: list[dict]) -> str:
    """The log may have been edited by a job, so it is cleaned again."""
    lines = []
    for entry in entries:
        fields = []
        for name in LOG_FIELDS:
            if name in entry:
                value = clean(entry[name], 300)
                if name == "label":
                    value = repr(value)
                fields.append(f"{name}={value}")
        lines.append(f"{when(entry.get('time'), seconds=True)}  "
                     f"{clean(entry.get('event'), 32):<9} {' '.join(fields)}")
    return "\n".join(lines)


# --- what the server calls --------------------------------------------------

def acquire_serve_lock(handle, attempts: int = 20) -> bool:
    """Take serve's lock. Retried, because a probe holds it for an instant."""
    for _ in range(attempts):
        try:
            portable.lock(handle, blocking=False)
            return True
        except BlockingIOError:
            time.sleep(0.05)
    return False


def wait_until_resumed(control: Control, closing, interval: float = 0.2) -> bool:
    """Hold a job that is about to start while the owner has paused the worker.

    False if the server is closing instead: the job must then not be started.
    """
    while control.paused() is not None:
        if closing():
            return False
        time.sleep(interval)
    return not closing()


def apply_flags(control: Control, server) -> None:
    """Act on the owner's requests. Cheap, and called from the server's accept loop."""
    try:
        for job_id in control.take_cancel_requests():
            with server.jobs.lock:
                job = server.jobs.jobs.get(job_id)
                if job and job["state"] not in FINISHED:
                    control.log("cancel", job=job_id, token=job.get("token_id"), by="owner")
                    server.jobs.cancel(job, by_owner=True)
        for job_id in control.take_approvals():  # after the cancels: a no outweighs a yes
            token_id = (server.jobs.jobs.get(job_id) or {}).get("token_id")
            with server.jobs.lock:  # so that the log has it before the start
                if server.jobs.approve(job_id):
                    control.log("approve", job=job_id, token=token_id, by="owner")
        uploads = control.take_cleaned()
        if uploads is not None:
            server.jobs.forget_deleted()
            # In a thread: an upload may hold a count, and this thread accepts connections.
            threading.Thread(target=server.blobs.discount, args=(uploads,), daemon=True).start()
        if control.stop_requested() and not getattr(server, "owner_stopping", False):
            server.owner_stopping = True
            control.log("stopping", by="owner")
            # shutdown() waits for serve_forever, which is what is running this.
            threading.Thread(target=server.shutdown, daemon=True).start()
    except Exception as exc:  # an owner's request must never take the server down
        control.log("error", reason=f"could not act on the owner's request: {exc}")


def _takes_no_more(stream) -> bool:
    """Whether a write would wait, as on a terminal stopped with Ctrl+S or a full pipe."""
    try:
        return not select.select([], [stream], [], 0)[1]
    except (OSError, ValueError):
        return False  # not something that can be asked


def _job_event(job: dict, message: str) -> None:
    # Not on stdout: a process that runs jobs may print a result there for another
    # program to read. A closed terminal must not prevent recording a state transition,
    # and the jobs lock is held here, so a stalled one loses the line instead.
    with contextlib.suppress(OSError, ValueError):
        if _takes_no_more(sys.stderr):
            return
        print(f"[{time.strftime('%H:%M:%S')}] job {job.get('id')} {message}",
              file=sys.stderr, flush=True)


def waits_for_approval(job: dict) -> bool:
    """A job that `serve --approve` took and its owner has not agreed to. Anything but a
    yes counts as waiting, so a damaged record does not run."""
    return ("approval" in job and job["approval"] != "given"
            and job.get("state") not in FINISHED)


def note_job_state(control: Control, job: dict, changes: dict) -> None:
    """Log the steps in a job's life as its record changes."""
    state = changes.get("state")
    try:
        control.mark_job_active(job.get("id"), changes.get("state", job.get("state"))
                                not in FINISHED)
    except OSError:
        pass  # this hint must never stop accepting or finishing a job
    if state == "queued":
        control.log("queued", job=job.get("id"), token=job.get("token_id"),
                    project=job.get("project"), command=job.get("command"))
    elif state == "running":
        control.log("started", job=job.get("id"), token=job.get("token_id"))
        _job_event(job, "started")
    elif state in FINISHED:
        began, ended = _number(job.get("started")), _number(job.get("finished"))
        seconds = round(ended - began, 1) if began is not None and ended is not None else None
        control.log("finished", job=job.get("id"), token=job.get("token_id"), state=state,
                    exit_code=job.get("exit_code"),
                    seconds=seconds)
        code = job.get("exit_code")
        duration = f"{seconds:.1f}s" if seconds is not None else "unknown"
        _job_event(job, f"{state} (exit {code if code is not None else 'n/a'}, run time {duration})")


# --- commands ---------------------------------------------------------------

def _say(message: str = "") -> None:
    print(message, file=sys.stderr, flush=True)


def _control() -> Control:
    return Control(store.server_dir())


def _refuse_in_job(verb: str) -> None:
    if os.environ.get("RUNTHERE_JOB_ID"):
        raise RunthereError(f"this is a runthere job. Only the owner of this computer can {verb} "
                            "the worker, from their own terminal or ssh session.")


def _count(number: int) -> str:
    return "1 job" if number == 1 else f"{number} jobs"


def _outcome(record: dict | None) -> str:
    if record is None:
        return "no longer on record"
    code = record.get("exit_code")
    return clean(record["state"], 16) + ("" if type(code) is not int else f" (exit code {code})")


def _wait_finished(control: Control, job_ids: list[str]) -> dict:
    """The records of these jobs once all are finished, or after CANCEL_WAIT."""
    deadline = time.monotonic() + CANCEL_WAIT
    while True:
        records = control.job_records()
        busy = any(records.get(i, {}).get("state", "lost") not in FINISHED for i in job_ids)
        if not busy or time.monotonic() >= deadline or not control.is_serving():
            return {job_id: records.get(job_id) for job_id in job_ids}
        time.sleep(0.1)


def cmd_status(args) -> int:
    report = _control().report()
    report["wake"] = system.mac_addresses()  # what a client that pairs is told
    if args.json:
        args.out.data = report  # `cli.main` prints it, in the same envelope as elsewhere
    else:
        print(render(report), flush=True)
    return 0


def cmd_pause(args) -> int:
    _refuse_in_job("pause")
    control = _control()
    already = control.paused()
    # --now can be issued during a timed pause to cancel the jobs still running.
    if args.now and args.pause_for is None and already is not None and "until" in already:
        paused = already
    else:
        paused = control.pause(args.pause_for)
    if paused != already or args.now:
        control.log("pause", now=args.now)
    if paused == already:
        _say("The worker was already paused.")
    elif "until" in paused:
        _say(f"Paused: new jobs and uploads are refused until {when(paused['until'], seconds=True)}.")
    else:
        _say("Paused: new jobs and uploads are refused until `runthere worker resume`.")
    records = control.unfinished()
    running = [job_id for job_id, record in records.items() if record["state"] == "running"]
    queued = sum(record["state"] == "queued" for record in records.values())
    if not control.is_serving():
        _say("Nothing is serving now. The pause holds when `runthere serve` starts.")
        _report_leftovers(records)
        return 0
    if queued:
        _say(f"{_count(queued)} queued: kept, not started. They are lost if the worker stops.")
    if not args.now:
        if running:
            _say(f"{_count(len(running))} still running ({', '.join(running)}). "
                 "Cancel with: runthere worker pause --now")
        return 0

    # A job may have been about to start as the pause came, so look until none runs.
    asked: list = []
    deadline, quiet_since = time.monotonic() + CANCEL_WAIT, None
    while time.monotonic() < deadline and control.is_serving():
        running = [job_id for job_id, record in control.unfinished().items()
                   if record["state"] == "running"]
        for job_id in running:
            if job_id not in asked:
                control.request_cancel(job_id)
                asked.append(job_id)
        if running:
            quiet_since = None
        else:
            quiet_since = quiet_since or time.monotonic()
            if time.monotonic() - quiet_since >= 0.6:
                break
        time.sleep(0.1)
    records = control.job_records()
    for job_id in asked:
        _say(f"job {job_id}: {_outcome(records.get(job_id))}")
    stuck = [i for i in asked if records.get(i, {}).get("state", "lost") not in FINISHED]
    if stuck:
        _say(f"Not stopped yet: {', '.join(stuck)}. Check with: runthere worker status")
        return 125
    if not asked:
        _say("No job was running.")
    return 0


def cmd_resume(args) -> int:
    _refuse_in_job("resume")
    control = _control()
    if not control.resume():
        _say("The worker was not paused.")
        return 0
    control.log("resume")
    if control.paused() is not None:
        _say("Your pause is lifted, but `runthere worker clean` still holds one. If no clean is "
             "running, run `runthere worker resume` again.")
        return 0
    _say("Resumed." if control.is_serving() else "Resumed. Nothing is serving now.")
    return 0


def _report_leftovers(records: dict) -> bool:
    found = False
    for job_id, record in records.items():
        pids = leftovers(job_id, record)
        if pids:
            found = True
            _say(f"Job {job_id} left processes running: PID {', '.join(map(str, pids[:20]))}. "
                 "`runthere serve` stops them when it next starts, or end them with `kill`.")
    return found


def cmd_cancel(args) -> int:
    selections = sum((bool(args.job_id), args.all, bool(args.token_id)))
    if selections != 1:
        raise RunthereError("give one job ID, --all, or --token ID")
    if args.job_id and not JOB_ID.fullmatch(args.job_id):
        raise RunthereError(f"{clean(args.job_id, 40)!r} is not a job ID "
                             "(`runthere worker status` lists running jobs)")
    control = _control()
    notes: list = []
    records = control.job_records(notes)
    for note in notes:
        _say(f"Note: {note}")
    if args.job_id:
        record = records.get(args.job_id)
        if record is None:
            damaged = (control.directory / "jobs" / args.job_id).is_dir()
            if not damaged:
                raise RunthereError(f"there is no job {args.job_id} on this machine "
                                     "(`runthere worker status` lists running jobs)")
            if not control.is_serving():
                raise RunthereError(f"the record of job {args.job_id} cannot be read, "
                                    "and nothing is serving")
        elif record["state"] in FINISHED:
            _say(f"Job {args.job_id} is already finished: {_outcome(record)}. Nothing to cancel.")
            return 0
        targets = [args.job_id]
    elif args.token_id:
        targets = [job_id for job_id, record in records.items()
                   if record.get("token_id") == args.token_id and record["state"] not in FINISHED]
        if not targets:
            # A revoked token may still have jobs on record, so those count as known too.
            known = {token["id"] for token in control.tokens([])}
            known.update(record.get("token_id") for record in records.values())
            if args.token_id not in known:  # a typing mistake must not read as "all stopped"
                raise RunthereError(f"no token with ID {clean(args.token_id, 16)} "
                                    "(`runthere tokens` lists them)")
            _say(f"No job is running or queued for token {clean(args.token_id, 16)}.")
            return 0
    else:
        targets = [job_id for job_id, record in records.items()
                   if record["state"] not in FINISHED]
        if not targets:
            _say("No job is running or queued.")
            return 0

    if not control.is_serving():
        _say(f"Nothing is serving on this machine, so runthere is not running {_count(len(targets))} "
             f"still on record ({', '.join(targets)}). They are marked lost when `runthere serve` "
             "next starts.")
        return 125 if _report_leftovers({i: records[i] for i in targets}) else 0

    for job_id in targets:
        control.request_cancel(job_id)
    code = 0
    for job_id, record in _wait_finished(control, targets).items():
        if record is not None and record["state"] not in FINISHED:
            _say(f"Job {job_id} has not stopped yet (state: {clean(record['state'], 16)}). "
                 "Check with: runthere worker status")
            code = 125
        elif record is None:
            _say(f"Asked the worker to cancel job {job_id}, but its record cannot be read. "
                 "Check with: runthere worker log")
            code = 125
        else:
            _say(f"Job {job_id}: {_outcome(record)}")
    return code


def _ask(prompt: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return input()
    except EOFError:
        return ""


def describe_waiting(job_id: str, record: dict, label: str | None, directory: Path) -> str:
    """What the owner should know before saying yes: all of the command, never cut short."""
    sent = _number(record.get("created"))
    lines = [f"Job {job_id}, from {repr(label) if label else 'an unnamed client'} "
             f"(token {clean(record.get('token_id'), 16)}), {when(sent) if sent else ''}",
             f"  command  {command_text(record.get('command', []), 100_000)}",
             f"  files    {directory / 'jobs' / job_id / 'work'}"]
    names = record.get("env_names")
    if isinstance(names, list) and names:
        lines.append("  sets     " + ", ".join(clean(name, 200) for name in names))
    return "\n".join(lines)


def cmd_approve(args) -> int:
    _refuse_in_job("approve jobs on")
    control = _control()
    wanted = list(dict.fromkeys(args.job_ids))
    for job_id in wanted:
        if not JOB_ID.fullmatch(job_id):
            raise RunthereError(f"{clean(job_id, 40)!r} is not a job ID "
                                "(`runthere worker status` lists the jobs that wait)")
    if wanted and args.all:
        raise RunthereError("give job IDs or --all, not both")
    if not control.is_serving():
        raise RunthereError("nothing is serving on this machine, so no job waits for approval")
    records = control.job_records()
    waiting = {job_id: record for job_id, record in control.unfinished().items()
               if record["state"] == "queued" and waits_for_approval(record)}
    for job_id in wanted:
        if job_id not in records:
            raise RunthereError(f"there is no job {job_id} on this machine "
                                "(`runthere worker status` lists the jobs that wait)")
        if job_id not in waiting:
            state = clean(records[job_id]["state"], 16)
            raise RunthereError(f"job {job_id} does not wait for approval: it is already {state}")
    if not waiting:
        _say("No job waits for your approval.")
        return 0
    labels = {token["id"]: token["label"] for token in control.tokens([])}
    approved, refused = [], []
    for job_id in wanted or waiting:
        record = waiting[job_id]
        _say(describe_waiting(job_id, record, labels.get(record.get("token_id")), control.directory))
        if wanted or args.all:
            approved.append(job_id)
            control.request_approval(job_id)
            continue
        answer = _ask("  Run it? [y]es, [n]o and cancel it, or Enter to decide later: ").strip().lower()
        if answer in ("y", "yes"):
            approved.append(job_id)
            control.request_approval(job_id)
        elif answer in ("n", "no"):
            refused.append(job_id)
            control.request_cancel(job_id)
    deadline = time.monotonic() + CANCEL_WAIT
    left = approved + refused
    while left and time.monotonic() < deadline and control.is_serving():
        records = control.job_records()
        left = [job_id for job_id in left if waits_for_approval(records.get(job_id, {}))]
        time.sleep(0.05 if left else 0)
    if left:
        raise RunthereError(f"the worker has not taken your answer for {', '.join(left)} yet; "
                            "look with `runthere worker status`")
    if approved:
        _say(f"Approved {_count(len(approved))}: {', '.join(approved)}")
    if refused:
        _say(f"Cancelled {_count(len(refused))}: {', '.join(refused)}")
    return 0


def _say_service() -> None:
    if not service_file():
        return
    if lingering():
        back = ("A background service is installed and lingering is on, so logging in again does "
                "not start the worker: it starts at the next boot, or now with "
                "`systemctl --user start runthere.service`.")
    else:
        back = "A background service is installed: the worker starts again at next login."
    _say(f"{back} To remove it: {SERVICE_REMOVE}")


def cmd_stop(args) -> int:
    _refuse_in_job("stop")
    control = _control()
    if not control.is_serving():
        _say("Nothing is serving on this machine.")
        _report_leftovers(control.unfinished())
        _say_service()
        return 0
    records = control.unfinished()
    running = [i for i, record in records.items() if record["state"] == "running"]
    queued = [i for i, record in records.items() if record["state"] != "running"]
    before = control.running_info()
    control.request_stop()
    control.log("stop", by="owner")
    deadline = time.monotonic() + STOP_WAIT
    while control.is_serving():
        now = control.running_info()
        if before and now and (now["pid"], now["started"]) != (before["pid"], before["started"]):
            _say(f"The worker stopped, and something started it again (PID {now['pid']}).")
            _say_service()
            return 125
        if time.monotonic() >= deadline:
            pid = f" (PID {before['pid']})" if before else ""
            _say(f"The worker{pid} has NOT stopped after {STOP_WAIT:g} seconds. The request stays "
                 "until it is read or the next start. Press Ctrl+C in its window, or end that "
                 "process yourself.")
            return 125
        time.sleep(0.2)
    control.clear_stop()
    _say("The worker has stopped.")
    after = control.job_records()
    for job_id in running:
        _say(f"job {job_id}: {_outcome(after.get(job_id))}")
    lost = [i for i in queued if after.get(i, {}).get("state", "lost") not in FINISHED]
    if lost:
        _say(f"{_count(len(lost))} not yet started will not run: {', '.join(lost)}")
    _report_leftovers(control.unfinished())
    _say_service()
    return 0


def cmd_log(args) -> int:
    entries, skipped = _control().read_log(args.tail)
    if entries:
        print(render_log(entries), flush=True)
    else:
        _say("Nothing has been logged.")
    if skipped:
        _say(f"Note: skipped {skipped} damaged line(s).")
    return 0


def _pause_duration(text: str) -> int:
    match = re.fullmatch(r"([0-9]+)([smhd])", text)
    if match:
        try:
            amount, unit = match.groups()
            seconds = int(amount) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
            if seconds > 0:
                datetime.datetime.fromtimestamp(time.time() + seconds)
                return seconds
        except (ValueError, OverflowError, OSError):
            pass
    raise argparse.ArgumentTypeError("give a positive duration such as 30s, 15m, or 2h")


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value <= 0:
        raise argparse.ArgumentTypeError("give a number, 1 or more")
    return value


COMMANDS = (cmd_status, cmd_pause, cmd_resume, cmd_cancel, cmd_approve, cmd_stop, cmd_log)


def add_parser(subparsers) -> argparse.ArgumentParser:
    """Add `runthere worker ...` to the command line."""
    from . import cleanup  # which imports this module

    help_text = "[worker] see, pause and stop what runs on this machine"
    parser = subparsers.add_parser("worker", help=help_text, description=help_text)
    parser.set_defaults(command_name="worker")
    actions = parser.add_subparsers(dest="worker_action", required=True, metavar="action")

    def action(name: str, handler, text: str) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=text, description=text)
        sub.set_defaults(handler=handler)
        return sub

    action("status", cmd_status, "what is shared, who has access and what is running") \
        .add_argument("--json", action="store_true", help="print one JSON object on stdout")
    sub = action("pause", cmd_pause, "refuse new jobs and start nothing until resumed")
    sub.add_argument("--now", action="store_true", help="also cancel the running jobs")
    sub.add_argument("--for", dest="pause_for", type=_pause_duration, metavar="DURATION",
                     help="resume automatically after a duration such as 15m or 2h")
    action("resume", cmd_resume, "accept and start jobs again")
    sub = action("cancel", cmd_cancel, "stop a job, whoever sent it")
    sub.add_argument("job_id", nargs="?", help="as `runthere worker status` shows it")
    sub.add_argument("--all", action="store_true", help="every running and queued job")
    sub.add_argument("--token", dest="token_id", metavar="ID",
                     help="every running and queued job from this token")
    sub = action("approve", cmd_approve, "let jobs run that wait for your yes (`serve --approve`); "
                                         "without a job ID, shows each and asks")
    sub.add_argument("job_ids", nargs="*", metavar="JOB_ID", help="as `runthere worker status` shows it")
    sub.add_argument("--all", action="store_true", help="every job that waits now")
    action("stop", cmd_stop, "shut the worker down")
    action("log", cmd_log, "what happened here") \
        .add_argument("--tail", type=_positive, default=40, metavar="N",
                      help="the last N events (default 40)")
    sub = action("clean", cleanup.cmd_clean, "free disk space: shows the sizes, then asks")
    sub.add_argument("--keep-cache", action="store_true", help="leave the job caches and workspaces")
    sub.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    action("reset", cleanup.cmd_reset,
           "revoke everyone, replace the certificate and delete all job data (asks first)") \
        .add_argument("--yes", action="store_true", help="do not ask for confirmation")
    return parser
