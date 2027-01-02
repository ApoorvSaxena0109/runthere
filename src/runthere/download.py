"""Bringing a job's files back without losing anything that is here.

Nothing from the worker is trusted: paths are checked, files land only inside the
destination, contents are verified, and a file that differs here is left alone
unless it is known to be safe to replace. Deletions are never applied.
"""

from __future__ import annotations

import fnmatch
import hashlib
import http.client
import json
import os
import re
import stat
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import OutOfTime, RunthereError, Unreachable, blobs, manifest, portable, upload
from .store import user_home

JOB_ID = re.compile(r"[0-9a-f]{12}")
MAX_CHANGED_FILES = 1000  # what --changed fetches without being asked by name
MAX_CHANGED_BYTES = 200 << 20
PARTIAL_MIN = blobs.PARTIAL_MIN  # smaller files are fetched again rather than resumed
BATCH_FILES = 1000  # per /fetch request
BATCH_BYTES = 3 << 20  # of its body
STALLS = 3  # broken connections in a row that may bring nothing new
AWAY = 10  # or attempts in a row to reach a worker that does not answer, as on a restart
MAX_HEADER = blobs.MAX_HEADER
PART_SUFFIX = ".runthere-part"

# Never written. "git~1" is what Windows filesystems also call ".git".
VERSION_CONTROL = frozenset({".git", ".hg", ".svn", "git~1"})
# Read by agents or holding keys: written only when asked for by name, as are all
# names that start with a dot.
PROTECTED = ("claude.md", "claude.local.md", "agents.md", "agents.override.md", "gemini.md",
             "agent.md", "qwen.md", "opencode.json", "opencode.jsonc",
             *(name for name in manifest.SECRETS if name[0] != "." and "/" not in name))


@dataclass
class Report:
    into: Path
    written: list = field(default_factory=list)
    unchanged: int = 0  # identical already, or not changed by the job
    conflicts: list = field(default_factory=list)  # (path, why)
    skipped: list = field(default_factory=list)  # (path, why): protected
    refused: list = field(default_factory=list)  # (path, why): Windows cannot hold the name
    listed: list = field(default_factory=list)  # changed, but the job did not succeed
    deleted: list = field(default_factory=list)  # by the job; never applied
    replaced: list = field(default_factory=list)  # were here, and the job had not been sent them
    recased: list = field(default_factory=list)  # "old to new", which this disk keeps as old
    unmatched: list = field(default_factory=list)  # asked for, and not there
    too_large: str | None = None
    unreadable: list = field(default_factory=list)  # the worker may not read them
    links: list = field(default_factory=list)  # links and special files, never downloaded
    no_files: list = field(default_factory=list)  # named folders with nothing to download

    @property
    def complete(self) -> bool:
        return not (self.conflicts or self.refused or self.unmatched or self.too_large
                    or self.unreadable)


@dataclass
class _Wanted:
    path: str
    size: int
    mode: int
    sha256: str
    status: str
    before: str | None
    roots: list  # the requested paths that cover it
    named: bool  # asked for by this very path
    target: Path | None = None
    local: str | None = None  # what is at the target now


class _Cut(Exception):
    """The connection ended before everything asked for had arrived."""


class _Conflict(Exception):
    """This file cannot be written; the others still can."""


def printable(text: str) -> str:
    """Nothing from the worker may steer the terminal."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def check_job_id(job_id) -> str:
    if not (isinstance(job_id, str) and JOB_ID.fullmatch(job_id)):
        raise RunthereError(f"not a job ID: {printable(str(job_id))!r} (see `runthere jobs`)",
                            "usage")
    return job_id


def requested(path: str) -> str:
    """A path as it was typed for -o or pull, in the form the manifest uses."""
    pure = PurePosixPath(portable.typed_path(path))
    if portable.WINDOWS:
        if pure.is_absolute() or PureWindowsPath(path).drive:
            raise RunthereError(f"give a path relative to the project, not {path!r}", "usage")
        if "*" in path or "?" in path:
            raise RunthereError(f"cannot download {path!r}: patterns are not supported. Name a file or folder instead",
                                "usage")
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise RunthereError(f"name a file or folder inside the project, not {path!r}", "usage")
    problem = portable.name_problem(pure.as_posix())
    if problem:
        raise RunthereError(f"cannot download {path!r}: {problem}. Name a path inside the project",
                            "usage")
    try:
        return manifest.check_path(pure.as_posix())
    except RunthereError as exc:
        exc.kind = "usage"
        raise


def _folded(part: str) -> str:
    """A name as the most forgiving filesystem reads it: without case, and without
    the invisible formatting characters that macOS's HFS+ ignores."""
    visible = "".join(ch for ch in part if unicodedata.category(ch) != "Cf")
    return unicodedata.normalize("NFC", visible).casefold()


