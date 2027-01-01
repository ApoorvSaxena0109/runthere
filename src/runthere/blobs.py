"""Uploaded file contents: the frames that carry them and the store that keeps them.

A frame is one JSON line `{"h": sha256, "n": bytes, "o": offset}` followed by n bytes
of the content, starting at the offset.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import stat
import threading
import time
import zlib
from pathlib import Path

from . import RunthereError, manifest
from .store import private_dir

MAX_HEADER = 256
PARTIAL_MIN = 16 << 20  # smaller files are cheaper to send again than to resume
# Smaller blobs are not forced to disk one by one, which takes far longer than writing
# them. Every copy into a job checks its hash, so one that a power cut damaged is
# found there and asked for again.
SYNC_MIN = 1 << 20
MIN_CHARGE = 4096  # what a tiny file costs against the quota
RECHECK_BYTES = 16 << 20  # one frame may be gigabytes: look again for a revocation this often


class FrameError(RunthereError):
    """The upload is not a well-formed sequence of frames."""


class Truncated(FrameError):
    """The body ended before the last frame did."""


class Revoked(RunthereError):
    """The token was withdrawn during the upload."""


def header(digest: str, size: int, offset: int) -> bytes:
    return json.dumps({"h": digest, "n": size, "o": offset}).encode() + b"\n"


def _parse(line: bytes, limit: int) -> tuple[str, int, int]:
    try:
        frame = json.loads(line)
        digest, size, offset = frame["h"], frame["n"], frame["o"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise FrameError("malformed frame header") from None
    if not (isinstance(digest, str) and manifest.SHA256.fullmatch(digest)
            and type(size) is int and type(offset) is int
            and size > 0 and offset >= 0 and offset + size <= limit):
        raise FrameError("frame header is out of range")
    return digest, size, offset


class Body:
    """One request body, inflated no faster than it is consumed."""

    def __init__(self, source, length: int, compressed: bool):
        self.source = source
        self.remaining = length
        self.inflater = zlib.decompressobj(31) if compressed else None
        self.buffer = bytearray()

    def _raw(self) -> bytes:
        if self.remaining <= 0:
            return b""
        data = self.source.read1(min(self.remaining, manifest.CHUNK))
        if not data:
            raise Truncated("the upload was cut off")
        self.remaining -= len(data)
        return data

    def _inflate(self) -> bytes:
        inflater = self.inflater
        try:
            while True:
                output = inflater.decompress(inflater.unconsumed_tail, manifest.CHUNK)
                if not output and not inflater.eof:
                    data = self._raw()
                    if not data:
                        raise Truncated("the compressed upload is incomplete")
                    output = inflater.decompress(inflater.unconsumed_tail + data, manifest.CHUNK)
                if output:
                    return output
                if inflater.eof:
                    if inflater.unused_data or self._raw():
                        raise FrameError("data follows the end of the compressed upload")
                    return b""
        except zlib.error:
            raise FrameError("the upload is not valid gzip") from None

    def _fill(self) -> bool:
        """Add to the buffer; False at the end of the body."""
        data = self._raw() if self.inflater is None else self._inflate()
        self.buffer += data
        return bool(data)

    def _take(self, size: int) -> bytes:
        taken = bytes(self.buffer[:size])
        del self.buffer[:size]
        return taken

    def readline(self, limit: int) -> bytes:
        """The next line, or nothing at the end of the body."""
        while True:
            end = self.buffer.find(b"\n", 0, limit)
            if end >= 0:
                return self._take(end + 1)
            if len(self.buffer) >= limit:
                raise FrameError("frame header is too long")
            if not self._fill():
                if self.buffer:
                    raise Truncated("frame header is cut off")
                return b""

    def read(self, size: int) -> bytes:
        """At least one byte and at most `size`."""
        if not self.buffer and not self._fill():
            raise Truncated("a frame is shorter than its header says")
        return self._take(size)

    def skip(self, size: int) -> None:
        while size:
            size -= len(self.read(min(size, manifest.CHUNK)))


def _charge(size: int) -> int:
    return max(size, MIN_CHARGE)


def _size(path: Path) -> int | None:
    """The size of a regular file, or None."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else None


