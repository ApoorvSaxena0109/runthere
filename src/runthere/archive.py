"""Packing a project directory and unpacking archives without trusting them."""

from __future__ import annotations

import fnmatch
import os
import shutil
import tarfile
from pathlib import Path, PurePosixPath

from . import RunthereError

# Version control, local environments and files that usually hold secrets.
DEFAULT_IGNORES = (
    ".git", "node_modules", "__pycache__", "*.pyc", ".venv", "venv", ".DS_Store",
    ".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*",
    ".ssh", ".aws", ".netrc", ".npmrc", ".pypirc", ".runthere",
)
IGNORE_FILE = ".runthereignore"


def load_ignores(root: Path) -> list[str]:
    patterns = list(DEFAULT_IGNORES)
    ignore_file = root / IGNORE_FILE
    if ignore_file.is_file():
        for line in ignore_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                patterns.append(line.rstrip("/"))
    return patterns


def _ignored(relative: str, patterns: list[str]) -> bool:
    name = relative.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(relative, p) for p in patterns)


def _walk(tar: tarfile.TarFile, root: Path, start: Path, patterns: list[str]) -> list[str]:
    """Add `start` (inside `root`) to the archive and return what was left out."""
    skipped: list[str] = []

    def add(path: Path) -> None:
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            skipped.append(relative)
            return
        tar.inodes.clear()  # store hard links as ordinary files, which extract() accepts
        tar.add(path, arcname=relative, recursive=False)

    if start.is_file():
        add(start)
        return skipped

    for current, directories, files in os.walk(start):
        base = Path(current)
        kept = []
        for name in sorted(directories):
            path = base / name
            if not _ignored(path.relative_to(root).as_posix(), patterns):
                add(path)
                kept.append(name)
        directories[:] = kept
        for name in sorted(files):
            path = base / name
            if not _ignored(path.relative_to(root).as_posix(), patterns):
                add(path)
    return skipped


def pack_project(root: Path, destination) -> list[str]:
    root = root.resolve()
    with tarfile.open(fileobj=destination, mode="w:gz", compresslevel=3) as tar:
        return _walk(tar, root, root, load_ignores(root))


def safe_relative(path: str) -> str:
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise RunthereError(f"path must be relative and stay inside the project: {path!r}")
    return pure.as_posix()


def pack_path(root: Path, path: str, destination) -> None:
    """Archive one result file or directory, never following symlinks."""
    root = root.resolve()
    target = root / safe_relative(path)
    # A job could plant a symlink that points outside its own directory.
    if os.path.realpath(target) != str(target) or not target.exists():
        raise RunthereError(f"no such file in the job directory: {path}")
    with tarfile.open(fileobj=destination, mode="w:gz", compresslevel=3) as tar:
        _walk(tar, root, target, [])


def extract(source, destination: Path, max_bytes: int | None = None,
            within: str | None = None) -> list[str]:
    """Unpack regular files and directories only, all of them inside `destination`."""
    destination = destination.resolve()
    written: list[str] = []
    total = 0
    with tarfile.open(fileobj=source, mode="r|gz") as tar:
        for member in tar:
            name = safe_relative(member.name)
            if within and name != within and not name.startswith(within + "/"):
                raise RunthereError(f"the worker sent a file that was not asked for: {name}")
            target = destination / name
            if not Path(os.path.realpath(target)).is_relative_to(destination):
                raise RunthereError(f"archive entry escapes the target directory: {name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isreg():
                raise RunthereError(f"archive contains a link or special file: {name}")
            total += member.size
            if max_bytes is not None and total > max_bytes:
                raise RunthereError("archive is too large once unpacked")
            target.parent.mkdir(parents=True, exist_ok=True)
            # Write beside the target and rename, so a cut transfer leaves no partial file.
            part = target.with_name(f".{target.name[:200]}.runthere-part")
            try:
                with tar.extractfile(member) as incoming, open(part, "wb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                    if outgoing.tell() != member.size:
                        raise RunthereError(f"the archive ended in the middle of {name}")
                os.chmod(part, (member.mode & 0o755) | 0o600)
                os.replace(part, target)
            finally:
                part.unlink(missing_ok=True)
            written.append(name)
    return written