def is_version_control(path: str) -> bool:
    return any(_folded(part) in VERSION_CONTROL for part in path.split("/"))


def _protected(parts) -> list[int]:
    """Where in a path the protected names are."""
    return [n for n, part in enumerate(map(_folded, parts))
            if part.startswith(".") or any(fnmatch.fnmatchcase(part, p) for p in PROTECTED)]


def _covers(root: tuple, parts: tuple) -> bool:
    """Whether asking for `root` asks for every protected name in `parts`."""
    found = _protected(parts)
    return parts[:len(root)] == root and (not found or found[-1] < len(root))


def _refusal(parts: tuple, roots: list) -> str | None:
    """Why a path, given as the parts of it, is not to be written; None if it may be."""
    if any(_folded(part) in VERSION_CONTROL for part in parts):
        return "version control folders are never written"
    if _protected(parts) and not any(_covers(root, parts) for root in roots):
        return "protected: written only when named"
    return None


def check_destination(destination: Path) -> None:
    """--changed writes whatever a job touched: not into a whole home or disk."""
    resolved = Path(destination).resolve()
    user = user_home()
    if resolved == Path(resolved.anchor) or (user and user.resolve().is_relative_to(resolved)):
        raise RunthereError("--changed does not write into a home or root directory, or one "
                            "that holds them; give --into a project folder", "usage")


# --- what the worker says --------------------------------------------------

def _checked(reply, roots: list | None) -> tuple[list, list, list, list, list]:
    """The files, deletions, unmatched and unreadable paths and the links of a /files
    reply, or an error."""
    try:
        return _read_reply(reply, roots)
    except RunthereError as exc:  # whatever is wrong with it, the download failed
        exc.kind = "transfer"
        raise


def _read_reply(reply, roots: list | None) -> tuple[list, list, list, list, list]:
    def inside(path: str) -> str:
        manifest.check_path(path)
        if roots is not None and not any(path == r or path.startswith(r + "/") for r in roots):
            raise RunthereError(f"the worker named a file that was not asked for: "
                                f"{printable(path)}")
        return path

    try:
        files, seen = [], set()
        for entry in reply["files"]:
            path, size, mode = inside(entry["path"]), entry["size"], entry["mode"]
            digest, status, before = entry["sha256"], entry["status"], entry["before"]
            allowed = ("added", "modified") + (("unchanged",) if roots is not None else ())
            if not (type(size) is int and 0 <= size <= manifest.MAX_NUMBER
                    and type(mode) is int and 0 <= mode <= 0o7777
                    and manifest.SHA256.fullmatch(digest) and status in allowed
                    and (before is None
                         or status != "added" and manifest.SHA256.fullmatch(before))
                    and path not in seen):
                raise ValueError
            seen.add(path)
            files.append((path, size, mode, digest, status, before))
        deleted = [inside(path) for path in reply["deleted"]]
        unmatched = [inside(path) for path in reply["unmatched"]]
        unreadable = [inside(path) for path in reply.get("unreadable", [])]
        links = [inside(path) for path in reply.get("links", [])]  # none from 0.1.0
        replaced = set(links)  # named as links, so not also as deleted
        deleted = [path for path in deleted if path not in replaced]
    except (KeyError, TypeError, ValueError, AttributeError):
        raise RunthereError("the worker sent a list of files that makes no sense") from None
    return files, deleted, unmatched, unreadable, links


def changes(worker, job_id: str) -> tuple[list, list, list]:
    """The files a finished job added or modified, the ones it deleted, and the
    links and special files it left."""
    reply = upload._wait_turn(worker.files, check_job_id(job_id), {"changed": True})
    files, deleted, _, _, links = _checked(reply, None)
    keys = ("path", "size", "mode", "sha256", "status", "before")
    return [dict(zip(keys, entry)) for entry in files], deleted, links


# --- deciding --------------------------------------------------------------

