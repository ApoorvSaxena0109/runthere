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
import hashlib
import os
import re
import secrets
import shutil
import stat
import time
from pathlib import Path

from .manifest import tag
from .store import private_dir, read_json, write_json

KEY = re.compile(r"[0-9a-f]{32}")  # a hash the client makes of its project's folder
STATE = "state.json"  # the job whose folder holds the workspace, and what was put there
LEFT_OUT = "left_out.json"  # in a job's folder: what the ignore rules kept from its upload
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


def _remove_old_folder(root: int, path: str) -> None:
    """Remove an uploaded folder that is gone, only if the worker's copy is empty."""
    with _parent(root, path, create=False) as folder:
        if folder is not None:
            with contextlib.suppress(OSError):
                os.rmdir(path.rsplit("/", 1)[-1], dir_fd=folder)


def _listed(path: str, left_out: set) -> bool:
    """Whether the client still has `path` and its ignore rules exclude it, by name or
    with a folder above it, which ends in a slash there. `left_out` holds tags of names."""
    return tag(path) in left_out or any(tag(path[:end + 1]) in left_out
                                        for end, char in enumerate(path) if char == "/")


def _untouched(root: int, path: str, size: int, mtime_ns: int) -> bool:
    """Whether `path` is still the file that was uploaded."""
    with _parent(root, path, create=False) as folder:
        info = None if folder is None else _status(path.rsplit("/", 1)[-1], folder)
    return bool(info and stat.S_ISREG(info.st_mode)
                and (info.st_size, info.st_mtime_ns) == (size, mtime_ns))


def _recase(root: int, current: set) -> None:
    """On a disk that takes names differing in capitals for one, a folder that the project
    now spells otherwise keeps its old capitals if something that a job made kept it there,
    such as `__pycache__`, and a file that a job renamed that way keeps the job's. Give
    both the project's. The disk is asked, not the last upload: a name may not have been
    part of that one."""
    folders = {"/".join(parts[:end]) for parts in (path.split("/") for path in current)
               for end in range(1, len(parts))}
    listed: dict[str, set] = {}
    for path in sorted(folders | current, key=lambda path: path.count("/")):  # outer first
        above, _, name = path.rpartition("/")
        with _parent(root, path, create=False) as folder:
            if folder is None:
                continue
            if above not in listed:
                listed[above] = set(os.listdir(folder))
            found = None if name in listed[above] else _status(name, folder)
            kind = stat.S_ISDIR if path in folders else stat.S_ISREG
            if not (found and kind(found.st_mode)):
                continue  # spelled alike, or not there
            for old_name in listed[above]:
                if old_name.casefold() != name.casefold():
                    continue
                old = _status(old_name, folder)
                if old and (old.st_dev, old.st_ino) == (found.st_dev, found.st_ino):
                    aside = f".runthere-recase-{secrets.token_hex(8)}"  # one step may not do
                    os.rename(old_name, aside, src_dir_fd=folder, dst_dir_fd=folder)
                    os.rename(aside, name, src_dir_fd=folder, dst_dir_fd=folder)
                    break


