"""The job queue and process supervision on the worker."""

from __future__ import annotations

import contextlib
import itertools
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import RunthereError, limits as bounds, owner, processes, results, system, workspace
from .store import flush, private_dir, read_json, tree, write_json

FINISHED = frozenset({"succeeded", "failed", "cancelled", "timeout", "lost"})

# Jobs get a working environment, not the worker owner's API keys and secrets.
ENV_NAMES = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "TZ",
             "LD_LIBRARY_PATH", "VIRTUAL_ENV", "HF_HOME",
             "NVIDIA_VISIBLE_DEVICES", "NVIDIA_DRIVER_CAPABILITIES"}
ENV_PREFIXES = ("LC_", "CUDA_", "CONDA_", "XDG_")
SECRET_NAME = re.compile("KEY|TOKEN|SECRET|PASSW|CREDENTIAL|COOKIE", re.IGNORECASE)
ENV_FILE = "docker.env"  # in the job folder, only while its container runs
# What an owner may ask for with --docker-network. Only values that take access away:
# nothing here can give a container more than Docker does by default.
DOCKER_NETWORKS = ("none",)
MAX_ENV_LINE = 65535  # bytes; `docker run --env-file` refuses longer lines
SHUTDOWN_SECONDS = 20  # to stop every job: docker's grace period, then ours
FREE_SECONDS = 2  # how often the free space is looked at while a job runs
DISK_SECONDS = 5  # the least time between two measurements of a job's folder
KILL_WAIT_SECONDS = 10  # how long to wait for a killed job's main process to be gone
DOCKER_CLEANUP_SECONDS = 10  # a stopped Docker daemon must not keep a worker slot or startup blocked


class Busy(Exception):
    pass


def job_environment() -> dict:
    """The part of this process's environment that jobs inherit."""
    return {
        key: value for key, value in os.environ.items()
        if key in ENV_NAMES
        or (key.startswith(ENV_PREFIXES) and not SECRET_NAME.search(key))
    }


def find_docker() -> str | None:
    """The docker command, never one found relative to the current folder."""
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    safe = os.pathsep.join(entry for entry in entries if os.path.isabs(entry))
    return shutil.which("docker", path=safe) if safe else None


def check_docker_shm_size(size: str | None, image: str | None) -> None:
    """Refuse a bad owner-supplied shared-memory limit before accepting jobs."""
    if size is None:
        return
    if not image:
        raise RunthereError("--docker-shm-size only makes sense together with --docker")
    match = (re.fullmatch(r"([0-9]+(?:\.[0-9]+)?|\.[0-9]+) ?(b|[kmgtp](?:i?b)?)?",
                          size, re.IGNORECASE | re.ASCII) if isinstance(size, str) else None)
    if match:
        number, unit = match.groups()
        scale = 1024 ** "bkmgtp".index(unit[0].lower() if unit else "b")
        # Docker parses the size as a floating-point number of bytes and stores an int64.
        if 1 <= float(number) * scale < 2 ** 63:
            return
    raise RunthereError("--docker-shm-size takes a positive size, for example 512m or 1g")


def _unlock(top: Path) -> None:
    """Give the owner back the folders a job made read-only. Links are not followed:
    chmod would change whatever they point to."""
    pending = [str(top)]
    while pending:
        folder = pending.pop()
        with contextlib.suppress(OSError):
            mode = os.lstat(folder).st_mode
            if not stat.S_ISDIR(mode):
                continue
            os.chmod(folder, stat.S_IMODE(mode) | stat.S_IRWXU)
            with os.scandir(folder) as entries:
                pending += [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]


def _delete(path: Path) -> bool:
    """Delete a file or folder a job wrote; False if something is left."""
    _unlock(path)
    if path.is_dir() and not path.is_symlink():
        with contextlib.suppress(RecursionError):
            shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink()
    return not os.path.lexists(path)


def _not_started(work: Path, program: str, not_found: bool) -> str | None:
    """Why a program that is there did not start, or None if there is nothing to add to
    what the system said. It says "not found" also when it is the interpreter that is
    missing."""
    if "/" not in program:
        return None  # looked up in PATH
    path = work / program  # an absolute one stays as it is
    try:
        if not path.is_file():
            return None
        if not os.access(path, os.X_OK):
            return f"'{program}' is there but is not executable (try: chmod +x)"
        if not not_found:
            return None
        with open(path, "rb") as handle:
            line = handle.readline(256)
    except OSError:
        return None
    reason = f"'{program}' is there, but could not start"
    words = line[2:].split()
    if not (line.startswith(b"#!") and words):
        return f"{reason}: the loader or interpreter it needs is not on the worker"
    interpreter = words[0].decode("utf-8", "replace")
    reason += f": its first line names the interpreter '{interpreter}'"
    if line.rstrip(b"\n").endswith(b"\r"):
        return (f"{reason}, and ends with a Windows line ending (CR LF), which is read as "
                "part of the line; save the file with LF line endings")
    return f"{reason}, which is not on the worker"