def _local(target: Path) -> tuple[str | None, os.stat_result | None]:
    """The hash of the file at `target`, or None if nothing is there."""
    try:
        info = os.lstat(target)
        if not stat.S_ISREG(info.st_mode):
            raise _Conflict("a folder, link or special file is there")
        digest, _, opened, _ = manifest.hash_file(str(target))
        return digest, opened if os.name == "nt" else info  # it knows the change time
    except FileNotFoundError:
        return None, None
    except NotADirectoryError:
        raise _Conflict("a file is where its folder should be") from None
    except OSError as exc:
        raise _Conflict(f"cannot read what is there: {exc.strerror}") from None


def _place(wanted: _Wanted, destination: Path) -> str | None:
    """Set where the file goes. Returns why it is protected, or raises a conflict."""
    literal = destination / wanted.path
    parts = tuple(wanted.path.split("/"))
    target = Path(os.path.realpath(literal.parent)) / literal.name
    if not wanted.roots:  # --changed goes neither over nor through a link
        if any(portable.is_link(destination.joinpath(*parts[:n])) for n in range(1, len(parts) + 1)):
            raise _Conflict("there is a symbolic link on the way")
    if portable.is_link(literal):
        raise _Conflict("it is a symbolic link here")
    if not target.is_relative_to(destination):
        raise _Conflict("it leads outside the destination")
    if portable.other_spelling(target):
        raise _Conflict("that is the short name of another file here")
    wanted.target = target
    resolved = target.relative_to(destination).parts
    if resolved == parts:
        return None
    # A link inside the destination: where it leads is protected too. Only a request
    # that is itself protected reaches into a protected place.
    roots = [Path(os.path.realpath(destination.joinpath(*root))).relative_to(destination).parts
             for root in wanted.roots
             if _protected(root)
             and Path(os.path.realpath(destination.joinpath(*root))).is_relative_to(destination)]
    return _refusal(resolved, roots)


def _too_large(plans: list) -> str | None:
    total = sum(plan.size for plan in plans)
    if len(plans) <= MAX_CHANGED_FILES and total <= MAX_CHANGED_BYTES:
        return None
    folders: dict = {}
    for plan in plans:
        top, separator, _ = plan.path.partition("/")
        folder = folders.setdefault(printable(top) if separator else "(top level)", [0, 0])
        folder[0] += 1
        folder[1] += plan.size
    largest = sorted(folders.items(), key=lambda item: -item[1][1])[:20]
    by_folder = "; ".join(f"{name}: {count} file(s), {size >> 20} MB"
                          for name, (count, size) in largest)
    # Rounded up: "200 MB, more than 200 MB" would read as a mistake.
    return (f"the job changed {len(plans)} files ({-(-total >> 20)} MB), more than --changed "
            f"fetches ({MAX_CHANGED_FILES} files, {MAX_CHANGED_BYTES >> 20} MB), so it fetched "
            f"none. By folder: {by_folder}. Name what you need with -o or `runthere pull`.")


def _gather(worker, job_id: str, roots: list, changed: bool, succeeded: bool,
            report: Report) -> list:
    """Every file that could be written, before looking at what is here."""
    wanted: dict[str, _Wanted] = {}
    deleted: set[str] = set()
    unreadable: set[str] = set()
    links: set[str] = set()
    if roots:
        reply = upload._wait_turn(worker.files, job_id, {"paths": roots})
        files, gone, unmatched, closed, linked = _checked(reply, roots)
        unreadable.update(closed)
        links.update(linked)
        split = [(root, tuple(root.split("/"))) for root in roots]
        for path, *rest in files:
            covering = [parts for root, parts in split
                        if path == root or path.startswith(root + "/")]
            wanted[path] = _Wanted(path, *rest, covering, path in roots)
        # A matched folder with no listed contents has nothing to download.
        # A deletion, unreadable path or link already has its own message.
        no_files = set(roots).difference(unmatched)
        for path in chain(wanted, gone, closed, linked):
            if not no_files:
                break
            while path:
                no_files.discard(path)
                path = path.rpartition("/")[0]
        report.no_files = [printable(root) for root in roots if root in no_files]
        deleted.update(gone)
        report.unmatched += map(printable, unmatched)
    if changed:
        files, gone, vanished, closed, linked = _checked(
            upload._wait_turn(worker.files, job_id, {"changed": True}), None)
        unreadable.update(closed)
        links.update(linked)
        for path, *rest in files:
            if path in wanted:
                continue
            if succeeded:
                wanted[path] = _Wanted(path, *rest, [], False)
            else:
                report.listed.append(path)
        deleted.update(gone)
        report.unmatched += map(printable, vanished)
    report.deleted = sorted(map(printable, deleted))
    report.unreadable = sorted(map(printable, unreadable))
    report.links = sorted(map(printable, links))
    return [wanted[path] for path in sorted(wanted)]


