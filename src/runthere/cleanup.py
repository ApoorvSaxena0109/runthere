# file: src/runthere/cleanup.py
# description: `runthere worker clean` and `worker reset`, which delete the worker's files
# reference: owner.py, jobs.py, blobs.py

"""What the owner can delete on a worker: `clean` frees disk space, `reset` forgets everyone.

Both say what would go and delete nothing before a yes. Like the other `worker`
commands they act on files only, so there is no network way to reach them.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import RunthereError, blobs, owner, processes, security
from .auth import WorkerAuth
from .jobs import DOCKER_CLEANUP_SECONDS, FINISHED, _delete, find_docker

RECENT_SECONDS = 60  # a partial upload this new may still be arriving


def _interactive() -> bool:
    return sys.stdin is not None and sys.stdin.isatty()


def _ask(prompt: str) -> str:
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return input()
    except EOFError:
        owner._say()
        return ""


def _agreed(args, verb: str) -> bool:
    if args.yes:
        return True
    if not _interactive():
        raise RunthereError(f"{verb} needs a person to agree, so nothing was deleted: run this "
                            "in a terminal, or add --yes if you have decided already")
    owner._say()
    if _ask(f"Type yes to {verb}: ").strip() == "yes":
        return True
    owner._say("Nothing was deleted.")
    return False


@dataclass
class Survey:
    """What `clean` would delete, and what it has to leave."""

    jobs: dict = field(default_factory=dict)  # job ID -> bytes
    caches: dict = field(default_factory=dict)  # path under the worker's folder -> bytes
    uploads: dict = field(default_factory=dict)  # path -> bytes
    kept: list = field(default_factory=list)  # IDs of jobs that are left alone
    complete: bool = True
    damaged: list = field(default_factory=list)  # damaged records that are safe to remove

    def empty(self) -> bool:
        return not (self.jobs or self.caches or self.uploads)


def _entries(folder: Path) -> list:
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _measure(found: Survey, path: Path, deadline: float) -> int:
    size, complete = owner.disk_usage(path, deadline)
    found.complete = found.complete and complete
    return size


def survey(control: owner.Control, serving: bool, keep_cache: bool = False) -> Survey:
    """Finished jobs, caches no unfinished job uses, and uploaded contents.
    `keep_cache` leaves the caches and the workspaces."""
    directory, found = control.directory, Survey()
    auth = WorkerAuth(directory)
    damaged: set[str] = set()
    records = control.job_records(damaged=damaged)
    deadline = time.monotonic() + owner.DISK_SECONDS
    in_use: set = set()
    active = control.active_jobs() if serving else set()
    wanted = {(str(record.get("store") or record.get("token_id")), record.get("workspace"))
              for record in records.values()
              if record["state"] not in FINISHED and record.get("workspace")}
    for folder in _entries(directory / "jobs"):
        job_id = folder.name
        if not owner.JOB_ID.fullmatch(job_id) or folder.is_symlink() or not folder.is_dir():
            continue
        record = records.get(job_id)
        if serving:  # preserve a new folder and any damaged record that may belong to a live job
            keep = ((active is None and job_id in damaged) or
                    (active is not None and job_id in active) or
                    (record is None and job_id not in damaged) or
                    (record is not None and record["state"] not in FINISHED))
        elif record is None or record["state"] not in FINISHED:
            keep = bool(owner.leftovers(job_id, record or {"state": "running"}))
        else:
            keep = False
        if job_id in damaged and not keep:
            found.damaged.append(job_id)
        if not keep:
            holds = record and record.get("holds") and not record.get("taken_by")
            next_one = holds and serving and (  # a waiting job is about to take it over
                str(record.get("store") or record.get("token_id")), record.get("workspace")
            ) in wanted
            if not (next_one or (keep_cache and holds)):
                found.jobs[job_id] = _measure(found, folder, deadline)
            continue
        found.kept.append(job_id)
        if record:
            token_id = str(record.get("token_id"))
            in_use.add(str(record.get("store") or auth.store_of(token_id)))
    if not keep_cache:
        for cache in _entries(directory / "cache"):
            if cache.name not in in_use:
                found.caches[f"cache/{cache.name}"] = _measure(found, cache, deadline)
        for kept in _entries(directory / "workspaces"):  # what a crash left out of a job
            for folder in _entries(kept):
                if kept.name not in in_use and os.path.lexists(folder / "work"):
                    name = f"workspaces/{kept.name}/{folder.name}"
                    found.caches[name] = _measure(found, folder, deadline)
    recent = time.time() - RECENT_SECONDS
    for store in _entries(directory / "blobs"):
        for path in [*store.glob("??/*"), *store.glob("tmp-*")]:
            try:
                info = os.lstat(path)
            except OSError:
                continue
            arriving = path.name.startswith("tmp-") or (path.name.endswith(".part")
                                                        and info.st_mtime > recent)
            if not (serving and arriving):
                found.uploads[path] = info.st_size
    return found


def _sizes(found: Survey) -> int:
    return sum(sum(part.values()) for part in (found.jobs, found.caches, found.uploads))


def _many(number: int, one: str) -> str:
    return f"{number} {one}" if number == 1 else f"{number} {one}s"


def _lines(found: Survey) -> list:
    finished = {job_id: size for job_id, size in found.jobs.items()
                if job_id not in found.damaged}
    damaged = {job_id: found.jobs[job_id] for job_id in found.damaged}
    rows = [(_many(len(finished), "finished job") + " (files, results, output and workspaces)",
             finished),
            (_many(len(damaged), "damaged job") + " (record cannot be read)", damaged),
            (_many(len(found.caches), "job cache") + " ($RUNTHERE_CACHE)", found.caches),
            (_many(len(found.uploads), "uploaded file") + " kept for later runs", found.uploads)]
    return [f"  {owner.size(sum(part.values())):>10}  {text}" for text, part in rows if part]


def _remove_job(folder: Path) -> bool:
    """The record goes last: while anything is left the job stays known."""
    for entry in _entries(folder):
        if entry.name != "job.json" and not _delete(entry):
            return False
    return _delete(folder)


def _lock(directory: Path):
    """Hold `serve`'s own lock, so that no worker starts while files are deleted."""
    handle = open(directory / "serve.lock", "a")
    if not owner.acquire_serve_lock(handle):
        handle.close()
        raise RunthereError("a worker started meanwhile, so nothing was deleted; run this again")
    return handle