def _missing_in_image(log_path: Path, program: str) -> str | None:
    """What to add to a job's output when its Docker image does not have the program, of
    which the process Docker starts first (`--init`) says only that it could not run it."""
    if "/" in program:  # it may be there, and its interpreter not
        return None
    try:
        with open(log_path, "rb") as handle:
            handle.seek(max(0, os.fstat(handle.fileno()).st_size - 4096))
            said = handle.read()
    except OSError:
        return None
    failed = f"exec {program} failed: No such file or directory".encode("utf-8", "replace")
    if failed not in said:
        return None
    return (f"'{program}' was not found on the worker: the Docker image it runs jobs in does "
            "not have it" + (" (try python3)" if program == "python" else ""))


def docker_notes(docker: str, image: str, gpus: bool) -> list[str]:
    """What `serve` warns about, so that not every job is the first to find out."""
    notes = []
    try:
        found = subprocess.run([docker, "image", "inspect", "--format", "{{.Id}}", image],
                               capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        notes.append("docker does not answer; jobs will fail until it does")
    else:
        said = (found.stderr or "").strip()
        # Not "no such" alone: a socket that is not there is "no such file or directory".
        if found.returncode and re.search("no such (image|object)", said, re.IGNORECASE):
            notes.append(f"the image {image} is not on this machine: the first job fetches it, "
                         "and every job fails if there is none of that name")
        elif found.returncode:
            line = said.splitlines()[0] if said else f"exit {found.returncode}"
            notes.append(f"docker cannot be asked, so jobs are likely to fail: {line}")
    if gpus and not shutil.which("nvidia-smi"):
        notes.append("--docker-gpus, but there is no nvidia-smi here: without an NVIDIA GPU and "
                     "the NVIDIA Container Toolkit every job fails")
    return notes


def _readable(job, job_id: str) -> bool:
    """Whether a job record read from disk is one we can work with."""
    keys = ("id", "token_id", "command", "state", "created", "started", "finished",
            "exit_code", "timeout")
    return (isinstance(job, dict) and all(key in job for key in keys) and job["id"] == job_id
            and isinstance(job["state"], str) and isinstance(job["created"], (int, float)))


class JobManager:
    def __init__(self, root: Path, cache_root: Path, slots: int = 1,
                 docker_image: str | None = None, docker_gpus: bool = False,
                 is_active=lambda token_id: True, exists=lambda token_id: True,
                 limits: bounds.Limits = bounds.Limits(), power: bounds.Power | None = None,
                 store_of=None, keeps_cache=None, docker_network: str | None = None,
                 docker_shm_size: str | None = None):
        check_docker_shm_size(docker_shm_size, docker_image)
        # Never run jobs as if their network were off when it is not.
        if docker_network is not None and (docker_network not in DOCKER_NETWORKS
                                           or not docker_image):
            raise RunthereError("the container network can only be 'none', and only with a "
                                "Docker image")
        self.limits = limits
        self.power = power or bounds.Power()
        self.root = private_dir(root)
        self.cache_root = private_dir(cache_root)
        self.workspace_root = self.root.parent / "workspaces"
        self.slots = slots
        self.docker_image = docker_image
        self.docker_gpus = docker_gpus
        self.docker_network = docker_network
        self.docker_shm_size = docker_shm_size
        self.docker = find_docker()
        self.is_active = is_active
        self.exists = exists
        self.store_of = store_of or (lambda token_id: token_id)
        self.keeps_cache = keeps_cache or is_active
        self.lock = threading.RLock()
        self.pending: dict[str, list[str]] = {}
        self.ready_tokens: list[str] = []
        self.ready_set: set[str] = set()
        self.dispatching_tokens: set[str] = set()
        self.last_served: dict[str, float] = {}
        self.pending_condition = threading.Condition(self.lock)
        self.cancel_requested: set[str] = set()
        self.cancelled_by_owner: set[str] = set()
        self.closing = False
        self.tools_lock = threading.Lock()
        self.image_tools: tuple[str, dict] | None = None  # of the image with that ID
        self.control = owner.Control(self.root.parent)  # the owner's pause and log
        self.control.clear_active_jobs()
        self.jobs = self._load()
        self.threads = [threading.Thread(target=self._work, daemon=True) for _ in range(slots)]
        for thread in self.threads:
            thread.start()

    def _load(self) -> dict:
        jobs = {}
        finished = self.control.finished_jobs()
        for path in self.root.glob("*/job.json"):
            job_id = path.parent.name
            try:
                job = read_json(path, None)
            except (OSError, ValueError, RecursionError):
                job = None
            if not _readable(job, job_id):
                self._stop_leftovers(job_id, {"state": "running"})
                print(f"runthere: skipping a damaged job record: {path}", file=sys.stderr)
                continue
            if job["state"] not in FINISHED:
                event = finished.get(job_id)
                began = owner._number(job.get("started"))
                if began is None:
                    began = owner._number(job.get("created"))
                ended = owner._number(event.get("time")) if event else None
                code = event.get("exit_code") if event else None
                recovered = (event and event.get("token") == job.get("token_id")
                             and ended is not None and began is not None
                             and ended >= began - 0.001 and type(code) is int)
                if recovered:
                    job.update(state=event["state"], exit_code=code, finished=ended)
                    with contextlib.suppress(OSError):
                        self._save(job)
                else:
                    self._stop_leftovers(job_id, job)
                    with contextlib.suppress(OSError):
                        self._park(job)
                    began_text = "it never started" if job["started"] is None else "it had started"
                    self._note(job, "the worker stopped or restarted before this job finished; "
                                    + began_text)
                    job.update(state="lost", finished=time.time())
                    owner.note_job_state(self.control, job, {"state": "lost"})
                    with contextlib.suppress(OSError):
                        self._save(job)
            jobs[job_id] = job
        return jobs

    def _stop_leftovers(self, job_id: str, job: dict) -> None:
        """Stop what a worker that crashed or was killed left running."""
        pid = job.get("pid")
        # The number may belong to another process by now.
        same = type(pid) is int and pid > 1 and job.get("born") is not None
        session = pid if same and processes.started(pid) == job["born"] else None
        processes.kill_job(job_id, session)
        if job["state"] == "running" and self.docker:
            self._docker_cleanup(["rm", "-f", f"runthere-{job_id}"])
        with contextlib.suppress(OSError):
            (self.directory(job_id) / ENV_FILE).unlink()

    def _docker_cleanup(self, args: list[str]) -> None:
        """Bound a best-effort Docker cleanup command and keep the worker moving on failure."""
        try:
            subprocess.run([self.docker, *args], capture_output=True, timeout=DOCKER_CLEANUP_SECONDS)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"runthere: Docker {args[0]} cleanup did not finish; "
                  f"continuing ({exc})", file=sys.stderr)

    def _store(self, job: dict) -> str:
        """Whose cache a job uses: its token's, or the one that token took over."""
        return job.get("store") or self.store_of(job["token_id"])

    def directory(self, job_id: str) -> Path:
        return self.root / job_id

    def flush_upload(self, job_id: str) -> None:
        """The uploaded files and their record, on the disk."""
        directory = self.directory(job_id)
        flush(itertools.chain(tree(directory / "work"),
                              [directory / results.RECORD, directory, self.root]))

    def _flush_results(self, job: dict) -> None:
        """What the job wrote, on the disk."""
        directory = self.directory(job["id"])
        since = int((job["started"] - 2) * 1e9)  # file times come from a coarser clock
        self._flush(itertools.chain(
            tree(directory / "work", since),
            [directory / "output.log", directory / results.CHANGES, directory]))

    def _flush(self, paths) -> None:
        """A worker that is being stopped does not wait: all is written out when a machine
        shuts down, and a record that is not made in time would call the job lost."""
        flush(paths, lambda: self.closing)

    def _workspace(self, job: dict) -> Path:
        return self.workspace_root / self._store(job) / job["workspace"]

    def _prepare_workspace(self, job: dict) -> Path:
        """The workspace, up to date with what this job uploaded."""
        folder, taken = workspace.prepare(self._workspace(job), self.root, job["id"], _delete)
        with self.lock:
            earlier = self.jobs.get(taken)
            if earlier:  # its files are no longer its own
                self._update(earlier, taken_by=job["id"])
        self._update(job, holds=True)
        return folder

    def _park(self, job: dict) -> None:
        if job.get("workspace") and workspace.supported():
            workspace.park(self._workspace(job), self.directory(job["id"]))

    def keeps_workspace(self, job: dict) -> bool:
        """Its folder holds a workspace that a later run may still want."""
        return bool(job.get("holds") and not job.get("taken_by")
                    and self.keeps_cache(self._store(job)))

    def workspace_user(self, store: str, key: str) -> dict | None:
        """The unfinished job that has this workspace, if any."""
        with self.lock:
            return next((job for job in self.jobs.values()
                         if job["state"] not in FINISHED and job.get("workspace") == key
                         and self._store(job) == store), None)

    def _save(self, job: dict) -> None:
        # --env values are often secrets, and only the queued job in memory needs them.
        record = {key: value for key, value in job.items() if key != "env"}
        write_json(self.directory(job["id"]) / "job.json", record)

    def _update(self, job: dict, **changes) -> None:
        with self.lock:
            job.update(changes)
            owner.note_job_state(self.control, job, changes)
            self._save(job)

    def _finish(self, job: dict, **changes) -> None:
        """Keep the result in memory even if its final record cannot be written."""
        with self.lock:
            try:
                self._save(job | changes)
            except OSError as exc:
                message = f"could not save the finished job record: {exc.strerror or exc}"
                self._note(job, message)
                with contextlib.suppress(OSError):
                    print(f"runthere: job {job['id']}: {message}", file=sys.stderr)
            job.update(changes)
            owner.note_job_state(self.control, job, changes)

    def active_count(self) -> int:
        with self.lock:
            return sum(1 for job in self.jobs.values() if job["state"] not in FINISHED)

    def busy(self) -> bool:
        return self.active_count() >= self.slots

    def holding_for_power(self) -> bool:
        """On battery, and the owner does not allow jobs to start then."""
        return not self.limits.allow_battery and self.power.on_battery()

    def disk_low(self) -> bool:
        free = bounds.free_bytes(self.root)
        return bool(self.limits.min_free_mb) and free is not None \
            and free < self.limits.min_free_mb << 20

    def waiting_and_running(self) -> tuple[int, int]:
        with self.lock:
            running = sum(1 for job in self.jobs.values() if job["state"] == "running")
            return self.active_count() - running, running

    def waiting_for_approval(self) -> int:
        with self.lock:
            return sum(1 for job in self.jobs.values() if owner.waits_for_approval(job))

    def tools(self) -> dict:
        """What a job would find installed."""
        with self.tools_lock:  # one at a time: it starts a dozen programs
            if not self.docker_image:
                found, complete = system.tools(job_environment())
                return {"tools": found, "complete": complete}
            return self._image_tools()

    def _image_tools(self) -> dict:
        """The same inside the Docker image, which is never fetched for this."""
        if not self.docker:
            return {"tools": {}, "complete": False, "note": "the docker command is not installed"}
        try:
            inspected = subprocess.run(
                [self.docker, "image", "inspect", "--format", "{{.Id}}", self.docker_image],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return {"tools": {}, "complete": False, "note": "docker does not answer"}
        image = inspected.stdout.strip()
        if inspected.returncode or not image:
            return {"tools": {}, "complete": False,
                    "note": "the image is not on this machine yet; the first job fetches it"}
        if self.image_tools and self.image_tools[0] == image:
            return {"tools": self.image_tools[1], "complete": True}
        name = f"runthere-check-{secrets.token_hex(6)}"
        command = [
            self.docker, "run", "--rm", "--pull", "never", "--network", "none", "--name", name,
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
            "--tmpfs", "/runthere-check", "-w", "/runthere-check", "-e", "HOME=/tmp",
            "--entrypoint", "/bin/sh", image, "-c", system.TOOLS_SCRIPT.read_text(),
        ]
        found, complete = system.run_tools(command, dict(os.environ), str(self.root),
                                           system.TOOLS_SECONDS)
        if complete and found:  # nothing at all may mean docker failed: ask again
            self.image_tools = (image, found)
        elif not complete:  # stopping the docker command does not stop its container
            self._docker_cleanup(["rm", "-f", name])
        return {"tools": found, "complete": complete}

    def submitted(self, token_id: str, submit_id: str) -> dict | None:
        """The job this submission already made, if the reply to it was lost."""
        return next((job for job in self.list(token_id) if job.get("submit_id") == submit_id), None)

    def unfinished(self, token_id: str) -> list[dict]:
        return [job for job in self.list(token_id) if job["state"] not in FINISHED]

    def twin(self, token_id: str, command: list[str], env: dict, timeout: int | None,
             digest: str, workspace_key: str | None = None) -> dict | None:
        """An unfinished job that would do exactly the same."""
        wanted = (command, env, timeout, digest, workspace_key)
        for job in self.unfinished(token_id):
            if (job["id"] not in self.cancel_requested
                    and (job["command"], job.get("env"), job["timeout"],
                         job.get("digest"), job.get("workspace")) == wanted):
                return job
        return None

    def create(self, token_id: str, command: list[str], env: dict,
               timeout: int | None, reject_if_busy: bool, **details) -> dict:
        with self.lock:
            if reject_if_busy and self.busy():
                raise Busy("the worker is busy; without --no-queue the job waits in line")
            job = {
                "id": secrets.token_hex(6), "token_id": token_id, "command": command,
                "env": env, "timeout": timeout, "state": "uploading",
                "created": time.time(), "started": None, "finished": None, "exit_code": None,
                **details,
            }
            if self.limits.approve:
                # The names only: the values may be secrets, and are not written down.
                job.update(approval="waiting", env_names=sorted(env))
            try:
                private_dir(self.directory(job["id"]))
                private_dir(self.directory(job["id"]) / "work")
                (self.directory(job["id"]) / "output.log").touch()
                self._update(job)
            except BaseException:  # a full disk, most likely: leave no half-made job
                shutil.rmtree(self.directory(job["id"]), ignore_errors=True)
                raise
            self.jobs[job["id"]] = job
        return job

    def enqueue(self, job: dict) -> None:
        with self.pending_condition:
            if job["state"] != "uploading":  # cancelled while the upload was arriving
                return
            with contextlib.suppress(OSError):  # disk full: run it anyway, from memory
                self._update(job, state="queued")
            if owner.waits_for_approval(job):
                return
            self._line_up(job)

    def _line_up(self, job: dict) -> None:
        self.pending.setdefault(job["token_id"], []).append(job["id"])
        self._ready(job["token_id"])
        self.pending_condition.notify()

    def approve(self, job_id: str) -> bool:
        """The owner agreed to this job. False if it is not one that waits for that."""
        with self.pending_condition:
            job = self.jobs.get(job_id)
            if not job or job["state"] != "queued" or not owner.waits_for_approval(job):
                return False
            with contextlib.suppress(OSError):  # disk full: the yes counts all the same
                self._update(job, approval="given")
            self._line_up(job)
            return True

    def _ready(self, token_id: str) -> None:
        if (not self.closing and token_id in self.pending and token_id not in self.ready_set
                and token_id not in self.dispatching_tokens):
            self.ready_tokens.append(token_id)
            self.ready_set.add(token_id)

    def _take_pending(self) -> tuple[str | None, str | None]:
        with self.pending_condition:
            while not self.closing and not self.ready_tokens:
                self.pending_condition.wait(0.2)
            if self.closing:
                return None, None
            index = min(range(len(self.ready_tokens)),
                        key=lambda n: self.last_served.get(self.ready_tokens[n], 0.0))
            token_id = self.ready_tokens.pop(index)
            self.ready_set.remove(token_id)
            job_id = self.pending[token_id].pop(0)
            if not self.pending[token_id]:
                del self.pending[token_id]
            self.dispatching_tokens.add(token_id)
            return job_id, token_id

    def _release_token(self, token_id: str, started: bool = False) -> None:
        with self.pending_condition:
            if token_id not in self.dispatching_tokens:
                return
            self.dispatching_tokens.remove(token_id)
            if started:
                self.last_served[token_id] = time.monotonic()
            self._ready(token_id)
            self.pending_condition.notify_all()

    def get(self, job_id: str, token_id: str, earlier: frozenset = frozenset()) -> dict | None:
        job = self.jobs.get(job_id)
        return job if job and (job["token_id"] == token_id or job["token_id"] in earlier) else None

    def list(self, token_id: str, earlier: frozenset = frozenset()) -> list[dict]:
        with self.lock:
            mine = [job for job in self.jobs.values()
                    if job["token_id"] == token_id or job["token_id"] in earlier]
        return sorted(mine, key=lambda job: job["created"])

    def cancel(self, job: dict, by_owner: bool = False) -> None:
        with self.lock:
            if job["state"] in FINISHED:
                return
            # Not an owner's cancel if the client had asked first: that was what ended it.
            if by_owner and job["id"] not in self.cancel_requested:
                self.cancelled_by_owner.add(job["id"])
            self.cancel_requested.add(job["id"])
            if job["state"] != "running":
                if job["id"] in self.cancelled_by_owner:
                    self._note(job, "cancelled by the worker's owner")
                self._update(job, state="cancelled", finished=time.time())

    def cancel_inactive(self) -> None:
        """Cancel the queued jobs of tokens that were revoked or ran out. A thread
        would only find that out when it got to them."""
        with self.lock:
            for job in self.jobs.values():
                if job["state"] == "queued" and not self.is_active(job["token_id"]):
                    self._cancel_inactive(job)

    def _cancel_inactive(self, job: dict) -> None:
        self._note(job, "cancelled before it started: its token expired or was revoked")
        self._update(job, state="cancelled", finished=time.time())

    def forget_deleted(self) -> None:
        """Drop finished jobs whose files `worker clean` deleted."""
        with self.lock:
            for job_id, job in list(self.jobs.items()):
                if job["state"] in FINISHED and not (self.directory(job_id) / "job.json").exists():
                    del self.jobs[job_id]

    def remove(self, job_id: str) -> bool:
        """Delete a job and its files. False, keeping the record, if some would not go."""
        directory = self.directory(job_id)
        _unlock(directory)
        # The record goes last: while anything is left the job stays known, to be retried.
        if not _delete(directory / "work"):
            return False
        with self.lock:
            self.jobs.pop(job_id, None)
        shutil.rmtree(directory, ignore_errors=True)
        return True

    def purge(self, older_than_days: float) -> None:
        cutoff = time.time() - older_than_days * 86400
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            if (job["state"] in FINISHED and (job["finished"] or job["created"]) < cutoff
                    and not self.keeps_workspace(job)):
                self.remove(job["id"])
        # Revoked and expired tokens cannot come back, so their cache goes, unless a
        # client that pairs again could still take it over.
        kept = [self.cache_root, self.workspace_root]
        for cache in [found for root in kept if root.is_dir() for found in root.iterdir()]:
            with self.lock:
                busy = any(job["state"] not in FINISHED and self._store(job) == cache.name
                           for job in self.jobs.values())
            if not busy and not self.keeps_cache(cache.name):
                _delete(cache)

    def shutdown(self) -> None:
        with self.pending_condition:
            self.closing = True
            self.pending_condition.notify_all()
        deadline = time.monotonic() + SHUTDOWN_SECONDS
        for thread in self.threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))

    def _work(self) -> None:
        while not self.closing:
            job_id, token_id = self._take_pending()
            if job_id is None:
                return
            try:
                self._process(job_id, token_id)
            except Exception as exc:  # a broken job must not take the queue down
                try:
                    self._fail(job_id, exc)
                except Exception:  # nothing about one job may end this thread
                    job = self.jobs.get(job_id)
                    if job:
                        job.update(state="failed", exit_code=127, finished=time.time())

    def _process(self, job_id: str, token_id: str) -> None:
        job = None
        try:
            job = self._start(job_id)
        finally:
            # Once only: as soon as this job has started, another thread may hold the token.
            self._release_token(token_id, started=job is not None)
        if job:
            self._run(job)

    def _start(self, job_id: str) -> dict | None:
        """Mark the job running, or None if it must not start."""
        # While the owner has paused the worker, or it runs on a battery it must not use,
        # this thread holds the job it took.
        while True:
            if not owner.wait_until_resumed(self.control, lambda: self.closing):
                return None  # still queued
            if not self.holding_for_power():
                break
            if self.closing:
                return None
            time.sleep(0.2)
        with self.lock:
            job = self.jobs.get(job_id)
            if (self.closing or not job or job["state"] != "queued"
                    or owner.waits_for_approval(job)):
                return None
            if not self.is_active(job["token_id"]):
                self._cancel_inactive(job)
                return None
            self._update(job, state="running", started=time.time())
        return job

    def _fail(self, job_id: str, exc: Exception) -> None:
        job = self.jobs.get(job_id)
        if not job:
            return
        try:
            reason = str(exc)
            if (isinstance(exc, (FileNotFoundError, PermissionError))
                    and exc.filename == job["command"][0]):
                missing = isinstance(exc, FileNotFoundError)
                there = None if self.docker_image else _not_started(
                    self.directory(job_id) / "work", exc.filename, missing)
                if there:
                    reason = there
                elif missing:
                    reason = f"'{exc.filename}' was not found on the worker"
                    if exc.filename == "python":
                        reason += " (try python3)"
                    elif len(job["command"]) == 1 and any(c in exc.filename for c in " |&;<>"):
                        reason += " (for a shell line, use: -- sh -c '...')"
            # A program's name need not be text that UTF-8 can hold.
            with open(self.directory(job_id) / "output.log", "a", encoding="utf-8",
                      errors="backslashreplace") as log:
                log.write(f"runthere: could not run the job: {reason}\n")
            self._update(job, state="failed", exit_code=127, finished=time.time())
        except OSError:  # for example a full disk; keep the state right in memory
            job.update(state="failed", exit_code=127, finished=time.time())
            owner.note_job_state(self.control, job, {"state": "failed"})

    def _command(self, job: dict, work: Path) -> tuple[list[str], dict]:
        directory = self.directory(job["id"])
        cache = private_dir(self.cache_root / self._store(job))
        environment = job_environment()
        # The job's name comes last: it is how its processes are found again.
        job_env = {"PYTHONUNBUFFERED": "1", **job["env"], "RUNTHERE_JOB_ID": job["id"]}

        if not self.docker_image:
            environment.update({"RUNTHERE_CACHE": str(cache), **job_env})
            if not (self.limits.memory_mb or self.limits.cpus):
                return job["command"], environment
            program = bounds.find_systemd_run()
            if not program:  # never run a job without the limit that was asked for
                raise RunthereError("systemd-run is gone, so the owner's limits cannot be applied")
            bounds.check_program(job["command"][0], str(work), environment)
            return bounds.scope(self.limits, program) + job["command"], environment

        if not self.docker:
            raise RunthereError("the docker command is not installed")
        # A file, not -e options: every user of this machine can read a command line.
        _write_env_file(directory / ENV_FILE,
                        {"HOME": "/tmp", "RUNTHERE_CACHE": "/cache", **job_env})
        argv = [
            self.docker, "run", "--rm", "--init", "--name", f"runthere-{job['id']}",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
            "-v", f"{work}:/work", "-w", "/work", "-v", f"{cache}:/cache",
            "--env-file", str(directory / ENV_FILE),
        ]
        argv += bounds.docker_flags(self.limits)
        if self.docker_gpus:
            argv += ["--gpus", "all"]
        if self.docker_network:
            argv += ["--network", self.docker_network]
        if self.docker_shm_size is not None:
            argv += ["--shm-size", self.docker_shm_size]
        return argv + [self.docker_image, *job["command"]], dict(os.environ)

    def _run(self, job: dict) -> None:
        directory = self.directory(job["id"])
        if self.disk_low():
            self._say(job, f"not started: the worker's disk has less than "
                           f"{self.limits.min_free_mb} MB free, which its owner keeps free")
            self._update(job, state="failed", exit_code=125, finished=time.time())
            return
        stopped: list = []  # why a limit ended it, for the log
        keeper = None
        try:
            work = directory / "work"
            if job.get("workspace") and workspace.supported():
                work = self._prepare_workspace(job)
            argv, environment = self._command(job, work)
            log_path = directory / "output.log"
            # Before the job can add to it.
            already = self._already_there(work) if work != directory / "work" else None
            with open(log_path, "ab") as log:
                reading, writing = os.pipe() if self.limits.log_mb else (None, None)
                try:
                    process = subprocess.Popen(
                        # The docker command must not start in the folder of uploaded files.
                        argv, cwd=directory if self.docker_image else work,
                        env=environment, stdin=subprocess.DEVNULL,
                        stdout=log if writing is None else writing,
                        stderr=subprocess.STDOUT, start_new_session=True,
                    )
                except BaseException:
                    if reading is not None:
                        os.close(reading)
                    raise
                finally:
                    if writing is not None:
                        os.close(writing)
            try:
                if reading is not None:
                    keeper = bounds.LogKeeper(reading, log_path, self.limits.log_mb)
                bounds.lower_priority(process.pid, self.limits.nice)
                with contextlib.suppress(OSError):  # for finding it again after a crash
                    self._update(job, pid=process.pid, born=processes.started(process.pid))
                outcome = self._supervise(job, process, stopped, work, already)
            finally:
                try:
                    left_running = self._clean_up(job, process)
                finally:
                    if keeper:
                        keeper.finish()
        finally:
            with contextlib.suppress(FileNotFoundError):
                (directory / ENV_FILE).unlink()
            self._park(job)  # before what the job changed is listed
        try:
            code = process.wait(timeout=KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            # Stuck in the kernel (a hung mount or driver): do not hold the slot for ever.
            self._say(job, "the job's process could not be stopped and is still there. Its "
                           "computer may need a restart; the job is recorded as lost")
            threading.Thread(target=process.wait, daemon=True).start()  # reaps it if it ever ends
            self._finish(job, state="lost", exit_code=125, finished=time.time())
            self._flush([self.directory(job["id"])])
            return
        if outcome == "failed" and code == 0:
            code = 125  # a limit stopped it: an exit of 0 on the way out is not success
        state = outcome or ("succeeded" if code == 0 else "failed")
        if not outcome and self.limits.memory_mb and code in (-signal.SIGKILL, 128 + signal.SIGKILL):
            stopped.append("the job was killed (SIGKILL). The worker's owner limits it to "
                           f"{self.limits.memory_mb} MB of memory, which may be why")
        if left_running and not outcome:
            self._note(job, "processes the job left running were stopped when it ended")
        for reason in stopped:
            self._say(job, reason)
        if self.docker_image and state == "failed" and code == 127:
            missing = _missing_in_image(directory / "output.log", job["command"][0])
            if missing:
                self._note(job, missing)
        if state == "cancelled":  # say so if it was not the client, which would try again
            if job["id"] in self.cancelled_by_owner:
                self._note(job, "cancelled by the worker's owner")
            elif not self.exists(job["token_id"]):
                self._note(job, "cancelled because its token was revoked")
            elif job["id"] not in self.cancel_requested:
                self._note(job, "cancelled because the worker was stopped")
        # Listed before the job counts as finished, so a client never sees half a list.
        changes = self._changes_made(job)
        self._flush_results(job)  # before the record says the job ended
        self._finish(job, state=state, exit_code=code, finished=time.time(), changes=changes)
        self._flush([self.directory(job["id"])])  # or a power cut now would call the job lost

    def _say(self, job: dict, text: str) -> None:
        """A line of runthere's own in a job's output, and in the owner's log."""
        self._note(job, text)
        self.control.log("limit", job=job["id"], token=job["token_id"], reason=text)

    def _note(self, job: dict, text: str) -> None:
        """A line of runthere's own in a job's output."""
        with contextlib.suppress(OSError):
            with open(self.directory(job["id"]) / "output.log", "a+b") as log:
                separator = b""
                if log.seek(0, os.SEEK_END):
                    log.seek(-1, os.SEEK_END)
                    if log.read(1) != b"\n":
                        separator = b"\n"
                log.write(separator + f"runthere: {text}\n".encode("utf-8", "backslashreplace"))

    def _changes_made(self, job: dict) -> dict | None:
        """The counts of what the job changed; None if they could not be worked out."""
        already = job["id"] in self.cancel_requested  # that was what ended the job

        def cancelled() -> bool:
            return self.closing or (not already and job["id"] in self.cancel_requested)

        try:
            return results.counts(results.scan(self.directory(job["id"]), cancelled))
        except Exception:  # whatever the job left behind, its outcome stands
            return None

    def _already_there(self, work: Path) -> int | None:
        """What a retained workspace holds before its job starts: for the size limit only what
        the job adds counts, or one big leftover would stop every later job. None for a fresh
        folder, which holds only what was uploaded."""
        if not self.limits.job_disk_mb:
            return None
        return bounds.folder_bytes(work, stop=lambda: self.closing)

    def _supervise(self, job: dict, process: subprocess.Popen, stopped: list,
                   work: Path, already: int | None = None) -> str | None:
        """Wait for the job, stopping it if asked to or past a limit. Returns why it
        was stopped, and adds what to tell about a limit to `stopped`. `already` is what a
        retained workspace held when the job started."""
        allowed, most = job["timeout"], self.limits.max_timeout
        capped = bool(most) and (not allowed or most < allowed)
        allowed = most if capped else allowed
        deadline = time.monotonic() + allowed if allowed else None
        check_revoked = time.monotonic() + 1
        check_free = time.monotonic() + FREE_SECONDS
        check_size = time.monotonic() + DISK_SECONDS
        while process.poll() is None:
            if time.monotonic() > check_revoked:
                check_revoked = time.monotonic() + 1
                # Expiry lets a running job finish; revocation does not.
                if not self.exists(job["token_id"]):
                    self.cancel_requested.add(job["id"])
            outcome = None
            if job["id"] in self.cancel_requested or self.closing:
                outcome = "cancelled"
            elif deadline and time.monotonic() > deadline:
                outcome = "timeout"
                if capped:
                    stopped.append(f"stopped: the worker's owner allows a job at most {most} s")
            if not outcome and time.monotonic() > check_free:
                check_free = time.monotonic() + FREE_SECONDS
                if self.disk_low():
                    outcome = "failed"
                    stopped.append(f"stopped: the worker's disk has less than "
                                   f"{self.limits.min_free_mb} MB free, which its owner keeps free")
            if not outcome and self.limits.job_disk_mb and time.monotonic() > check_size:
                began = time.monotonic()

                def interrupted() -> bool:
                    """A cancel, a timeout, a revocation or the job's end must not wait for a scan."""
                    return (job["id"] in self.cancel_requested or self.closing
                            or not self.exists(job["token_id"])
                            or process.poll() is not None
                            or bool(deadline and time.monotonic() > deadline))

                used = bounds.folder_bytes(work, stop=interrupted)
                # A large tree takes long to measure: then look less often.
                check_size = time.monotonic() + max(DISK_SECONDS, 20 * (time.monotonic() - began))
                if interrupted():
                    continue  # the loop handles why; a partial total says nothing about the limit
                grown = max(0, used - (already or 0))
                if grown > self.limits.job_disk_mb << 20:
                    outcome = "failed"
                    verb = "took" if already is None else "grew by"
                    stopped.append(f"stopped: the job's folder {verb} "
                                   f"{grown >> 20} MB, over the {self.limits.job_disk_mb} MB the "
                                   "worker's owner allows")
            if outcome:
                self._terminate(job, process)
                return outcome
            time.sleep(0.1)
        return None

    def _terminate(self, job: dict, process: subprocess.Popen) -> None:
        """Ask everything the job started to end; `_clean_up` kills what does not."""
        if self.docker_image and self.docker:
            self._docker_cleanup(["stop", "-t", "5", f"runthere-{job['id']}"])
        processes.send(processes.of_job(job["id"], process.pid), signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if process.poll() is not None and not processes.of_job(job["id"], process.pid):
                return
            time.sleep(0.1)

    def _clean_up(self, job: dict, process: subprocess.Popen) -> bool:
        """Stop anything the job left running in the background; whether there was any."""
        found = bool(processes.of_job(job["id"], process.pid))
        processes.kill_job(job["id"], process.pid)
        if self.docker_image and self.docker:
            self._docker_cleanup(["rm", "-f", f"runthere-{job['id']}"])
        return found


def env_file_problem(settings: dict) -> str | None:
    """Why these variables cannot be handed to Docker in a file, or None."""
    for name, value in settings.items():
        if "\n" in value or "\r" in value:
            return f"with Docker, the value of {name} cannot contain a line break"
        if len(f"{name}={value}".encode("utf-8", "surrogatepass")) > MAX_ENV_LINE:
            return f"with Docker, the value of {name} is too long (the limit is 64 KB)"
    return None


def _write_env_file(path: Path, settings: dict) -> None:
    """What `docker run --env-file` reads: one KEY=VALUE per line, taken literally."""
    problem = env_file_problem(settings)
    if problem:
        raise RunthereError(problem)
    text = "".join(f"{name}={value}\n" for name, value in settings.items())
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(text.encode("utf-8", "surrogateescape"))