def _folded_path(path: str) -> str:
    """A path as a disk that ignores case, and the form of an accent, reads it."""
    return unicodedata.normalize("NFC", path).casefold()


def _same_file(plan: _Wanted, plans: list, destination: Path | None = None) -> str | None:
    """Another of the job's files that this disk keeps as the very same file, as a
    Mac's usually does with two names that differ only in capitals."""
    for other in plans:
        if other is not plan and _folded_path(other.path) == _folded_path(plan.path):
            try:
                if os.path.samefile(other.target or destination / other.path, plan.target):
                    return other.path
            except OSError:
                pass
    return None


def _shared(path: str) -> str:
    return f"on this disk it is the same file as {printable(path)}"


def _recased(plans: list, report: Report) -> None:
    """A name the job changed in capitals only is, on a disk that ignores them, a file that
    is here already under the old name: say so, not that the old one was deleted."""
    new_names = {_folded_path(plan.path): plan.path for plan in plans}
    for old in list(report.deleted):
        new = new_names.get(_folded_path(old))
        if new is None or printable(new) == old:
            continue
        try:
            same = os.path.samefile(report.into / old, report.into / new)
        except OSError:
            continue
        if same:
            report.deleted.remove(old)
            report.recased.append(f"{old} to {printable(new)}")


def _decide(plans: list, report: Report, submitted: float | None,
            cache: manifest.StatCache, uploaded: dict | None, lost: bool) -> list:
    """The files to fetch: the conflict rule."""
    destination = Path(portable.extended(str(report.into)))  # Windows: for deep files

    def as_sent(plan: _Wanted) -> bool:
        """`before` is the worker's word. What was uploaded is known here."""
        return plan.local == plan.before and (uploaded is None
                                              or uploaded.get(plan.path) == plan.local)

    def old_result(plan: _Wanted, info: os.stat_result) -> bool:
        """A file the job did not get, left by something before it was sent."""
        if not (plan.named and plan.status == "added" and submitted is not None):
            return False
        # The change time too: a file moved or unpacked here keeps an old mtime.
        if max(info.st_mtime, info.st_ctime) >= submitted:
            return False
        # Reached through a link here, it may be a file the job had by another name.
        there = plan.target.relative_to(destination).as_posix()
        if uploaded is None:
            return True
        if portable.WINDOWS:  # `Data.txt` was uploaded and `data.txt` is that same file
            return portable.name_key(there) not in map(portable.name_key, uploaded)
        if sys.platform == "darwin":  # nor are the two forms of an accent, on a Mac
            return _folded_path(there) not in map(_folded_path, uploaded)
        return there not in uploaded

    fetch = []
    for plan in plans:
        try:
            refusal = _place(plan, destination)
            if refusal:
                report.skipped.append((plan.path, refusal))
                continue
            plan.local, info = _local(plan.target)
        except _Conflict as exc:
            report.conflicts.append((plan.path, str(exc)))
            continue
        if plan.local is None:
            fetch.append(plan)
        elif plan.local == plan.sha256 or plan.status == "unchanged":
            report.unchanged += 1
        elif lost and not plan.size and info.st_size:
            # The worker may have lost power before what the job wrote was on its disk.
            report.conflicts.append((plan.path, "empty on the worker, and the job was lost"))
        elif as_sent(plan) or plan.local == cache.written.get(plan.path):
            fetch.append(plan)
        elif old_result(plan, info):
            if manifest.holds_secrets(plan.path):  # nobody keeps results under such a name
                report.conflicts.append((plan.path, "the file here usually holds secrets and was "
                                                    "not sent, so the job's is another one"))
                continue
            report.replaced.append(plan.path)
            fetch.append(plan)
        else:
            other = _same_file(plan, plans, destination)
            report.conflicts.append((plan.path, _shared(other) if other else "changed here too"))
    return fetch