class BlobStore:
    """What each token has uploaded, kept apart so that no token learns of another's.

    Blobs are `<token>/<h[:2]>/<h>`, partial uploads `<h>.part` beside them, and
    files being written `<token>/tmp-*`.
    """

    def __init__(self, root: Path, quota: int):
        self.root = private_dir(root)
        for leftover in self.root.glob("*/tmp-*"):  # an upload that a crash cut off
            leftover.unlink()
        self.quota = quota
        self._guard = threading.Lock()
        self._locks: dict = {}
        self._used: dict[str, int] = {}

    def discount(self, deleted: dict) -> None:
        """Stop counting files that `worker clean` deleted: `{token: charged bytes}`.
        A recount would drop what uploads under way have reserved."""
        for token_id, charged in deleted.items():
            with self.lock(token_id):
                if token_id in self._used:
                    self._used[token_id] = max(0, self._used[token_id] - charged)

    def path(self, token_id: str, digest: str) -> Path:
        return self.root / token_id / digest[:2] / digest

    def holdings(self, token_id: str) -> tuple[int, int]:
        """How many files a store holds, and how many bytes they really take."""
        with self.lock(token_id):
            found = [info.st_size for _, info in self._files(token_id)]
        return len(found), sum(found)

    def clear(self, token_id: str) -> tuple[int, int]:
        """Delete every uploaded file of a store: (files, bytes). The next run sends them
        again. The caller sees to it that no unfinished job still needs them."""
        files = freed = 0
        with self.lock(token_id):
            for path, info in list(self._files(token_id)):
                self._delete(token_id, path)
                files += 1
                freed += info.st_size
        return files, freed

    def lock(self, token_id: str):
        with self._guard:
            return self._locks.setdefault(token_id, threading.RLock())

    def _files(self, token_id: str):
        for path in (self.root / token_id).glob("??/*"):
            try:
                yield path, os.lstat(path)
            except FileNotFoundError:
                continue

    # The methods up to `missing` expect the token's lock to be held.

    def _usage(self, token_id: str) -> int:
        if token_id not in self._used:
            self._used[token_id] = sum(_charge(info.st_size) for _, info in self._files(token_id))
        return self._used[token_id]

    def _delete(self, token_id: str, path: Path) -> None:
        try:
            charge = _charge(os.lstat(path).st_size)
            os.unlink(path)
        except FileNotFoundError:
            return
        if token_id in self._used:
            self._used[token_id] -= charge

    def _reserve(self, token_id: str, size: int) -> bool:
        """Count a file of `size` bytes against the quota, deleting the oldest to fit."""
        charge = _charge(size)
        if charge > self.quota:
            return False
        if self._usage(token_id) + charge > self.quota:
            # Free a twentieth at once, so a full store is not listed again for every file.
            spare = self.quota // 20 // MIN_CHARGE * MIN_CHARGE
            for path, _ in sorted(self._files(token_id), key=lambda item: item[1].st_mtime_ns):
                if self._used[token_id] + charge <= self.quota - spare:
                    break
                self._delete(token_id, path)
            if self._used[token_id] + charge > self.quota:
                return False
        self._used[token_id] += charge
        return True

    def missing(self, token_id: str, files: list) -> list:
        """`[sha256, offset]` for every content of a manifest that is not stored."""
        wanted = {entry[4]: entry[1] for entry in files if entry[4] != manifest.EMPTY}
        answer = []
        with self.lock(token_id):
            for digest, size in wanted.items():
                blob = self.path(token_id, digest)
                if _size(blob) == size:
                    os.utime(blob)  # in use: the last to be evicted
                    continue
                # Only files this large leave a partial upload to resume.
                kept = _size(blob.with_name(digest + ".part")) if size >= PARTIAL_MIN else None
                answer.append([digest, kept if kept and kept < size else 0])
        return answer

    def receive(self, token_id: str, body: Body, limit: int, live=lambda: True) -> dict:
        """Store the blobs of one request, each as soon as it is complete."""
        reply: dict = {"stored": [], "failed": []}
        total = 0
        while True:
            line = body.readline(MAX_HEADER)
            if not line:
                return reply
            digest, size, offset = _parse(line, limit)
            total += size
            if total > limit:
                raise FrameError("the upload is larger than the worker accepts")
            if not live():
                raise Revoked("token revoked")
            reason = self._receive_one(token_id, body, digest, size, offset, live)
            if reason:
                reply["failed"].append({"h": digest, "reason": reason})
            else:
                reply["stored"].append(digest)

    def _receive_one(self, token_id: str, body: Body, digest: str, size: int,
                     offset: int, live) -> str | None:
        """Why the blob was not stored, or None."""
        blob = self.path(token_id, digest)
        part = blob.with_name(digest + ".part")
        temporary = self.root / token_id / f"tmp-{secrets.token_hex(8)}"
        reason = None
        with self.lock(token_id):
            private_dir(self.root / token_id)
            private_dir(blob.parent)
            self._usage(token_id)  # counted before a part is claimed, or it is missed
            if not offset:
                self._delete(token_id, part)
            elif _size(part) == offset:
                os.rename(part, temporary)  # claimed: no other upload can append to it
                self._used[token_id] -= _charge(offset)
            else:
                reason = "offset"
            if not reason and not self._reserve(token_id, offset + size):
                reason = "too_large"
                if offset:
                    temporary.unlink()
        if reason:
            body.skip(size)
            return reason
        try:
            matches = self._write(temporary, body, size, offset, live) == digest
        except Revoked:  # nothing will ever resume it
            self._abandon(token_id, temporary, offset + size)
            raise
        except BaseException:
            keep = part if offset + size >= PARTIAL_MIN else None
            self._abandon(token_id, temporary, offset + size, keep)
            raise
        if not matches:
            self._abandon(token_id, temporary, offset + size)
            return "hash"
        with self.lock(token_id):
            self._delete(token_id, blob)
            os.replace(temporary, blob)
        return None

    def _write(self, temporary: Path, body: Body, size: int, offset: int, live) -> str:
        """Append `size` bytes and return the hash of the whole file."""
        hasher = hashlib.sha256()
        whole = offset + size
        with open(temporary, "r+b" if offset else "xb") as handle:
            if offset:
                for chunk in iter(lambda: handle.read(manifest.CHUNK), b""):
                    hasher.update(chunk)
            unchecked = 0
            while size:
                chunk = body.read(min(size, manifest.CHUNK))
                handle.write(chunk)
                hasher.update(chunk)
                size -= len(chunk)
                unchecked += len(chunk)
                if size and unchecked >= RECHECK_BYTES:
                    if not live():
                        raise Revoked("token revoked")
                    unchecked = 0
            handle.flush()
            if whole >= SYNC_MIN:
                os.fsync(handle.fileno())
        return hasher.hexdigest()

    def _abandon(self, token_id: str, temporary: Path, reserved: int,
                 part: Path | None = None) -> None:
        """Give up on a file, keeping what arrived as `part` if one is named."""
        with self.lock(token_id):
            self._used[token_id] -= _charge(reserved)
            size = _size(temporary)
            if size is None:
                return
            if part and size:
                self._delete(token_id, part)
                os.replace(temporary, part)
                self._used[token_id] += _charge(size)
            else:
                temporary.unlink()

    def copy_of(self, token_id: str, digest: str, size: int) -> "Copy":
        """Somewhere to keep a result while it is downloaded, so that the next upload of
        the same content sends nothing. Best effort: it may keep nothing at all."""
        return Copy(self, token_id, digest, size)

    def materialise(self, token_id: str, files: list, dirs: list, work: Path) -> tuple[list, list]:
        """Copy a manifest into a new job folder, checking every content on the way.

        Returns what was written as `[path, size, sha256, mtime_ns]`, and the hashes
        that turned out to be missing or damaged. Copies, never links: a job may
        change its files in place.
        """
        record: list = []
        bad: list = []
        base = os.fspath(work)  # plain strings: a project may have very many files
        made: set = set()  # folders of `work` known to exist, so each is made once
        with self.lock(token_id):
            store = self.root / token_id
            for path in dirs:
                os.makedirs(os.path.join(base, path), exist_ok=True)
            for path, size, mode, mtime_ns, digest in files:
                if digest in bad:
                    continue
                target = os.path.join(base, path)
                parent = os.path.dirname(target)
                if parent not in made:
                    os.makedirs(parent, exist_ok=True)
                    made.add(parent)
                if not self._copy(token_id, store, digest, size, target):
                    bad.append(digest)
                    continue
                os.chmod(target, manifest.permissions(mode))
                os.utime(target, ns=(mtime_ns, mtime_ns))
                record.append([path, size, digest, os.stat(target).st_mtime_ns])
        return record, bad

    def _copy(self, token_id: str, store: Path, digest: str, size: int, target: str) -> bool:
        if digest == manifest.EMPTY:
            open(target, "xb").close()
            return True
        try:
            source, _ = manifest.open_beneath(store, f"{digest[:2]}/{digest}")
        except (OSError, RunthereError):
            self._delete(token_id, self.path(token_id, digest))
            return False
        hasher, copied = hashlib.sha256(), 0
        with os.fdopen(source, "rb") as reader, open(target, "xb") as writer:
            for chunk in iter(lambda: reader.read(manifest.CHUNK), b""):
                writer.write(chunk)
                hasher.update(chunk)
                copied += len(chunk)
        if copied == size and hasher.hexdigest() == digest:
            return True
        os.unlink(target)
        self._delete(token_id, self.path(token_id, digest))
        return False

    def collect(self, keep_days: float, exists) -> None:
        """Drop blobs unused for `keep_days`, and everything of tokens that are gone."""
        # Never so young that an upload could lose blobs before its job is created.
        cutoff = time.time() - max(keep_days * 86400, 3600)
        for directory in list(self.root.iterdir()):
            token_id = directory.name
            with self.lock(token_id):
                if not exists(token_id):
                    shutil.rmtree(directory, ignore_errors=True)
                    continue
                for path, info in list(self._files(token_id)):
                    if info.st_mtime < cutoff:
                        self._delete(token_id, path)


