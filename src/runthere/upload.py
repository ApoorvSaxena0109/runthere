"""Sending a project to a worker: only what it does not already hold."""

from __future__ import annotations

import contextlib
import errno
import gzip
import hashlib
import os
import secrets
import shutil
import signal
import tempfile
import threading
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import OutOfTime, RunthereError, Unreachable, blobs, manifest

BATCH_BYTES = 32 << 20  # about this much file content per request
POST_SECONDS = 600  # the worker copies the whole project before it answers
STALLS = 3  # rounds in a row that may bring nothing new before giving up
RETRIES = 3
GRACE_SECONDS = 3  # the least time given to reading and to sending, however late


@dataclass
class Submitted:
    job: dict
    existing: bool  # an unfinished job with the same command and files was already there
    skipped: list[str]  # links and special files, which are never uploaded
    files: int
    sent_files: int
    sent_bytes: int
    manifest: dict  # path -> sha256 of what the job was given
    token: dict | None = None  # when our access ends, as the worker reported it
    left_out: list = field(default_factory=list)  # excluded by the ignore rules
    largest: list = field(default_factory=list)  # what takes the most room: (name, bytes)
    interrupted: bool = False  # Ctrl+C came while the worker was taking the job


class Project:
    """The listing of a directory, kept true to what is actually sent."""

    def __init__(self, root: Path, deadline: float | None = None, *,
                 notice: Callable[[str], None] | None = None):
        self.root = root.resolve()
        self.cache = manifest.StatCache(self.root)
        until = None if deadline is None else max(deadline, time.monotonic() + GRACE_SECONDS)
        try:
            self.left_out: list = []
            files, self.dirs, self.skipped = manifest.scan(self.root, self.cache, until,
                                                           self.left_out, notice=notice)
            saved = self.cache.save()
            manifest.validate(files, self.dirs)
        except PermissionError as exc:
            path = exc.filename or self.root
            raise RunthereError(
                f"Cannot read {str(path)!r}. Fix its permissions or add the path to .runthereignore.",
                "usage",
            ) from exc
        except OutOfTime:  # what was read so far is remembered for the next attempt
            raise OutOfTime(progress=self.cache.save() and self.cache.hashed > 0) from None
        except RunthereError as exc:  # something about these files cannot be sent
            exc.kind = "usage"
            raise
        self.hashed = self.cache.hashed if saved else 0
        self.files = {entry[0]: entry for entry in files}
        self.sent: set[str] = set()
        self.sent_bytes = 0
        self.stale = False  # something was forgotten since the cache was last saved

    def largest(self, most: int = 3) -> list:
        """What takes the most room at the top of the project: (name, bytes), folders with a
        slash."""
        sizes: dict = {}
        for path, size, *_ in self.files.values():
            top, slash, _ = path.partition("/")
            sizes[top + slash] = sizes.get(top + slash, 0) + size
        return sorted(sizes.items(), key=lambda item: (-item[1], item[0]))[:most]

    def size(self) -> int:
        return sum(entry[1] for entry in self.files.values())

    def forget(self, path: str) -> None:
        """Hash the file again next time: what was remembered about it is wrong."""
        self.cache.drop(path)
        self.stale = True

    def save_cache(self) -> None:
        if self.stale:
            self.cache.save()
            self.stale = False

    def open(self, path: str):
        """The file, or None if it is no longer a plain file of this project.

        Any other failure to read it is raised: the job must not run without it.
        """
        try:
            fd, _ = manifest.open_beneath(self.root, path)
        except (FileNotFoundError, NotADirectoryError):
            pass  # deleted since it was listed
        except RunthereError:
            self.skipped.append(path)
        except OSError as exc:
            if exc.errno not in (errno.ELOOP, errno.ENXIO):  # now a link or a socket
                raise
            self.skipped.append(path)
        else:
            return os.fdopen(fd, "rb")
        self.forget(path)
        del self.files[path]
        return None


def _wait_turn(call, *args):
    """Retry while the worker is busy with other uploads of this token."""
    for attempt in range(20):
        try:
            return call(*args)
        except RunthereError as exc:
            if getattr(exc, "status", None) != 429:
                raise
            time.sleep(min(2.0, 0.2 * (attempt + 1)))
    return call(*args)


