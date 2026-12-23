"""Archives of result files: packing them on the worker, unpacking them on the client."""

from __future__ import annotations

import os
import shutil
import stat
import tarfile
from pathlib import Path, PurePosixPath

from . import RunthereError, manifest


def safe_relative(path: str) -> str:
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise RunthereError(f"path must be relative and stay inside the project: {path!r}")
    return pure.as_posix()


def _add_file(tar: tarfile.TarFile, root: Path, relative: str) -> None:
    """Append one regular file; links, FIFOs and the like are left out."""
    try:
        if not stat.S_ISREG(os.lstat(root / relative).st_mode):
            return
        fd, info = manifest.open_beneath(root, relative)
    except OSError as exc:
        raise RunthereError(f"cannot read {relative}: {exc.strerror}") from None
    with os.fdopen(fd, "rb") as handle:
        member = tarfile.TarInfo(relative)
        member.size, member.mtime = info.st_size, int(info.st_mtime)
        member.mode = stat.S_IMODE(info.st_mode)
        tar.addfile(member, handle)


def pack_path(root: Path, path: str, destination) -> None:
    """Archive one result file or folder, never following links: job files are hostile."""
    root = root.resolve()
    target = root / safe_relative(path)
    # A job could plant a symlink that points outside its own directory.
    if os.path.realpath(target) != str(target) or not (target.is_file() or target.is_dir()):
        raise RunthereError(f"no such file in the job directory: {path}")
    with tarfile.open(fileobj=destination, mode="w:gz", compresslevel=3) as tar:
        if target.is_file():
            _add_file(tar, root, target.relative_to(root).as_posix())
            return
        for current, directories, files in os.walk(target):
            prefix = Path(current).relative_to(root).as_posix()
            directories.sort()
            for name in directories:
                if not os.path.islink(os.path.join(current, name)):
                    member = tarfile.TarInfo(f"{prefix}/{name}")
                    member.type, member.mode = tarfile.DIRTYPE, 0o755
                    tar.addfile(member)
            for name in sorted(files):
                _add_file(tar, root, f"{prefix}/{name}")


def extract(source, destination: Path, within: str | None = None) -> list[str]:
    """Unpack regular files and directories only, all of them inside `destination`."""
    destination = destination.resolve()
    written: list[str] = []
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
