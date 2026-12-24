# file: src/runthere/workspace.py
# description: the folder that `run --workspace` keeps for a project on the worker
# reference: jobs.py, results.py

"""One folder per project and client, at a path that does not change, for builds that
reuse what they made last time.

While a job runs, the folder is `server/workspaces/<store>/<key>/work`. Afterwards it
is moved into that job's own folder, so that its results are read like any other's,
and the next run of the project moves it back and brings the uploaded files up to
date. Whatever else jobs made in it stays.

What a job left here is hostile: it can plant links that point anywhere, and a job in
Docker must not get the worker to write through one. So every folder on the way is
opened without following links, and nothing else runs in the folder meanwhile.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import time
from pathlib import Path

from .store import private_dir, read_json, write_json

KEY = re.compile(r"[0-9a-f]{32}")  # a hash the client makes of its project's folder
STATE = "state.json"  # the job whose folder holds the workspace, and what was put there
_FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def supported() -> bool:
    """Not on Windows, where the worker is not supported."""
    return {os.open, os.stat, os.mkdir, os.unlink, os.rename, os.rmdir} <= os.supports_dir_fd


def _is_folder(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _status(name: str, folder: int):
    try:
        return os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _enter(name: str, folder: int, create: bool = True) -> int | None:
    """The folder `name` in `folder`. Whatever else a job left under that name goes,
    if `create`; otherwise the answer is None."""
    info = _status(name, folder)
    if info and not stat.S_ISDIR(info.st_mode):
        if not create:
            return None
        os.unlink(name, dir_fd=folder)
        info = None
    if info is None:
        if not create:
            return None
        os.mkdir(name, dir_fd=folder)
    elif info.st_mode & stat.S_IRWXU != stat.S_IRWXU:  # a job made it read-only
        os.chmod(name, stat.S_IMODE(info.st_mode) | stat.S_IRWXU, dir_fd=folder)
    return os.open(name, _FOLDER, dir_fd=folder)


@contextlib.contextmanager
def _parent(root: int, path: str, create: bool = True):
    """The folder that `path` belongs in, under the open folder `root`, or None."""
    current = os.dup(root)
    try:
        for part in path.split("/")[:-1]:
            below = _enter(part, current, create)
            if below is None:
                yield None
                return
            os.close(current)
            current = below
        yield current
    finally:
        os.close(current)


def _remove_old(root: int, path: str) -> None:
    """A file that was uploaded before and no longer is part of the project."""
    name = path.rsplit("/", 1)[-1]
    with _parent(root, path, create=False) as folder:
        if folder is None:
            return
        info = _status(name, folder)
        if info and not stat.S_ISDIR(info.st_mode):
            os.unlink(name, dir_fd=folder)
    parts = path.split("/")[:-1]
    while parts:  # and the folders that leaves empty
        with _parent(root, "/".join(parts), create=False) as folder:
            try:
                if folder is None:
                    return
                os.rmdir(parts[-1], dir_fd=folder)
            except OSError:
                return
        parts.pop()


def _merge(fresh: Path, target: Path, record: list, before: list, delete) -> list:
    """Bring `target` up to date with the upload in `fresh`. Returns the new record.

    A file that is as it was uploaded last time is left alone, so a build sees it as
    old. One that changed gets the time of this machine, not of the client's clock,
    or it could look older than what was built from it.
    """
    previous = {path: (size, digest, mtime) for path, size, digest, mtime in before}
    now, updated = time.time_ns(), []
    mode = os.lstat(target).st_mode
    os.chmod(target, stat.S_IMODE(mode) | stat.S_IRWXU)
    root = os.open(target, _FOLDER)
    try:
        current = {entry[0] for entry in record}
        for path in previous.keys() - current:  # first: a new name may differ in case only
            _remove_old(root, path)
        for path, size, digest, mtime_ns in record:
            name = path.rsplit("/", 1)[-1]
            with _parent(root, path) as folder:
                info, old = _status(name, folder), previous.get(path)
                wanted = stat.S_IMODE(os.lstat(fresh / path).st_mode)
                if (old and info and stat.S_ISREG(info.st_mode) and old[1] == digest
                        and (info.st_size, info.st_mtime_ns) == (old[0], old[2])):
                    if stat.S_IMODE(info.st_mode) != wanted:
                        os.chmod(name, wanted, dir_fd=folder)
                    updated.append([path, size, digest, old[2]])
                    continue
                if info and stat.S_ISDIR(info.st_mode):
                    delete(target / path)  # every folder above it was just checked
                os.rename(fresh / path, name, dst_dir_fd=folder)
                os.utime(name, ns=(now, now), dir_fd=folder)
                updated.append([path, size, digest, _status(name, folder).st_mtime_ns])
        for current_folder, folders, _ in os.walk(fresh):  # folders that were uploaded empty
            for name in folders:
                path = (Path(current_folder) / name).relative_to(fresh).as_posix()
                with _parent(root, path + "/."):  # which makes `path` itself
                    pass
    finally:
        os.close(root)
    return updated


def prepare(base: Path, jobs_root: Path, job_id: str, delete) -> tuple[Path, str | None]:
    """Make the workspace ready for a job whose upload is in its `work` folder.

    Returns the folder to run in, and the ID of the earlier job whose folder the
    workspace was taken out of, if it was.
    """
    private_dir(base.parent.parent)
    private_dir(base.parent)
    private_dir(base)
    stable, fresh = base / "work", jobs_root / job_id / "work"
    try:
        state = read_json(base / STATE, {})
        holder, before = str(state["job"]), state["files"]
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        holder, before = "", []
    taken = None
    if not _is_folder(stable):
        with contextlib.suppress(FileNotFoundError):
            stable.unlink()  # a link or a file that a job put in its place
        parked = jobs_root / holder / "work"
        if re.fullmatch(r"[0-9a-f]{12}", holder) and holder != job_id and _is_folder(parked):
            os.rename(parked, stable)
            taken = holder
    try:
        record = read_json(jobs_root / job_id / "files.json", [])
        if _is_folder(stable):
            record = _merge(fresh, stable, record, before, delete)
            write_json(jobs_root / job_id / "files.json", record, compact=True)
            shutil.rmtree(fresh)
        else:  # the first run, or the earlier one's files were deleted
            os.rename(fresh, stable)
        write_json(base / STATE, {"job": job_id, "files": record}, compact=True)
    except BaseException:
        if taken:  # the earlier job gets its folder back, so it is shown and purged
            with contextlib.suppress(OSError):
                park(base, jobs_root / taken)
        raise
    return stable, taken


def park(base: Path, job_folder: Path) -> None:
    """Move the workspace into the folder of the job that just used it."""
    stable, parked = base / "work", job_folder / "work"
    if os.path.lexists(stable) and not os.path.lexists(parked):
        os.rename(stable, parked)