def submit(worker, directory: Path, command: list[str], env: dict | None = None,
           timeout: int | None = None, no_queue: bool = False, new: bool = False,
           keep_workspace: bool = False,
           listed: Callable[[Project], None] | None = None) -> Submitted:
    """Create a job from `directory`, uploading whatever the worker lacks. `listed` is called
    with what was found there, before any of it is sent."""
    status = worker.status()
    limit = status["max_upload_bytes"]
    project = Project(directory, worker.deadline, notice=worker.notice)
    if listed is not None:
        listed(project)
    spec = {
        "command": command, "env": env or {}, "timeout": timeout, "no_queue": no_queue,
        "dry_run": False, "new": new, "submit_id": secrets.token_hex(16),
        "project": project.root.name.encode("utf-8", "replace").decode()[:255],
    }
    if keep_workspace:  # one workspace for each folder this computer sends
        spec["workspace"] = hashlib.sha256(os.fsencode(project.root)).hexdigest()[:32]
        # Still here, so the workspace keeps its copies. Their names stay on this computer.
        spec["left_out"] = [manifest.tag(path) for path in project.left_out]
    # True while a request that may have made the job has had no answer.
    asked = {"unanswered": False}
    try:
        sent = _submit(worker, project, spec, limit, asked)
        sent.token = status.get("token")
        sent.left_out, sent.largest = project.left_out, project.largest()
        return sent
    except (RunthereError, KeyboardInterrupt) as exc:
        exc.unanswered = asked["unanswered"]
        if isinstance(exc, RunthereError) and not isinstance(exc, OutOfTime):
            exc.progress = bool(project.sent)  # sending again would start further on
        raise


def sizes_text(largest: list) -> str:
    from . import download, report  # which import this module

    return ", ".join(f"{download.printable(name)} ({report.size_text(size)})"
                     for name, size in largest)


def _lacking(project: Project, missing: list) -> int:
    """How many bytes the worker still needs."""
    sizes = {entry[4]: entry[1] for entry in project.files.values()}
    return sum(sizes.get(digest, 0) - offset for digest, offset in missing)


def _got_further(worker, project: Project, spec: dict, before: int) -> bool:
    """Whether an upload that ran out of time left the worker lacking less."""
    try:
        reply = worker.post_job(
            {**spec, "files": list(project.files.values()), "dry_run": True}, 30)
        return _lacking(project, reply["missing"]) < before
    except (RunthereError, KeyError, TypeError, ValueError):
        return False


@contextlib.contextmanager
def _held_interrupt(worker):
    """Note the first Ctrl+C instead of raising it: stopping while the worker is taking
    a job would leave it running with nobody knowing. A second one is raised."""
    pressed: list = []
    if (threading.current_thread() is not threading.main_thread()
            or signal.getsignal(signal.SIGINT) is not signal.default_int_handler):
        yield pressed  # ignored, or handled by somebody else
        return

    def note(signum, frame):
        if pressed:
            raise KeyboardInterrupt
        pressed.append(True)
        if worker.notice:
            with contextlib.suppress(OSError, RuntimeError):  # stderr may be mid-write
                worker.notice("interrupted; waiting for the worker's answer, so that no job is "
                              "left running unnoticed (Ctrl+C again to give up)")

    signal.signal(signal.SIGINT, note)
    try:
        yield pressed
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler)


def _ask_to_take(worker, spec: dict, asked: dict) -> tuple[dict, bool]:
    """One request that may make the job: the reply, and whether Ctrl+C came meanwhile."""
    with _held_interrupt(worker) as pressed:
        try:
            reply = worker.post_job(spec, POST_SECONDS)
        except RunthereError as exc:
            if getattr(exc, "status", None) is not None:  # refused: there is no job
                asked["unanswered"] = False
            elif getattr(exc, "sent", False):
                asked["unanswered"] = True
            if pressed:  # and do not send it again
                raise KeyboardInterrupt from None
            raise
        except KeyboardInterrupt:  # gave up on the answer
            asked["unanswered"] = True
            raise
        asked["unanswered"] = False
    return reply, bool(pressed)