# --- fetching --------------------------------------------------------------

def partial_name(name: str, digest: str) -> str:
    """`.<name>.<hash>.runthere-part`, cut to what a file name may hold."""
    room = manifest.MAX_NAME - len(f"..{digest[:12]}{PART_SUFFIX}")
    short = name.encode("utf-8")[:room].decode("utf-8", "ignore")
    return f".{short}.{digest[:12]}{PART_SUFFIX}"


def _partial(plan: _Wanted) -> Path:
    return plan.target.parent / partial_name(plan.target.name, plan.sha256)


def _kept(plan: _Wanted) -> int:
    """How much of the file an earlier download left."""
    if plan.size < PARTIAL_MIN:
        return 0
    try:
        info = os.lstat(_partial(plan))
    except OSError:
        return 0
    return info.st_size if stat.S_ISREG(info.st_mode) and info.st_size <= plan.size else 0


def _claim(partial: Path):
    """The partial file, opened without following a link and locked against others."""
    fd = portable.open_partial(partial)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise _Conflict(f"{printable(partial.name)} is in the way")
    handle = os.fdopen(fd, "r+b")
    try:
        try:
            portable.lock(handle, blocking=False)
        except BlockingIOError:
            raise _Conflict("another download of it is running") from None
        if os.lstat(partial).st_ino != info.st_ino:  # finished by someone else meanwhile
            raise _Conflict("another download of it just finished")
    except BaseException:
        handle.close()
        raise
    return handle


def _remove_old_partials(targets: list) -> None:
    """Remove the unlocked partial downloads left for these files, whatever their hash."""
    room = manifest.MAX_NAME - len(f"..{'0' * 12}{PART_SUFFIX}")
    folders: dict = {}
    for target in targets:
        # A longer name is cut short on disk, where its partials cannot be told apart
        # from another file's: those are left for the user to remove.
        if len(target.name.encode("utf-8", "surrogateescape")) <= room:
            folders.setdefault(target.parent, set()).add(target.name)
    partial = re.compile(r"\.(.+)\.[0-9a-f]{12}" + re.escape(PART_SUFFIX), re.DOTALL)
    for folder, names in folders.items():
        try:
            # One listing for all the files of a folder, which may hold thousands.
            for candidate in folder.iterdir():
                found = partial.fullmatch(candidate.name)
                if found and found[1] in names:
                    _remove_if_unused(candidate)
        except OSError:
            continue  # best-effort: the verified results are already in place


def _remove_if_unused(partial: Path) -> None:
    try:
        with _claim(partial):  # a running download holds the lock: leave it alone
            partial.unlink()
    except (OSError, _Conflict):
        return


def _read(response, size: int) -> bytes:
    try:
        data = response.read1(min(size, manifest.CHUNK))
    except (OSError, http.client.HTTPException) as exc:
        raise _Cut(str(exc)) from exc
    if not data:
        raise _Cut("the connection closed")
    return data


