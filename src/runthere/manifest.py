"""What a project consists of: ignore rules, path checks, scanning and safe opening."""

from __future__ import annotations

import codecs
import contextlib
import fnmatch
import functools
import hashlib
import json
import os
import re
import stat
import sys
import time
import unicodedata
from pathlib import Path

from . import OutOfTime, RunthereError, portable
from .store import home, private_dir, write_json

# Files that usually hold secrets.
SECRETS = (
    ".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*",
    ".ssh", ".aws", ".netrc", ".npmrc", ".pypirc", ".runthere",
)
# Version control, local environments, caches and secrets.
DEFAULT_IGNORES = (
    ".git", "node_modules", "__pycache__", "*.pyc", ".venv", "venv", ".DS_Store",
    *SECRETS,
    "*.runthere-part", ".pytest_cache", ".mypy_cache", ".ruff_cache",
)
IGNORE_FILE = ".runthereignore"

MAX_ENTRIES = 200_000
MAX_DEPTH = 64
MAX_NAME = 255
MAX_PATH = 4096
MAX_NUMBER = 2**63 - 1
SHA256 = re.compile(r"[0-9a-f]{64}")
EMPTY = hashlib.sha256().hexdigest()
CHUNK = 1 << 20


def permissions(mode: int) -> int:
    """Never set-id or writable by others; always readable and writable by the owner."""
    return (mode & 0o755) | 0o600


def _ignore_lines(data: bytes) -> list[str]:
    """The lines of `.runthereignore`, whatever wrote them. Windows PowerShell 5.1 writes
    UTF-16 with `>`, and with `>>` adds UTF-16 to a file of any encoding; `echo >>` of the
    Command Prompt adds single bytes to a UTF-16 one.

    No pattern brings a file back, so a second reading can only leave out more. That of
    the whole file in one encoding always counts: telling the encodings of a mixed file
    apart is guesswork, and a wrong guess must not upload what was left out before."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        whole = data.decode("utf-16", errors="replace")
    else:
        whole = data.decode("utf-8-sig", errors="surrogateescape")
    return whole.splitlines() + _mixed_lines(data) + _added_lines(data)


def _mixed_lines(data: bytes) -> list[str]:
    """The lines of a file in which UTF-16 and single bytes are mixed."""
    wide_file = data.startswith(codecs.BOM_UTF16_LE)
    if data.startswith(codecs.BOM_UTF16_BE) or not (wide_file or b"\0" in data):
        return []
    lines, at = [], 2 if wide_file else 0
    while at < len(data):  # a line at a time: each may be in either encoding
        end = data.find(b"\n", at)
        chunk = data[at:] if end < 0 else data[at:end]
        single = b"\0" not in chunk and (end < 0 or data[end + 1:end + 2] != b"\0")
        # In a UTF-16 file only what cmd's `echo` could have written is taken as single bytes.
        if single and (not wide_file or (end >= 0 and chunk.endswith(b"\r") and chunk.isascii())):
            lines += chunk.decode("utf-8-sig", errors="surrogateescape").splitlines()
            at = len(data) if end < 0 else end + 1
            continue
        stop = data.find(b"\n\0", at)
        while stop >= 0 and (stop - at) % 2:  # not across two characters
            stop = data.find(b"\n\0", stop + 1)
        wide = data[at:] if stop < 0 else data[at:stop]
        lines += wide.decode("utf-16-le", errors="replace").splitlines()
        glued = chunk.find(b"\0") - 1  # added after a line that had no line break
        # Two bytes with a wildcard are more likely one character than such a pattern.
        char = glued == 2 and any(byte in b"*?[" for byte in chunk[:2])
        if not wide_file and glued > 0 and not char:
            # Both readings stand: it may also be one name that does not begin in Latin.
            with contextlib.suppress(UnicodeDecodeError):
                lines.append(chunk[:glued].decode("utf-8-sig"))
                at += glued
                continue
        at = len(data) if stop < 0 else stop + 2
    return lines


def _added_lines(data: bytes) -> list[str]:
    """The UTF-16 lines that `>>` added to a file of single bytes, found by their ends, CR
    LF in UTF-16: a character may hold the byte of a line break or a zero byte."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return []
    lines, after, end = [], 0, data.find(b"\r\0\n\0")
    while end >= 0:
        piece = data[after:end]
        try:
            piece.decode("utf-8")
            readable = len(piece)
        except UnicodeDecodeError as exc:
            readable = exc.start
        # A line begins where the last one ended, or after a line of single bytes: the
        # last line break in what reads as text, an even number of bytes before the end.
        at = piece.rfind(b"\n", 0, readable)
        while at >= 0 and (len(piece) - at - 1) % 2:
            at = piece.rfind(b"\n", 0, at)
        for start in {0, at + 1}:
            if (len(piece) - start) % 2 == 0:
                lines += piece[start:].decode("utf-16-le", errors="replace").splitlines()
        after = end + 4
        end = data.find(b"\r\0\n\0", after)
    return lines