def cmd_clean(args) -> int:
    owner._refuse_in_job("clean")
    control = owner._control()
    serving = control.is_serving()
    shown = survey(control, serving, args.keep_cache)
    if shown.kept:
        owner._say(f"Left alone: {_many(len(shown.kept), 'job')} still running or queued, "
                   "with the cache it uses.")
    if shown.empty():
        owner._say("Nothing to clean.")
        return 0
    owner._say("This deletes on this computer:")
    for line in _lines(shown):
        owner._say(line)
    for job_id in shown.damaged:
        owner._say(f"    job {job_id}")
    at_least = "" if shown.complete else "at least "
    owner._say(f"Together {at_least}{owner.size(_sizes(shown))}. Results that were not downloaded "
               "are lost. Tokens, pairings and the log stay.")
    if not _agreed(args, "delete"):
        return 125

    # While a worker serves, it is paused, so that nothing new reads what is being deleted.
    lock = None if serving else _lock(control.directory)
    paused_here = serving and control.pause_for_cleaning()
    failed, freed, uncounted = [], 0, {}
    try:
        now = survey(control, serving, args.keep_cache)  # only what was shown and is still unused
        for job_id in sorted(shown.jobs.keys() & now.jobs.keys()):
            if _remove_job(control.directory / "jobs" / job_id):
                freed += shown.jobs[job_id]
            else:
                failed.append(f"job {job_id}")
        for name in sorted(shown.caches.keys() & now.caches.keys()):
            if _delete(control.directory / name):
                freed += shown.caches[name]
            else:
                failed.append(name)
        for path in sorted(shown.uploads.keys() & now.uploads.keys()):
            if _delete(path):
                freed += shown.uploads[path]
                store = path.relative_to(control.directory / "blobs").parts[0]
                uncounted[store] = uncounted.get(store, 0) + blobs._charge(shown.uploads[path])
            else:
                failed.append(path.name)
    finally:
        if serving:
            control.note_cleaned(uncounted)
            if paused_here:
                control.resume_after_cleaning()
        else:
            lock.close()
    control.log("clean", reason=f"freed {owner.size(freed)}")
    owner._say(f"Freed {owner.size(freed)}.")
    if failed:
        owner._say(f"Could not delete all of: {', '.join(failed[:10])}. Files a container made "
                   "as another user need that user to remove them.")
        return 125
    return 0


