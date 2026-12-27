"""What a job changed, and sending its files back.

Everything under a job's `work/` is hostile. It is only ever opened through
`manifest.open_folder` and `manifest.open_beneath`, which follow no links and
accept nothing but folders and regular files.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from . import RunthereError, blobs, manifest
from .store import read_json, write_json

RECORD = "files.json"  # what was written into work/, as [path, size, sha256, mtime_ns]
CHANGES = "changes.json"  # the full change list, once the job has ended
UNAVAILABLE = "the change list of this job cannot be worked out"
IGNORED_PARTS = ("*.runthere-part",)  # in a folder that was asked for by name
MAX_LINKS = 10_000  # links and special files named in a list


class Cancelled(RunthereError):
    """The scan was told to stop."""


def _never() -> bool:
    return False


def _record(directory: Path) -> dict:
    """`path -> (size, sha256, mtime_ns)` as the files were before the job ran."""
    try:
        return {path: (size, digest, mtime_ns)
                for path, size, digest, mtime_ns in read_json(directory / RECORD, None)}
    except (OSError, TypeError, ValueError, RecursionError):
        raise RunthereError(f"{UNAVAILABLE}: the record of its files is gone") from None


def _entries(folder: int) -> list[tuple[str, os.stat_result]]:
    """The names in an open folder and what each one is, links not followed."""
    found = []
    with os.scandir(folder) as entries:
        for entry in entries:
            try:
                found.append((entry.name, entry.stat(follow_symlinks=False)))
            except FileNotFoundError:
                continue
    return sorted(found, key=lambda item: item[0])


def _is_virtual_environment(work: Path, folder: str) -> bool:
    """Whether `folder` holds a regular `pyvenv.cfg`, as uploads check for."""
    try:
        opened = manifest.open_folder(work, folder)
        try:
            mode = os.stat("pyvenv.cfg", dir_fd=opened, follow_symlinks=False).st_mode
        finally:
            os.close(opened)
    except (OSError, RunthereError):
        return False
    return stat.S_ISREG(mode)


def _walk(work: Path, top: str, ignores, problem, skip, cancelled=_never, venvs=None):
    """`(path, lstat)` of every regular file under `top`. `problem(path)` is told of
    anything that is there but cannot be read or named, and `skip(path)` of every
    link and special file, which are never followed or read. When `venvs` is a
    list, a folder holding `pyvenv.cfg` is named in it and not entered, as in
    uploads; asking for a folder by name leaves `venvs` out and gets it whole."""
    pending = [top]
    while pending:
        folder = pending.pop()
        if cancelled():
            raise Cancelled("cancelled")
        try:
            opened = manifest.open_folder(work, folder)
            try:
                entries = _entries(opened)
            finally:
                os.close(opened)
        except (OSError, RunthereError):
            problem(folder)
            continue
        for name, info in entries:
            relative = f"{folder}/{name}" if folder else name
            is_folder = stat.S_ISDIR(info.st_mode)
            if manifest.ignored(relative, ignores):
                continue
            try:
                manifest.check_path(relative)
            except RunthereError:
                problem(relative)
                continue
            if is_folder:
                if venvs is not None and _is_virtual_environment(work, relative):
                    venvs.append(relative)
                    continue
                pending.append(relative)
            elif stat.S_ISREG(info.st_mode):
                yield relative, info
            else:
                skip(relative)


def _behind_link(work: Path, path: str) -> bool:
    """Whether `path` is, or lies behind, a link or special file."""
    folder = ""
    for part in path.split("/"):
        try:
            opened = manifest.open_folder(work, folder)
            try:
                mode = os.stat(part, dir_fd=opened, follow_symlinks=False).st_mode
            finally:
                os.close(opened)
        except (OSError, RunthereError):
            return False
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            return True
        folder = f"{folder}/{part}" if folder else part
    return False


def _hash(handle, cancelled=_never) -> tuple[str, int]:
    hasher, size = hashlib.sha256(), 0
    for chunk in iter(lambda: handle.read(manifest.CHUNK), b""):
        if cancelled():
            raise Cancelled("cancelled")
        hasher.update(chunk)
        size += len(chunk)
    return hasher.hexdigest(), size


def _not_walked(path: str) -> bool:
    """Whether the walk passes over `path`, or a folder it lies in. A client from an
    older version may have uploaded such a file, which is then not deleted."""
    parts = path.split("/")
    return any(manifest.ignored("/".join(parts[:end]), manifest.DEFAULT_IGNORES)
               for end in range(1, len(parts) + 1))


def scan(directory: Path, cancelled=_never) -> dict:
    """Compare work/ with what was put there, and keep the list in the job folder."""
    (directory / CHANGES).unlink(missing_ok=True)
    record = _record(directory)
    work = directory / "work"
    try:
        os.close(manifest.open_folder(work))
    except OSError:
        raise RunthereError(f"{UNAVAILABLE}: its folder is gone") from None
    added: list[str] = []
    modified: list = []
    seen: set[str] = set()
    unread: list[str] = []  # there, but not to be listed
    links: set[str] = set()  # and special files
    venvs: list[str] = []  # virtual environments the job made, left out as in uploads
    total = 0
    for path, info in _walk(work, "", manifest.DEFAULT_IGNORES, unread.append, links.add,
                            cancelled, venvs):
        if cancelled():
            raise Cancelled("cancelled")
        seen.add(path)
        before = record.get(path)
        if before is None:
            added.append(path)
        elif (info.st_size, info.st_mtime_ns) == (before[0], before[2]):
            continue
        else:
            if info.st_size == before[0]:
                try:
                    fd, _ = manifest.open_beneath(work, path)
                    with os.fdopen(fd, "rb") as handle:
                        if _hash(handle, cancelled)[0] == before[1]:
                            continue
                except Cancelled:
                    raise
                except (OSError, RunthereError):
                    unread.append(path)
                    continue
            modified.append([path, before[1]])
        total += info.st_size
        if len(added) + len(modified) > manifest.MAX_ENTRIES:
            raise RunthereError(f"{UNAVAILABLE}: it changed more than "
                                f"{manifest.MAX_ENTRIES} files")

    hidden = tuple(path + "/" for path in unread + venvs)
    deleted = sorted(path for path in record
                     if path not in seen and path not in unread and not path.startswith(hidden)
                     and not _not_walked(path))
    listing = {"added": sorted(added), "modified": sorted(modified), "deleted": deleted,
               "bytes": total, "unlisted": len(unread), "links": sorted(links)[:MAX_LINKS]}
    write_json(directory / CHANGES, listing)
    return listing


def counts(listing: dict) -> dict:
    """What the job record holds of a change list."""
    found = {key: len(listing[key]) for key in ("added", "modified", "deleted")}
    # A file that a link took the place of is listed as deleted, for a client from
    # before `links`, and not counted as such.
    found["deleted"] -= len(set(listing["deleted"]).intersection(listing.get("links", ())))
    found["bytes"] = listing["bytes"]
    if listing["unlisted"]:
        found["unlisted"] = listing["unlisted"]
    return found


def _listing(directory: Path) -> dict:
    try:
        listing = read_json(directory / CHANGES, None)
        counts(listing)
        return listing
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return scan(directory)  # lost with a restart, or damaged


def _entry(work: Path, path: str) -> dict:
    fd, info = manifest.open_beneath(work, path)
    with os.fdopen(fd, "rb") as handle:
        digest, size = _hash(handle)
    return {"path": path, "size": size, "mode": manifest.permissions(info.st_mode),
            "sha256": digest}


def describe(directory: Path, request: dict) -> dict:
    """The reply to /files: `{"changed": true}` or `{"paths": [...]}`."""
    work = directory / "work"
    record = _record(directory)
    files: dict[str, dict] = {}
    unmatched: list[str] = []
    unreadable: set[str] = set()  # there, but the job left them closed to the worker
    links: set[str] = set()  # and special files: named, never sent

    def closed(folder: str) -> None:
        try:
            os.close(manifest.open_folder(work, folder))
        except PermissionError:
            unreadable.add(folder)
        except (OSError, RunthereError):
            pass

    if request.get("changed"):
        listing = _listing(directory)
        wanted = [(path, "added", None) for path in listing["added"]]
        wanted += [(path, "modified", before) for path, before in listing["modified"]]
        for path, status, before in wanted:
            try:
                files[path] = {**_entry(work, path), "status": status, "before": before}
            except PermissionError:
                unreadable.add(path)
            except (OSError, RunthereError):  # changed again since
                unmatched.append(path)
        deleted = listing["deleted"]
        links.update(listing.get("links", []))  # not in a list made by 0.1.0
    else:
        paths = list(dict.fromkeys(request["paths"]))
        matched: set[str] = set()
        for top in paths:
            try:
                os.close(manifest.open_folder(work, top))
                found = [path for path, _ in _walk(work, top, IGNORED_PARTS, closed, links.add)]
                matched.add(top)
            except (OSError, RunthereError):
                found = [top]
                if _behind_link(work, top):
                    links.add(top)  # and it stays unmatched: nothing of it is sent
            for path in found:
                if path in files:
                    matched.add(top)
                    continue
                try:
                    entry = _entry(work, path)
                except PermissionError:
                    unreadable.add(path)
                    matched.add(top)
                    continue
                except (OSError, RunthereError):
                    continue
                matched.add(top)
                before = record[path][1] if path in record else None
                status = ("added" if before is None
                          else "unchanged" if before == entry["sha256"] else "modified")
                files[path] = {**entry, "status": status, "before": before}
                if len(files) > manifest.MAX_ENTRIES:
                    raise RunthereError("too many files were asked for at once")
        asked = set(paths)
        deleted = []
        for path in record:
            if path in files or (path in links and path in asked):
                continue
            parts = path.split("/")
            above = asked.intersection("/".join(parts[:n]) for n in range(1, len(parts) + 1))
            if not above:
                continue
            try:
                os.close(manifest.open_beneath(work, path)[0])
            except PermissionError:  # still there, only not to be read
                matched.update(above)
            except (OSError, RunthereError):
                deleted.append(path)
                matched.update(above)
        deleted.sort()
        unmatched = [path for path in paths if path not in matched]

    return {"files": [files[path] for path in sorted(files)], "deleted": deleted,
            "unmatched": unmatched, "unreadable": sorted(unreadable),
            "links": sorted(links)[:MAX_LINKS]}


def send(directory: Path, path: str, offset: int, write, copy_of) -> None:
    """One frame of /fetch: the file from `offset` on. Raises if it is gone or changed,
    and then the connection has to be dropped."""
    fd, _ = manifest.open_beneath(directory / "work", path)
    with os.fdopen(fd, "rb") as handle:
        digest, size = _hash(handle)
        if offset > size:
            raise RunthereError(f"{path} is shorter than the offset asked for")
        write(blobs.header(digest, size - offset, offset))
        handle.seek(0)
        # The whole file is read again: to notice a change, and to keep a copy of it.
        copy = copy_of(digest, size)
        try:
            hasher, position = hashlib.sha256(), 0
            while position < size:
                chunk = handle.read(min(size - position, manifest.CHUNK))
                if not chunk:
                    break
                hasher.update(chunk)
                copy.write(chunk)
                if position + len(chunk) > offset:
                    write(chunk[max(0, offset - position):])
                position += len(chunk)
            if position != size or hasher.hexdigest() != digest:
                raise RunthereError(f"{path} changed while it was being sent")
            copy.commit()
        finally:
            copy.discard()