def load_ignores(root: Path) -> list[str]:
    """The patterns in force. One with a final slash is for folders only."""
    patterns = list(DEFAULT_IGNORES)
    ignore_file = root / IGNORE_FILE
    if ignore_file.is_file():
        # Whatever its bytes are, read it; an editor's byte order mark is not part of a pattern.
        for line in _ignore_lines(ignore_file.read_bytes()):
            line = line.strip()
            if line and not line.startswith("#"):
                line = portable.typed_path(line)  # `data\\` is `data/` on Windows
                if line.startswith("./"):  # from the top folder
                    line = line[1:]
                patterns.append(line)
    return patterns


def _rooted(relative: str, pattern: str) -> bool:
    """A pattern with a leading slash: from the top of the project only; `*` stays
    within a name."""
    parts, wanted = relative.split("/"), pattern[1:].split("/")
    return len(parts) == len(wanted) and all(map(fnmatch.fnmatch, parts, wanted))


@functools.lru_cache(maxsize=8)
def _compiled(patterns: tuple[str, ...]):
    """The patterns as two expressions and a list, so that a large project is not
    matched against them one at a time: those for a name or a whole path, those
    after `**/` for any folder below the top, and those that start at the top."""
    anywhere, below, rooted = [], [], []
    for pattern in patterns:
        if pattern.startswith("/"):
            rooted.append(pattern)
            continue
        if pattern.startswith("**/"):  # in any folder, the top one included
            pattern = pattern[3:]
            below.append("*/" + pattern)
        anywhere.append(pattern)

    def one_of(globs: list):
        if not globs:
            return None
        return re.compile("|".join(fnmatch.translate(os.path.normcase(g)) for g in globs)).match

    return one_of(anywhere), one_of(below), tuple(rooted)


def ignored(relative: str, patterns: list[str]) -> bool:
    anywhere, below, rooted = _compiled(tuple(patterns))
    path = os.path.normcase(relative)  # as `fnmatch.fnmatch` compares them
    name = os.path.normcase(relative.rsplit("/", 1)[-1])
    if anywhere and (anywhere(name) or anywhere(path)):
        return True
    if below and below(path):
        return True
    return bool(rooted) and any(_rooted(relative, pattern) for pattern in rooted)


def _left_out(relative: str, patterns: list[str]) -> bool:
    """Whether an upload leaves this out."""
    if ignored(relative, patterns):
        return True
    # A Mac's disk usually ignores case: what opens `.env` gets `.ENV`.
    return sys.platform == "darwin" and ignored(relative.casefold(), SECRETS)


def check_path(path) -> str:
    """Accept only a plain relative path that any worker can create."""
    if not isinstance(path, str):
        raise RunthereError(f"not a path: {path!r}")
    try:
        encoded = path.encode("utf-8")
    except UnicodeEncodeError:
        raise RunthereError(f"file name is not valid UTF-8: {path!r}") from None
    parts = path.split("/")
    if "\0" in path or any(part in ("", ".", "..") for part in parts):
        raise RunthereError(f"path must be relative and stay inside the project: {path!r}")
    if (len(encoded) > MAX_PATH or len(parts) > MAX_DEPTH
            or any(len(part.encode()) > MAX_NAME for part in parts)):
        raise RunthereError(f"path is too long or too deep: {path[:100]!r}")
    return path


def _number(value) -> bool:
    return type(value) is int and 0 <= value <= MAX_NUMBER