def _stop_leftovers(control: owner.Control) -> None:
    """Stop what a worker that crashed or was killed left running, as `serve` would."""
    docker = find_docker()
    for job_id, record in control.unfinished().items():
        pids = owner.leftovers(job_id, record)
        if pids:
            session = record.get("pid") if record.get("pid") in pids else None
            processes.kill_job(job_id, session)
        if record.get("state") == "running" and docker:
            try:
                subprocess.run([docker, "rm", "-f", f"runthere-{job_id}"], capture_output=True,
                               timeout=DOCKER_CLEANUP_SECONDS)
            except (OSError, subprocess.SubprocessError) as exc:
                owner._say(f"Docker did not stop the container of job {job_id}; going on "
                           f"({exc}). Check it later with `docker ps`.")


def cmd_reset(args) -> int:
    owner._refuse_in_job("reset")
    control = owner._control()
    directory = control.directory
    auth = WorkerAuth(directory)
    tokens = auth.list_tokens()
    unfinished = control.unfinished()
    total, deadline, complete = 0, time.monotonic() + owner.DISK_SECONDS, True
    for name in ("jobs", "workspaces", "cache", "blobs"):
        size, counted = owner.disk_usage(directory / name, deadline)
        total, complete = total + size, complete and counted
    jobs = sum(1 for folder in _entries(directory / "jobs") if owner.JOB_ID.fullmatch(folder.name))

    owner._say("Reset makes this computer forget everyone it was shared with:")
    owner._say(f"  revoke {_many(len(tokens), 'token')} and close any open pairing code")
    if unfinished and control.is_serving():
        owner._say(f"  cancel {_many(len(unfinished), 'job')} that "
                   f"{'is' if len(unfinished) == 1 else 'are'} running or queued")
    if control.is_serving():
        owner._say("  stop the worker")
    owner._say("  replace the certificate: every computer has to pair again")
    at_least = "" if complete else "at least "
    owner._say(f"  delete {_many(jobs, 'job')} with their results, the caches and the uploaded "
               f"files ({at_least}{owner.size(total)})")
    owner._say("The event log, a pause and an installed background service stay.")
    if not _agreed(args, "reset"):
        return 125

    if control.is_serving() and (owner.cmd_stop(args) or control.is_serving()):
        raise RunthereError("the worker did not stop, so nothing was deleted or revoked. If a "
                            "background service restarts it:  runthere service remove")
    lock = _lock(directory)
    failed = []
    try:
        auth.forget_all()  # access ends first, whatever happens after
        _stop_leftovers(control)
        for name in ("cert.pem", "key.pem"):
            with contextlib.suppress(FileNotFoundError):
                (directory / name).unlink()
        fingerprint = security.ensure_certificate(directory)[2]
        for name in ("jobs", "workspaces", "cache", "blobs"):
            for entry in _entries(directory / name):
                if not _delete(entry):
                    failed.append(f"{name}/{entry.name}")
        control.take_cancel_requests()
        control.clear_stop()
    finally:
        lock.close()
    control.log("reset", reason=f"revoked {_many(len(tokens), 'token')}")
    owner._say(f"Reset. New certificate fingerprint: {fingerprint[:16]}...")
    again = ("Start the background service again (`runthere service status` shows how)"
             if owner.service_file() else "Start the worker with `runthere serve`")
    owner._say(f"{again}, then pair each computer again.")
    if failed:
        owner._say(f"Could not delete all of: {', '.join(failed[:10])}. Files a container made "
                   "as another user need that user to remove them.")
        return 125
    return 0
