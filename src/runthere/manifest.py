"""What a project consists of: ignore rules, path checks, scanning and safe opening."""

from __future__ import annotations

import codecs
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
from collections.abc import Callable
from pathlib import Path

from . import OutOfTime, RunthereError, portable
from .store import home, private_dir, user_home, write_json

# Files that usually hold secrets, in small letters: they are matched in any capitals. Where
# a project may keep files of its own beside a login, as in `.docker`, only the login is named.
SECRETS = (
    ".env", ".env.*", ".envrc", "*.pem", "*.key", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    "*.p12", "*.pfx", "*.p8", "*.ppk", "*.jks", "*.keystore", "*.kdbx", ".ssh", ".gnupg", ".aws",
    "**/.config/gcloud", ".boto", ".s3cfg", ".databrickscfg", "**/.kube/config", "kubeconfig",
    "**/.docker/config.json", ".dockercfg", ".terraformrc", ".terraform.d", ".vault-token",
    ".netrc", "_netrc", ".npmrc", ".pypirc", "**/.cargo/credentials", "**/.cargo/credentials.toml",
    "**/.gem/credentials", ".pgpass", ".my.cnf", ".htpasswd", ".git-credentials", ".runthere",
)
# Version control, local environments, caches and secrets.
DEFAULT_IGNORES = (
    ".git", ".hg", ".svn", ".jj", "node_modules", "__pycache__", "*.pyc", ".venv", "venv",
    ".DS_Store", *SECRETS, "*.runthere-part", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tox", ".nox", ".ipynb_checkpoints", ".direnv", ".gradle", ".terraform",
)
IGNORE_FILE = ".runthereignore"
CACHE_SECONDS = 90 * 86400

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
    """The lines of `.runthereignore`: UTF-8, or UTF-16 with a byte order mark, which
    is what Windows PowerShell 5.1 writes with `>`. Its `>>` adds UTF-16 to a UTF-8
    file, and `echo >>` adds single bytes to a UTF-16 one. Where one encoding ends and
    the other begins cannot be told for certain, and a wrong guess would upload what
    was meant to stay, so such a file stops the upload."""
    little = data.startswith(codecs.BOM_UTF16_LE)
    if little or data.startswith(codecs.BOM_UTF16_BE):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError:
            text = "\0"
        # Single bytes at the end: a CR LF read as one character, or a last byte that
        # is a line feed where UTF-16 would have put the other half of one.
        ends_bare = data.endswith(b"\n") and (little or data[-2:-1] != b"\0")
        mixed = "\0" in text or "\u0a0d" in text or ends_bare
    else:
        mixed = b"\0" in data
        text = data.decode("utf-8-sig", errors="surrogateescape")
    if mixed:
        raise RunthereError(f"cannot read {IGNORE_FILE}: it mixes two encodings, as after "
                            "`>>` in Windows PowerShell 5.1. Save it as UTF-8 and run again; "
                            "nothing was uploaded.")
    return text.splitlines()


def _require_utf8(line: str, number: int) -> bool:
    """False for a line that is matched byte for byte, as Linux names it. Windows and
    macOS names are text, so there such a line would match nothing: stop."""
    if not re.search("[\udc80-\udcff]", line):  # what `surrogateescape` made of a byte
        return True
    if portable.WINDOWS or sys.platform == "darwin":
        raise RunthereError(f"cannot read {IGNORE_FILE}: line {number} is not valid UTF-8. "
                            "Save the file as UTF-8 and run again; nothing was uploaded.",
                            "usage")
    return False


def load_ignores(root: Path, notice: Callable[[str], None] | None = None) -> list[str]:
    """The patterns in force. One with a final slash is for folders only."""
    patterns = list(DEFAULT_IGNORES)
    ignore_file = root / IGNORE_FILE
    if ignore_file.is_file():
        # An editor's byte order mark is not part of a pattern.
        warned = told = False
        for number, line in enumerate(_ignore_lines(ignore_file.read_bytes()), 1):
            line = line.strip()
            if line.startswith("!") and notice is not None and not warned:
                notice(f"{IGNORE_FILE}: lines starting with ! do not override ignore rules")
                warned = True
            if line and not line.startswith("#"):
                if not _require_utf8(line, number) and notice is not None and not told:
                    notice(f"{IGNORE_FILE}: line {number} is not valid UTF-8; it only matches "
                           "names with the same bytes")
                    told = True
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