def _header(response, plan: _Wanted, offset: int) -> int:
    """Read one frame header and check it is the one asked for; the bytes that follow."""
    try:
        line = response.readline(MAX_HEADER + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise _Cut(str(exc)) from exc
    if not line.endswith(b"\n"):
        if len(line) > MAX_HEADER:
            raise RunthereError("the worker sent something that is not a file", "transfer")
        raise _Cut("the connection closed")
    try:
        frame = json.loads(line)
        found = (frame["h"], frame["n"], frame["o"])
    except (ValueError, KeyError, TypeError, RecursionError):
        raise RunthereError("the worker sent something that is not a file", "transfer") from None
    if found != (plan.sha256, plan.size - offset, offset):
        raise RunthereError(f"{printable(plan.path)} changed on the worker while it was being "
                            "downloaded, or the worker is not sending what was asked for",
                            "transfer")
    return plan.size - offset


def _skip(response, size: int) -> None:
    while size:
        size -= len(_read(response, size))


def _check_folder(plan: _Wanted) -> None:
    """The folder was resolved when the file was looked at; a link put there since
    could lead anywhere."""
    folder = plan.target.parent
    if os.path.realpath(folder) != str(folder):
        raise _Conflict("its folder became a link while it was being fetched")


def _new_mode(mode: int) -> int:
    """The mode of a file that was not here: the job's, within what this user's umask
    allows. Never set-id, and always readable and writable by its owner."""
    mask = os.umask(0o077)  # the only way to read it
    os.umask(mask)
    return manifest.permissions(mode) & ~mask | 0o600


def _is_read_only_file(path: Path) -> bool:
    """Whether Windows marks an existing regular file as read-only."""
    try:
        info = path.stat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not info.st_mode & stat.S_IWRITE


def _receive(response, plan: _Wanted, offset: int, deadline: float | None,
             plans: list) -> bool:
    """Take one file from the stream and put it in place; False if it did not verify."""
    left = _header(response, plan, offset)
    partial = _partial(plan)
    try:
        _check_folder(plan)
        plan.target.parent.mkdir(parents=True, exist_ok=True)
        handle = _claim(partial)
    except OSError as exc:
        _skip(response, left)
        raise _Conflict(f"cannot write it: {exc.strerror}") from None
    except _Conflict:
        _skip(response, left)
        raise
    with handle:
        complete = False
        try:
            hasher, have = hashlib.sha256(), 0
            while have < offset:
                chunk = handle.read(min(offset - have, manifest.CHUNK))
                if not chunk:
                    break
                hasher.update(chunk)
                have += len(chunk)
            handle.truncate(offset)
            handle.seek(offset)
            while left:
                if deadline is not None and time.monotonic() > deadline:
                    raise OutOfTime()
                chunk = _read(response, left)
                handle.write(chunk)
                hasher.update(chunk)
                left -= len(chunk)
            handle.flush()
            complete = True
        finally:
            # What did arrive of a large file is kept for the next attempt.
            if not complete and (plan.size < PARTIAL_MIN or not handle.tell()):
                partial.unlink(missing_ok=True)
        if hasher.hexdigest() != plan.sha256:
            partial.unlink(missing_ok=True)
            return False
        _check_folder(plan)  # before anything else is done by name in it
        try:
            current, info = _local(plan.target)  # once more, just before replacing it
            if current != plan.local:
                other = _same_file(plan, plans)
                raise _Conflict(_shared(other) if other
                                else "changed here while it was being fetched")
            # Never set-id: the content is the worker's.
            mode = info.st_mode & 0o777 if info else _new_mode(plan.mode)
            if os.name != "nt":  # there chmod only sets read-only, which blocks the rename
                os.chmod(partial, mode)
            portable.replace(partial, plan.target)
        except OSError as exc:
            partial.unlink(missing_ok=True)
            if (os.name == "nt" and isinstance(exc, PermissionError)
                    and _is_read_only_file(plan.target)):
                path = str(plan.target)
                if path.startswith("\\\\?\\UNC\\"):
                    path = "\\\\" + path[8:]
                elif path.startswith("\\\\?\\"):
                    path = path[4:]
                path = path.replace("/", "\\")
                raise _Conflict(
                    f'local file is read-only; clear the attribute with `attrib -r "{path}"`'
                ) from None
            raise _Conflict(f"cannot write it: {exc.strerror}") from None
        except _Conflict:
            partial.unlink(missing_ok=True)
            raise
    return True


def _batch(plans: list) -> list:
    """As many of the files as one request may name."""
    size, count = 0, 0
    for plan in plans[:BATCH_FILES]:
        size += len(plan.path.encode()) * 2 + 32
        if count and size > BATCH_BYTES:
            break
        count += 1
    return plans[:count]


def _fetch(worker, job_id: str, plans: list, report: Report, cache: manifest.StatCache,
           deadline: float | None) -> None:
    pending = list(plans)
    stalls, restarted = 0, set()
    placed: list = []
    total, done = sum(plan.size for plan in plans), 0
    tell = getattr(worker, "progress", None)
    try:
        while pending:
            batch = _batch(pending)
            offsets = [_kept(plan) for plan in batch]
            entries = [[plan.path, offset] for plan, offset in zip(batch, offsets)]
            progress = False
            try:
                connection, response = upload._wait_turn(worker.fetch, job_id, entries)
                try:
                    for plan, offset in zip(batch, offsets):
                        try:
                            if _receive(response, plan, offset, deadline, plans):
                                report.written.append(plan.path)
                                placed.append(plan.target)
                                cache.record_download(plan.path, plan.sha256)
                            elif plan.path in restarted:
                                raise RunthereError(f"{printable(plan.path)} did not arrive intact; "
                                                    "nothing was written to it", "transfer")
                            else:
                                restarted.add(plan.path)  # once more, from the start
                                continue
                        except _Conflict as exc:
                            report.conflicts.append((plan.path, str(exc)))
                        except (_Cut, OutOfTime):
                            progress = progress or _kept(plan) > offset
                            raise
                        pending.remove(plan)
                        progress = True
                        done += plan.size
                        if tell:
                            tell("downloaded", done, total)
                    try:
                        extra = response.read1(1)
                    except (OSError, http.client.HTTPException):
                        extra = b""  # everything asked for is here already
                    if extra:
                        raise RunthereError("the worker sent more than was asked for", "transfer")
                finally:
                    connection.close()
            except (_Cut, Unreachable, OutOfTime) as exc:
                if isinstance(exc, OutOfTime) or (deadline is not None and time.monotonic() >= deadline):
                    raise OutOfTime(progress=bool(report.written) or progress) from None
                stalls = 0 if progress else stalls + 1
                away = isinstance(exc, Unreachable)
                if stalls >= (AWAY if away else STALLS):
                    why = ("What arrived is kept" if away
                           else "The file may have changed on the worker")
                    raise RunthereError(
                        f"the download of {printable(pending[0].path)} was cut off ({exc}). "
                        f"{why}; run `runthere pull` again", "transfer"
                    ) from None
                worker.retrying()
                time.sleep(min(3, max(1, stalls)))
    finally:  # also when a later file stops the download
        _remove_old_partials(placed)


def download(worker, job_id: str, destination: Path, paths=(), changed: bool = False,
             succeeded: bool = True, submitted: float | None = None,
             uploaded: dict | None = None, deadline: float | None = None,
             lost: bool = False) -> Report:
    """Fetch the named paths, and with `changed` all the job added or modified.

    `succeeded` says how the job ended: `changed` writes nothing otherwise.
    `submitted` is when this client sent the job from `destination`, and `uploaded`
    the `path -> sha256` it sent, where it knows them. Raises OutOfTime at `deadline`
    (monotonic), keeping what was written. From a `lost` job an empty file does not
    replace one with content.
    """
    check_job_id(job_id)
    roots = list(dict.fromkeys(requested(path) for path in paths))
    if changed:
        check_destination(destination)
    report = Report(Path(destination).resolve())
    plans = _gather(worker, job_id, roots, changed, succeeded, report)

    allowed = []
    spelled: dict[str, str] = {}
    for plan in plans:
        problem = portable.name_problem(plan.path)  # before the name becomes a path
        if not problem and portable.WINDOWS:
            first = spelled.setdefault(portable.name_key(plan.path), plan.path)
            if first != plan.path:
                problem = f"to Windows it is the same file as {printable(first)}"
        if problem:
            report.refused.append((plan.path, problem))
            continue
        refusal = _refusal(tuple(plan.path.split("/")), plan.roots)
        if refusal:
            report.skipped.append((plan.path, refusal))
        else:
            allowed.append(plan)
    unasked = [plan for plan in allowed if not plan.roots]
    report.too_large = _too_large(unasked)
    if report.too_large:
        allowed = [plan for plan in allowed if plan.roots]
    if not allowed:
        return report

    cache = manifest.StatCache(report.into)
    try:
        fetch = _decide(allowed, report, submitted, cache, uploaded, lost)
        _recased(allowed, report)
        _fetch(worker, job_id, fetch, report, cache, deadline)
    except OutOfTime as exc:
        exc.progress = exc.progress or bool(report.written)
        exc.report = report  # for the caller to say what was written
        raise
    except (RunthereError, OSError) as exc:
        if not isinstance(exc, RunthereError):
            exc = RunthereError(str(exc), "transfer")
        if report.written:
            names = ", ".join(map(printable, sorted(report.written)[:20]))
            more = len(report.written) - 20
            exc.args = (f"{exc}\nAlready written before that: {names}"
                        + (f" and {more} more" if more > 0 else ""),)
        exc.report = report
        raise exc from None
    finally:
        if report.written:
            cache.save()
        report.written.sort()
        written = set(report.written)
        report.replaced = sorted(path for path in report.replaced if path in written)
        report.conflicts.sort()
        report.skipped.sort()
    return report