def validate(files, dirs, fold: bool = False) -> None:
    """Reject a manifest that could not come from a real project tree.

    With `fold`, names that a case-insensitive filesystem would merge count as equal.
    """
    if not isinstance(files, list) or not isinstance(dirs, list):
        raise RunthereError("malformed manifest")
    if len(files) + len(dirs) > MAX_ENTRIES:
        raise RunthereError(f"too many files and folders (the limit is {MAX_ENTRIES})")

    def key(path: str) -> str:
        return unicodedata.normalize("NFC", path).casefold() if fold else path

    listed: set[str] = set()
    file_keys: set[str] = set()
    folders: dict[str, str] = {}  # every folder that must exist, by key, as spelled
    sizes: dict[str, int] = {}

    def folder(path: str) -> None:
        while path:
            known = folders.get(key(path))
            if known is not None:
                if known != path:
                    raise RunthereError(f"two folders differ only in case: {known!r}, {path!r}")
                return  # its parents are recorded already
            folders[key(path)] = path
            if len(folders) > MAX_ENTRIES:
                raise RunthereError(f"too many folders (the limit is {MAX_ENTRIES})")
            path = path.rpartition("/")[0]

    def add(path: str) -> None:
        if key(path) in listed:
            raise RunthereError(f"listed twice: {path!r}")
        listed.add(key(path))

    for entry in files:
        if not isinstance(entry, list) or len(entry) != 5:
            raise RunthereError("malformed manifest entry")
        path, size, mode, mtime_ns, digest = entry
        check_path(path)
        if not (_number(size) and _number(mode) and mode <= 0o7777 and _number(mtime_ns)
                and isinstance(digest, str) and SHA256.fullmatch(digest)):
            raise RunthereError(f"malformed manifest entry for {path!r}")
        if (size == 0) != (digest == EMPTY) or sizes.setdefault(digest, size) != size:
            raise RunthereError(f"size and hash contradict each other for {path!r}")
        add(path)
        file_keys.add(key(path))
        folder(path.rpartition("/")[0])
    for path in dirs:
        check_path(path)
        add(path)
        folder(path)
    if not file_keys.isdisjoint(folders):
        raise RunthereError("a path is listed both as a file and as a folder")