def _submit(worker, project: Project, spec: dict, limit: int, asked: dict) -> Submitted:
    fewest, stalls, drops = None, 0, 0
    send_until = None
    while True:
        total = project.size()
        if total > limit:
            raise RunthereError(
                f"the project is {total >> 20} MB, over the worker's {limit >> 20} MB limit. "
                f"The largest: {sizes_text(project.largest())}. Leave out what the job does not need with a "
                f"{manifest.IGNORE_FILE} file.", "too_large"
            )
        spec.update(files=list(project.files.values()), dirs=project.dirs)
        try:
            reply, interrupted = _wait_turn(_ask_to_take, worker, spec, asked)
        except Unreachable:
            # The submit_id makes this safe to repeat even if the job was created.
            drops += 1
            if drops > RETRIES:
                raise
            worker.retrying()
            time.sleep(1)
            continue
        except OutOfTime:
            raise OutOfTime(progress=bool(project.sent) or project.hashed > 0) from None
        if "job" in reply:
            return Submitted(reply["job"], bool(reply.get("existing")), project.skipped,
                             len(project.files), len(project.sent), project.sent_bytes,
                             {path: entry[4] for path, entry in project.files.items()},
                             interrupted=interrupted)
        if interrupted:  # the worker only asked for files: there is no job
            raise KeyboardInterrupt

        lacking = _lacking(project, reply["missing"])
        if fewest is None or lacking < fewest:
            fewest, stalls, drops = lacking, 0, 0
        else:
            stalls += 1
            if stalls >= STALLS:
                wanted = {digest for digest, _ in reply["missing"]}
                names = sorted(p for p, entry in project.files.items() if entry[4] in wanted)
                raise RunthereError(
                    f"the worker still lacks {len(names)} file(s) after several attempts: "
                    + ", ".join(names[:5]), "transfer"
                )
        if send_until is None and worker.deadline is not None:
            send_until = max(worker.deadline, time.monotonic() + GRACE_SECONDS)
        try:
            _send(worker, project, reply["missing"], limit, send_until)
        except Unreachable:
            # Whatever arrived is kept, so ask again what is still missing.
            drops += 1
            if drops > RETRIES:
                raise
            worker.retrying()
            time.sleep(1)
        except OutOfTime:
            raise OutOfTime(progress=bool(project.sent) or project.hashed > 0
                            or _got_further(worker, project, spec, lacking)) from None
        finally:
            project.save_cache()  # once a round, not once a file: the cache can be large


def _compressible(project: Project, path: str, size: int) -> bool:
    if size < 4096:
        return True
    handle = project.open(path)
    if handle is None:
        return True
    with handle:
        head = handle.read(64 << 10)
    return len(zlib.compress(head, 1)) < 0.9 * len(head)


def _send(worker, project: Project, missing: list, limit: int, until: float | None) -> None:
    """Upload the missing contents, compressible and other files in separate requests."""
    paths = {entry[4]: path for path, entry in project.files.items()}
    groups: dict[bool, list] = {True: [], False: []}
    for digest, offset in missing:
        path = paths.get(digest)
        if path is not None:
            size = project.files[path][1]
            groups[_compressible(project, path, size)].append((path, offset))
    for compressed, items in groups.items():
        batch: list = []
        total = 0
        for path, offset in items:
            entry = project.files.get(path)
            if entry is None:
                continue
            length = entry[1] - offset + blobs.MAX_HEADER
            if batch and total + length > min(BATCH_BYTES, limit):
                _send_batch(worker, project, batch, compressed, limit, until)
                batch, total = [], 0
            batch.append((path, offset))
            total += length
        if batch:
            _send_batch(worker, project, batch, compressed, limit, until)


class _Until:
    """A request body that cannot be read on once the time is up."""

    def __init__(self, source, until: float):
        self.source, self.until = source, until

    def read(self, size: int = -1) -> bytes:
        if time.monotonic() > self.until:
            raise OutOfTime()
        return self.source.read(size)