def _holds(name: str, folder: int, info, size: int, digest: str) -> bool:
    """Whether what a job left under `name` already has the uploaded content."""
    if not (info and stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size):
        return False
    try:
        fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0), dir_fd=folder)
    except OSError:
        return False
    hasher = hashlib.sha256()
    with os.fdopen(fd, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest() == digest


def _merge(fresh: Path, target: Path, record: list, before: list, delete, made: set,
           used: int, left_out: set, kept: dict, dirs: set, before_dirs: set) -> list:
    """Bring `target` up to date with the upload in `fresh`. Returns the new record.

    Build tools go by times, so these say what is newer than what:

    - A file that is as it was uploaded last time, or that already holds the uploaded
      content (an output that was downloaded), keeps its time.
    - One that changed on the client gets the time of this machine, not of the client's
      clock, or it could look older than what was built from it.
    - One that a job changed and that goes back to what it was is newer than what was
      built before `used`, when the last job ended, but older than what changed on the
      client.

    A file that was uploaded last time and is not now is removed, unless the ignore
    rules have excluded it since (`left_out`): then it stays, and is not in the new record.
    `kept` holds those that no job has changed since, as they were uploaded; it is updated.
    Folders removed from the project are removed only if still empty and not ignored.

    `made` holds the paths that a job made before they were ever uploaded, and that
    the client has since only downloaded; it is updated. When a job changes one of
    these again, the job's version stays: it may be an output or a source that jobs
    write, and no time on the client's older copy would be right for both. One that a
    job deleted or replaced by something else goes back with the very time it had.
    """
    previous = {path: (size, digest, mtime) for path, size, digest, mtime in before}
    now, updated = time.time_ns(), []
    # A second before now, for tools that compare whole seconds, where that is possible.
    earlier = min(now - 1, max(now - 1_000_000_000, used + 1_000_000))
    mode = os.lstat(target).st_mode
    os.chmod(target, stat.S_IMODE(mode) | stat.S_IRWXU)
    root = os.open(target, _FOLDER)
    try:
        current = {entry[0] for entry in record}
        for path in previous.keys() - current:  # first: a new name may differ in case only
            if not _listed(path, left_out):
                _remove_old(root, path)
        for path in sorted(before_dirs - dirs, key=lambda path: path.count("/"), reverse=True):
            if not _listed(path + "/", left_out):
                _remove_old_folder(root, path)
        for path in current & kept.keys():  # uploaded again: the user's file, as before
            previous.setdefault(path, kept[path])
        kept.update(previous)
        for path, (size, _, mtime_ns) in list(kept.items()):
            if (path in current or not _listed(path, left_out)
                    or not _untouched(root, path, size, mtime_ns)):
                del kept[path]
        _recase(root, current)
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
                if info and old is None:
                    made.add(path)
                # A job's own newer version of the same content, not an older one it copied.
                if ((old is None or old[1] == digest or (info and info.st_mtime_ns > old[2]))
                        and _holds(name, folder, info, size, digest)):
                    if stat.S_IMODE(info.st_mode) != wanted:
                        os.chmod(name, wanted, dir_fd=folder)
                    updated.append([path, size, digest, info.st_mtime_ns])
                    continue
                changed_here = old is None or old[1] != digest  # or new
                changed_there = info is not None and not (
                    old and (info.st_size, info.st_mtime_ns) == (old[0], old[2]))
                if path in made and not changed_here and info and stat.S_ISREG(info.st_mode):
                    updated.append([path, size, digest, old[2]])  # listed as modified
                    continue
                if changed_here and not changed_there:
                    made.discard(path)  # edited on the client: its own file from now on
                if path in made and not changed_here:
                    stamp = old[2]
                elif path in made or not changed_here:
                    stamp = earlier
                else:
                    stamp = now
                if changed_here:  # not what the last job left: the user's own from now on
                    made.discard(path)
                if info and stat.S_ISDIR(info.st_mode):
                    delete(target / path)  # every folder above it was just checked
                os.rename(fresh / path, name, dst_dir_fd=folder)
                os.utime(name, ns=(stamp, stamp), dir_fd=folder)
                updated.append([path, size, digest, _status(name, folder).st_mtime_ns])
        for path in sorted(dirs):  # also make folders that were uploaded empty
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
        before_dirs = set(state.get("dirs", []))
        made = set(state.get("made", []))
        kept = {path: tuple(entry) for path, *entry in state.get("kept", [])}
        used = os.stat(base / STATE).st_mtime_ns  # `park` sets it when a job ends
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        holder, before, made, used, kept = "", [], set(), 0, {}
        before_dirs = set()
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
        # Only remember uploaded folders, before merging them with folders made by jobs.
        dirs = {(Path(folder) / name).relative_to(fresh).as_posix()
                for folder, names, _ in os.walk(fresh) for name in names}
        if _is_folder(stable):
            made &= {entry[0] for entry in record}
            left_out = set(read_json(jobs_root / job_id / LEFT_OUT, []))
            record = _merge(fresh, stable, record, before, delete, made, used, left_out, kept,
                            dirs, before_dirs)
            # A kept file that the job leaves alone is not one that the job made.
            write_json(jobs_root / job_id / "files.json",
                       record + [[path, *entry] for path, entry in kept.items()], compact=True)
            shutil.rmtree(fresh)
        else:  # the first run, or the earlier one's files were deleted
            os.rename(fresh, stable)
            made, kept = set(), {}
        write_json(base / STATE, {"job": job_id, "files": record, "made": sorted(made),
                                  "kept": [[path, *entry] for path, entry in kept.items()],
                                  "dirs": sorted(dirs)},
                   compact=True)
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
        with contextlib.suppress(OSError):
            os.utime(base / STATE)