def digest_of(files: list, dirs: list) -> str:
    """One value that changes whenever anything in the manifest does."""
    canonical = json.dumps([sorted(files), sorted(dirs)], separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


# Non-blocking, or opening a FIFO would wait for a writer. Windows has no such flags
# and never comes this way: `open_beneath` turns off before it, and only a worker
# lists folders.
if os.name != "nt":
    _SAFE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def open_folder(root: Path, relative: str = "") -> int:
    """Open `root`, or a folder under it, without following any link."""
    parts = check_path(relative).split("/") if relative else []
    current = os.open(root, _SAFE | os.O_DIRECTORY)
    try:
        for part in parts:
            below = os.open(part, _SAFE | os.O_DIRECTORY, dir_fd=current)
            os.close(current)
            current = below
    except BaseException:
        os.close(current)
        raise
    return current


def open_beneath(root: Path, relative: str) -> tuple[int, os.stat_result]:
    """Open a regular file under `root` for reading without following any link.

    Job files are hostile: a job can plant links to the worker's key, or FIFOs.
    """
    folder, _, name = check_path(relative).rpartition("/")
    if os.name == "nt":
        try:
            opened = portable.open_below(root, check_path(relative).split("/"))
        except PermissionError:
            if os.path.isdir(os.path.join(root, relative)):
                raise RunthereError(f"not a regular file: {relative}") from None
            raise
        return _regular(opened, relative)
    current = open_folder(root, folder)
    try:
        opened = os.open(name, _SAFE, dir_fd=current)
    finally:
        os.close(current)
    return _regular(opened, relative)


def _regular(opened: int, relative: str) -> tuple[int, os.stat_result]:
    info = os.fstat(opened)
    if not stat.S_ISREG(info.st_mode):
        os.close(opened)
        raise RunthereError(f"not a regular file: {relative}")
    return opened, info


def _signature(info: os.stat_result) -> list[int]:
    return [info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns]


def hash_file(path: str) -> tuple[str, int, os.stat_result, bool]:
    """Hash, size read, status and whether the file held still while it was read."""
    fd = portable.open_file(path)
    with os.fdopen(fd, "rb") as handle:
        before = portable.fstat(fd)
        hasher, size = hashlib.sha256(), 0
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            hasher.update(chunk)
            size += len(chunk)
        after = portable.fstat(fd)
    return hasher.hexdigest(), size, after, _signature(before) == _signature(after)


# Its own key in the cache file: no relative path starts with a slash.
WRITTEN = "/written"


def _read_cache(path: Path) -> dict:
    try:
        entries = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return {}
    return entries if isinstance(entries, dict) else {}


class StatCache:
    """Remembers hashes, so that unchanged files are not read again, and what was
    last downloaded to each path. Best effort only."""

    def __init__(self, root: Path):
        name = hashlib.sha256(os.fsencode(root)).hexdigest()[:32]
        self.path = home() / "cache" / f"{name}.json"
        self.entries = _read_cache(self.path)
        written = self.entries.pop(WRITTEN, None)
        self.written: dict = written if isinstance(written, dict) else {}
        self._new: dict[str, str] = {}
        self.hashed = 0  # files read and remembered by this run

    def lookup(self, relative: str, info: os.stat_result) -> str | None:
        entry = self.entries.get(relative)
        if (isinstance(entry, list) and len(entry) == 5 and entry[:4] == _signature(info)
                and isinstance(entry[4], str) and SHA256.fullmatch(entry[4])):
            return entry[4]
        return None

    def store(self, relative: str, info: os.stat_result, digest: str) -> None:
        # A file written in the last moments could change again within the same timestamp.
        if info.st_mtime_ns < time.time_ns() - 2_000_000_000:
            self.entries[relative] = [*_signature(info), digest]
            self.hashed += 1

    def record_download(self, relative: str, digest: str) -> None:
        self.written[relative] = self._new[relative] = digest

    def drop(self, relative: str) -> None:
        self.entries.pop(relative, None)

    def keep(self, paths: set[str]) -> None:
        self.entries = {path: entry for path, entry in self.entries.items() if path in paths}

    def save(self) -> bool:
        """False if it could not be written."""
        try:  # agent sandboxes may forbid the write
            private_dir(home())
            private_dir(self.path.parent)
            on_disk = _read_cache(self.path).get(WRITTEN)  # a download may have added some
            written = {**(on_disk if isinstance(on_disk, dict) else {}), **self._new}
            write_json(self.path, {**self.entries, WRITTEN: written} if written else self.entries,
                       compact=True)
        except OSError:
            return False
        return True


def file_entry(path: str, relative: str, info: os.stat_result,
               cache: StatCache | None = None) -> list:
    """The manifest line `[path, size, mode, mtime_ns, sha256]` for one file."""
    script = False
    if os.name == "nt":  # no execute bit and no change time in what lstat says
        info, script = portable.examine(path)
    digest = cache.lookup(relative, info) if cache else None
    size = info.st_size
    if digest is None:
        digest, size, info, steady = hash_file(path)
        if cache and steady:
            cache.store(relative, info, digest)
    # Windows records no execute bit, and `./script` needs one on the worker.
    mode = info.st_mode | (0o111 if script else 0)
    return [relative, size, permissions(mode), max(0, info.st_mtime_ns), digest]


def _unlistable(error: OSError) -> None:
    """Fail on a folder that cannot be listed: a job would run without its files."""
    if not isinstance(error, (FileNotFoundError, NotADirectoryError)):  # gone meanwhile
        raise error


def scan(root: Path, cache: StatCache | None = None, until: float | None = None,
         left_out: list | None = None) -> tuple[list, list, list[str]]:
    """The files and otherwise empty folders of a project, and the links and special
    files in it. `left_out` receives what the ignore rules excluded, a folder with a
    final slash. Raises OutOfTime at `until` (monotonic)."""
    root = root.resolve()
    patterns = load_ignores(root)
    of_files = [pattern for pattern in patterns if not pattern.endswith("/")]
    patterns = [pattern.rstrip("/") for pattern in patterns]
    top = portable.extended(str(root))  # or deep files are silently missed on Windows
    files: list = []
    folders: list[str] = []
    skipped: list[str] = []
    for current, directories, names in os.walk(top, onerror=_unlistable):
        prefix = "" if current == top else Path(current).relative_to(top).as_posix() + "/"
        kept = []
        for name in sorted(directories):
            relative = prefix + name
            if _left_out(relative, patterns):
                if left_out is not None:
                    left_out.append(relative + "/")
                continue
            if portable.is_link(os.path.join(current, name)):
                skipped.append(relative)
                continue
            # A virtual environment of any name; it would not run on another machine.
            if os.path.isfile(os.path.join(current, name, "pyvenv.cfg")):
                if left_out is not None:
                    left_out.append(relative + "/")
                continue
            folders.append(check_path(relative))
            kept.append(name)
        directories[:] = kept
        for name in sorted(names):
            relative = prefix + name
            if _left_out(relative, of_files):
                if left_out is not None:
                    left_out.append(relative)
                continue
            path = os.path.join(current, name)
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode):
                    skipped.append(relative)
                    continue
                check_path(relative)
                if until is not None and time.monotonic() > until:
                    raise OutOfTime()
                files.append(file_entry(path, relative, info, cache))
            except FileNotFoundError:  # deleted while we were looking
                continue
    occupied: set[str] = set()
    for entry in files:
        parent = entry[0].rpartition("/")[0]
        while parent and parent not in occupied:
            occupied.add(parent)
            parent = parent.rpartition("/")[0]
    if cache:
        cache.keep({entry[0] for entry in files})
    return files, [name for name in folders if name not in occupied], skipped
