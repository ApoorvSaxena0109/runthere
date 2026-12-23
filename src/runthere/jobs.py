"""The job queue and process supervision on the worker."""

from __future__ import annotations

import contextlib
import os
import queue
import secrets
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

from .store import private_dir, read_json, write_json

FINISHED = frozenset({"succeeded", "failed", "cancelled", "timeout", "lost"})

# Jobs get a working environment, not the worker owner's API keys and secrets.
ENV_NAMES = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "TZ",
             "LD_LIBRARY_PATH", "VIRTUAL_ENV", "HF_HOME"}
ENV_PREFIXES = ("LC_", "CUDA_", "NVIDIA_", "CONDA_", "XDG_")


class Busy(Exception):
    pass


class JobManager:
    def __init__(self, root: Path, cache_root: Path, slots: int = 1,
                 docker_image: str | None = None, docker_gpus: bool = False,
                 is_active=lambda token_id: True, exists=lambda token_id: True):
        self.root = private_dir(root)
        self.cache_root = private_dir(cache_root)
        self.slots = slots
        self.docker_image = docker_image
        self.docker_gpus = docker_gpus
        self.is_active = is_active
        self.exists = exists
        self.lock = threading.RLock()
        self.pending: queue.Queue = queue.Queue()
        self.cancel_requested: set[str] = set()
        self.closing = False
        self.jobs = self._load()
        self.threads = [threading.Thread(target=self._work, daemon=True) for _ in range(slots)]
        for thread in self.threads:
            thread.start()

    def _load(self) -> dict:
        jobs = {}
        for path in self.root.glob("*/job.json"):
            job = read_json(path, None)
            if job:
                if job["state"] not in FINISHED:
                    if job["state"] == "running" and shutil.which("docker"):
                        # A container can outlive a crashed server.
                        subprocess.run(["docker", "rm", "-f", f"runthere-{job['id']}"],
                                       capture_output=True)
                    job.update(state="lost", finished=time.time())
                    write_json(path, job)
                jobs[job["id"]] = job
        return jobs

    def directory(self, job_id: str) -> Path:
        return self.root / job_id

    def _update(self, job: dict, **changes) -> None:
        with self.lock:
            job.update(changes)
            write_json(self.directory(job["id"]) / "job.json", job)

    def active_count(self) -> int:
        with self.lock:
            return sum(1 for job in self.jobs.values() if job["state"] not in FINISHED)

    def busy(self) -> bool:
        return self.active_count() >= self.slots

    def submitted(self, token_id: str, submit_id: str) -> dict | None:
        """The job this submission already made, if the reply to it was lost."""
        return next((job for job in self.list(token_id) if job.get("submit_id") == submit_id), None)

    def unfinished(self, token_id: str) -> list[dict]:
        return [job for job in self.list(token_id) if job["state"] not in FINISHED]

    def twin(self, token_id: str, command: list[str], env: dict, timeout: int | None,
             digest: str) -> dict | None:
        """An unfinished job that would do exactly the same."""
        wanted = (command, env, timeout, digest)
        for job in self.unfinished(token_id):
            if (job["id"] not in self.cancel_requested
                    and (job["command"], job["env"], job["timeout"], job.get("digest")) == wanted):
                return job
        return None

    def create(self, token_id: str, command: list[str], env: dict,
               timeout: int | None, reject_if_busy: bool, **details) -> dict:
        with self.lock:
            if reject_if_busy and self.busy():
                raise Busy("the worker is busy")
            job = {
                "id": secrets.token_hex(6), "token_id": token_id, "command": command,
                "env": env, "timeout": timeout, "state": "uploading",
                "created": time.time(), "started": None, "finished": None, "exit_code": None,
                **details,
            }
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
        with self.lock:
            if job["state"] != "uploading":  # cancelled while the upload was arriving
                return
            with contextlib.suppress(OSError):  # disk full: run it anyway, from memory
                self._update(job, state="queued")
        self.pending.put(job["id"])

    def get(self, job_id: str, token_id: str) -> dict | None:
        job = self.jobs.get(job_id)
        return job if job and job["token_id"] == token_id else None

    def list(self, token_id: str) -> list[dict]:
        with self.lock:
            mine = [job for job in self.jobs.values() if job["token_id"] == token_id]
        return sorted(mine, key=lambda job: job["created"])

    def cancel(self, job: dict) -> None:
        with self.lock:
            if job["state"] in FINISHED:
                return
            self.cancel_requested.add(job["id"])
            if job["state"] != "running":
                self._update(job, state="cancelled", finished=time.time())

    def remove(self, job_id: str) -> None:
        with self.lock:
            self.jobs.pop(job_id, None)
        shutil.rmtree(self.directory(job_id), ignore_errors=True)

    def purge(self, older_than_days: float) -> None:
        cutoff = time.time() - older_than_days * 86400
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            if job["state"] in FINISHED and (job["finished"] or job["created"]) < cutoff:
                self.remove(job["id"])

    def shutdown(self) -> None:
        self.closing = True
        for thread in self.threads:
            thread.join(timeout=10)

    def _work(self) -> None:
        while not self.closing:
            try:
                job_id = self.pending.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._process(job_id)
            except Exception as exc:  # a broken job must not take the queue down
                self._fail(job_id, exc)

    def _process(self, job_id: str) -> None:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["state"] != "queued":
                return
            if not self.is_active(job["token_id"]):
                self._update(job, state="cancelled", finished=time.time())
                return
            self._update(job, state="running", started=time.time())
        self._run(job)

    def _fail(self, job_id: str, exc: Exception) -> None:
        job = self.jobs.get(job_id)
        if not job:
            return
        try:
            with open(self.directory(job_id) / "output.log", "a") as log:
                log.write(f"runthere: could not run the job: {exc}\n")
            self._update(job, state="failed", exit_code=127, finished=time.time())
        except OSError:  # for example a full disk; keep the state right in memory
            job.update(state="failed", exit_code=127, finished=time.time())

    def _command(self, job: dict) -> tuple[list[str], dict]:
        work = self.directory(job["id"]) / "work"
        cache = private_dir(self.cache_root / job["token_id"])
        environment = {
            key: value for key, value in os.environ.items()
            if key in ENV_NAMES or key.startswith(ENV_PREFIXES)
        }
        job_env = {"PYTHONUNBUFFERED": "1", "RUNTHERE_JOB_ID": job["id"], **job["env"]}

        if not self.docker_image:
            environment.update({"RUNTHERE_CACHE": str(cache), **job_env})
            return job["command"], environment

        argv = [
            "docker", "run", "--rm", "--init", "--name", f"runthere-{job['id']}",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
            "-v", f"{work}:/work", "-w", "/work", "-v", f"{cache}:/cache",
            "-e", "HOME=/tmp", "-e", "RUNTHERE_CACHE=/cache",
        ]
        if self.docker_gpus:
            argv += ["--gpus", "all"]
        for key, value in job_env.items():
            argv += ["-e", f"{key}={value}"]
        return argv + [self.docker_image, *job["command"]], dict(os.environ)

    def _run(self, job: dict) -> None:
        argv, environment = self._command(job)
        directory = self.directory(job["id"])
        with open(directory / "output.log", "ab") as log:
            process = subprocess.Popen(
                argv, cwd=directory / "work", env=environment, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )

        try:
            outcome = self._supervise(job, process)
        finally:
            self._clean_up(job, process)
        code = process.wait()
        state = outcome or ("succeeded" if code == 0 else "failed")
        self._update(job, state=state, exit_code=code, finished=time.time())

    def _supervise(self, job: dict, process: subprocess.Popen) -> str | None:
        """Wait for the job, stopping it if asked to. Returns why it was stopped."""
        deadline = time.monotonic() + job["timeout"] if job["timeout"] else None
        check_revoked = time.monotonic() + 1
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
            if outcome:
                self._terminate(job, process)
                return outcome
            time.sleep(0.1)
        return None

    def _terminate(self, job: dict, process: subprocess.Popen) -> None:
        if self.docker_image:
            subprocess.run(["docker", "stop", "-t", "5", f"runthere-{job['id']}"], capture_output=True)
        _signal_group(process, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _signal_group(process, signal.SIGKILL)

    def _clean_up(self, job: dict, process: subprocess.Popen) -> None:
        # Stop anything the job left running in the background.
        _signal_group(process, signal.SIGKILL)
        if self.docker_image:
            subprocess.run(["docker", "rm", "-f", f"runthere-{job['id']}"], capture_output=True)


def _signal_group(process: subprocess.Popen, signum: int) -> None:
    try:
        os.killpg(process.pid, signum)
    except (ProcessLookupError, PermissionError):
        pass