def _spellings(pattern: str) -> list[str]:
    """A pattern, and it with no folder for each `/**/`: `a/**/b` also means `a/b`.
    A final `**/` stays, or `a/**/` would be `a/`."""
    first, *rest = re.split(r"/\*\*(?=/.)", pattern)
    spelled = [first]
    for piece in rest:
        spelled = [start + middle + piece for start in spelled for middle in ("/**", "")]
    return spelled


@functools.lru_cache(maxsize=8)
def _compiled(patterns: tuple[str, ...]):
    """The patterns as two expressions and a list, so that a large project is not
    matched against them one at a time: those for a name or a whole path, those
    after `**/` for any folder below the top, and those that start at the top."""
    anywhere, below, rooted = [], [], []
    for pattern in patterns:
        if pattern.startswith("/"):
            rooted += _spellings(pattern)
            continue
        if pattern.startswith("**/"):  # in any folder, the top one included
            pattern = pattern[3:]
            below += ["*/" + spelled for spelled in _spellings(pattern)]
        anywhere += _spellings(pattern)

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


def tag(path: str) -> str:
    """What a worker is told of a path that was left out, instead of its name."""
    return hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _left_out(relative: str, patterns: list[str]) -> bool:
    """Whether an upload leaves this out."""
    return ignored(relative, patterns) or ignored(relative.casefold(), SECRETS)


def holds_secrets(path: str) -> bool:
    """Whether a path is kept off the worker because its name, or a folder's, is a secret's."""
    parts = path.casefold().split("/")
    return any(ignored("/".join(parts[:end]), SECRETS) for end in range(1, len(parts) + 1))


def home_held(root: Path) -> str | None:
    """Where the home directory is inside `root`, unless an upload of `root` leaves it
    out. A home that does not exist has nothing to upload."""
    found = user_home()
    if found is None:
        return None
    home = found.resolve()
    if home == root or not os.path.isdir(home) or not home.is_relative_to(root):
        return None
    patterns = [pattern.rstrip("/") for pattern in load_ignores(root)]
    parts = home.relative_to(root).parts
    if any(_left_out("/".join(parts[:end]), patterns) for end in range(1, len(parts) + 1)):
        return None
    return "/".join(parts)


def check_path(path) -> str:
    """Accept only a plain relative path that any worker can create."""
    if not isinstance(path, str):
        raise RunthereError(f"not a path: {path!r}")
    try:
        encoded = path.encode("utf-8")
    except UnicodeEncodeError:
        readable = re.sub(r"[\ud800-\udfff]", "\ufffd", path)
        raise RunthereError(f"file name is not valid UTF-8: {readable!r}. Rename it, or exclude it "
                            f"with a pattern in {IGNORE_FILE}.") from None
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
            self._expire()
            on_disk = _read_cache(self.path).get(WRITTEN)  # a download may have added some
            written = {**(on_disk if isinstance(on_disk, dict) else {}), **self._new}
            write_json(self.path, {**self.entries, WRITTEN: written} if written else self.entries,
                       compact=True)
        except OSError:
            return False
        return True

    def _expire(self) -> None:
        cutoff = time.time() - CACHE_SECONDS
        for path in self.path.parent.glob("*.json"):
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass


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
         left_out: list | None = None, *,
         notice: Callable[[str], None] | None = None) -> tuple[list, list, list[str]]:
    """The files and otherwise empty folders of a project, and the links and special
    files in it. `left_out` receives what the ignore rules excluded, a folder with a
    final slash. Raises OutOfTime at `until` (monotonic)."""
    root = root.resolve()
    patterns = load_ignores(root, notice)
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
            if (os.path.isfile(os.path.join(current, name, "pyvenv.cfg"))
                    or os.path.isdir(os.path.join(current, name, "conda-meta"))):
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
    # agent install --project creates this redundant alias. Only omit the warning
    # when the link has the exact target the installer writes and the real skill
    # file is included in the upload. Neither this nor any other link is followed.
    alias = ".claude/skills/runthere"
    if alias in skipped and any(entry[0] == ".agents/skills/runthere/SKILL.md" for entry in files):
        try:
            if Path(os.readlink(root / alias)).as_posix() == "../../.agents/skills/runthere":
                skipped.remove(alias)
        except OSError:
            pass  # the link changed during the scan: keep the warning
    occupied: set[str] = set()
    for entry in files:
        parent = entry[0].rpartition("/")[0]
        while parent and parent not in occupied:
            occupied.add(parent)
            parent = parent.rpartition("/")[0]
    if cache:
        cache.keep({entry[0] for entry in files})
    return files, [name for name in folders if name not in occupied], skipped