@contextlib.contextmanager
def _spool():
    """Create and write a temporary upload file, reporting local storage failures."""
    directory = tempfile.gettempdir()
    try:
        with tempfile.TemporaryFile(dir=directory) as handle:
            yield handle
    except OSError as exc:
        full = (errno.ENOSPC, errno.EFBIG, getattr(errno, "EDQUOT", errno.ENOSPC))  # or a quota
        if exc.errno not in full:
            raise
        raise RunthereError(f"cannot spool the upload in {directory!r}: {exc.strerror}. "
                            "Set TMPDIR to a folder with more space, or raise the file size limit "
                            "if one is set.", "transfer") from exc


def _send_batch(worker, project: Project, batch: list, compressed: bool, limit: int,
                until: float | None) -> None:
    if until is not None and time.monotonic() > until:
        raise OutOfTime()
    # Spooled to a file first: the request needs its length, and a file that
    # changed under us has to be taken out again.
    with _spool() as spool:
        frames = {}
        for path, offset in batch:
            frame = _add_frame(project, spool, path, offset, limit)
            if frame:
                frames[frame[0]] = (path, frame[1])
        if not frames:
            return
        if compressed:
            with _spool() as squeezed:
                spool.seek(0)
                with gzip.GzipFile(fileobj=squeezed, mode="wb", compresslevel=1) as writer:
                    shutil.copyfileobj(spool, writer, manifest.CHUNK)
                reply = _post(worker, squeezed, True, until)
        else:
            reply = _post(worker, spool, False, until)
    for digest in reply["stored"]:
        if digest in frames:
            path, length = frames[digest]
            project.sent.add(path)
            project.sent_bytes += length
    if tell := getattr(worker, "progress", None):
        tell("uploaded", project.sent_bytes, None)
    for failure in reply["failed"]:
        if failure["h"] not in frames:
            continue
        path = frames[failure["h"]][0]
        if failure["reason"] == "too_large":
            raise RunthereError(f"the worker has no room to store {path}", "too_large")
        if failure["reason"] == "hash":
            project.forget(path)


def _post(worker, body, compressed: bool, until: float | None) -> dict:
    length = body.seek(0, os.SEEK_END)

    def post():
        body.seek(0)
        return worker.post_blobs(body if until is None else _Until(body, until),
                                 length, compressed)

    return _wait_turn(post)


def _add_frame(project: Project, spool, path: str, offset: int,
               limit: int) -> tuple[str, int] | None:
    """Append one file's frame, returning its hash and length; None if there is nothing to send."""
    handle = project.open(path)
    if handle is None:
        return None
    _, size, mode, _, digest = project.files[path]
    with handle:
        start = spool.tell()
        spool.write(blobs.header(digest, size - offset, offset))
        if _copy(handle, spool, size, offset) == digest:
            return digest, size - offset
        # Rewritten since it was listed: list and send a copy of what it holds now.
        spool.seek(start)
        spool.truncate()
        project.forget(path)
        info = os.fstat(handle.fileno())
        if project.size() - size + info.st_size > limit:  # before a copy of it fills the disk
            raise RunthereError(
                f"{path} grew while it was being sent and takes the project over the worker's "
                f"{limit >> 20} MB limit. Exclude it with a {manifest.IGNORE_FILE} file.",
                "too_large"
            )
        handle.seek(0)
        with _spool() as snapshot:
            hasher, left = hashlib.sha256(), info.st_size
            while left:
                chunk = handle.read(min(left, manifest.CHUNK))
                if not chunk:
                    break
                snapshot.write(chunk)
                hasher.update(chunk)
                left -= len(chunk)
            size, digest = info.st_size - left, hasher.hexdigest()
            project.files[path] = [path, size, mode, max(0, info.st_mtime_ns), digest]
            if not size:
                return None
            snapshot.seek(0)
            spool.write(blobs.header(digest, size, 0))
            shutil.copyfileobj(snapshot, spool, manifest.CHUNK)
    return digest, size


def _copy(source, spool, size: int, offset: int) -> str | None:
    """Write bytes `offset` to `size` and return the hash of the first `size`."""
    hasher = hashlib.sha256()
    position = 0
    while position < size:
        chunk = source.read(min(size - position, manifest.CHUNK))
        if not chunk:
            return None  # shorter than it was
        hasher.update(chunk)
        spool.write(chunk[max(0, offset - position):])
        position += len(chunk)
    return hasher.hexdigest()