class Copy:
    """One blob written by the worker itself. Dropped unless `commit` is called."""

    def __init__(self, store: BlobStore, token_id: str, digest: str, size: int):
        self.store, self.token_id, self.size = store, token_id, size
        self.blob = store.path(token_id, digest)
        self.temporary = store.root / token_id / f"tmp-{secrets.token_hex(8)}"
        self.handle = None
        if not 0 < size <= store.quota // 2:  # more than any project may hold
            return
        with contextlib.suppress(OSError), store.lock(token_id):
            if _size(self.blob) == size:
                os.utime(self.blob)
                return
            private_dir(store.root / token_id)
            private_dir(self.blob.parent)
            store._usage(token_id)
            if not store._reserve(token_id, size):
                return
            try:
                self.handle = open(self.temporary, "xb")
            except OSError:
                store._abandon(token_id, self.temporary, size)

    def write(self, chunk: bytes) -> None:
        if self.handle:
            try:
                self.handle.write(chunk)
            except OSError:
                self.discard()

    def commit(self) -> None:
        if not self.handle:
            return
        try:
            self.handle.flush()
            if self.size >= SYNC_MIN:
                os.fsync(self.handle.fileno())
            self.handle.close()
            with self.store.lock(self.token_id):
                self.store._delete(self.token_id, self.blob)
                os.replace(self.temporary, self.blob)
            self.handle = None
        except OSError:
            self.discard()

    def discard(self) -> None:
        if not self.handle:
            return
        handle, self.handle = self.handle, None
        with contextlib.suppress(OSError):
            handle.close()
        with contextlib.suppress(OSError):
            self.store._abandon(self.token_id, self.temporary, self.size)
