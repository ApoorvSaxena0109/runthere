"""Small on-disk state: private directories, atomic JSON and file locks."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path

from . import portable


def home() -> Path:
    return Path(os.environ.get("RUNTHERE_HOME") or Path.home() / ".runthere")


def flush_disk() -> None:
    """Put on the disk whatever has been written. A job's record is flushed, so its files
    must be too: after a power cut an uploaded file that was left empty would pass for one
    the job changed, and be downloaded over the client's own."""
    if hasattr(os, "sync"):  # not on Windows, where there is no worker
        os.sync()


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def server_dir() -> Path:
    private_dir(home())
    return private_dir(home() / "server")


def read_json(path: Path, default):
    try:
        return json.loads(portable.retry(path.read_text))
    except FileNotFoundError:
        return default


def write_json(path: Path, data, compact: bool = False) -> None:
    """Replace the file in one step, readable by the owner only. `compact` is for
    lists of many files, which take several times as long to write indented."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as handle:
            if compact:
                handle.write(json.dumps(data, separators=(",", ":")))
            else:
                json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())  # or a crash can leave an empty file in its place
        portable.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


@contextlib.contextmanager
def locked(path: Path):
    with open(path, "a") as handle:
        portable.lock(handle)
        try:
            yield
        finally:
            portable.unlock(handle)
