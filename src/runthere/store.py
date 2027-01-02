"""Small on-disk state: private directories, atomic JSON and file locks."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import stat
import sys
import tempfile
import threading
from pathlib import Path

from . import RunthereError, portable


def user_home() -> Path | None:
    """The user's home directory, or None where it cannot be determined: HOME is unset
    and the user ID has no passwd entry, as in a container run with an arbitrary UID."""
    try:
        return Path.home()
    except (RuntimeError, KeyError, OSError):
        return None


def home() -> Path:
    """runthere's own folder: RUNTHERE_HOME, else `.runthere` in the user's home."""
    if os.environ.get("RUNTHERE_HOME"):
        return Path(os.environ["RUNTHERE_HOME"]).absolute()
    found = user_home()
    if found is None:
        raise RunthereError("cannot find your home directory, so cannot tell where to keep "
                            "runthere's files. Set RUNTHERE_HOME to a folder for them, or set HOME",
                            "usage")
    return (found / ".runthere").absolute()


FLUSH_AT_ONCE = 16  # flushes that wait together share the disk's work
FLUSH_SINGLY = 1000  # files and folders; for more, their filesystem is flushed


def tree(top: Path, since_ns: int = 0):
    """The folders under `top`, and the files in them changed since `since_ns`. Links are
    not followed."""
    for folder, _, names in os.walk(top):
        yield folder
        for name in names:
            path = os.path.join(folder, name)
            with contextlib.suppress(OSError):
                info = os.lstat(path)
                if stat.S_ISREG(info.st_mode) and info.st_ctime_ns >= since_ns:
                    yield path


def flush(paths, give_up=lambda: False) -> None:
    """Put these files and folders on the disk. A job's record is flushed, so its files
    must be too: after a power cut an uploaded file that was left empty would pass for one
    the job changed, and be downloaded over the client's own. Only these: `os.sync` waits
    for all that any program has written, also to drives that runthere does not use.
    Many of them take long one by one, so then the filesystem that holds the first one
    is flushed as a whole, where the system can do that; the rest must be on it too.
    Returns early, with the rest left to the system, once `give_up()` is true."""
    todo, lock = iter(paths), threading.Lock()
    first: list = []
    done: list = []

    def at_once() -> None:  # in a thread: listing them can hang, or fail, as well
        first.extend(itertools.islice(todo, FLUSH_SINGLY + 1))
        if len(first) > FLUSH_SINGLY:
            done.append(_flush_filesystem(first[0]))

    whole = threading.Thread(target=at_once, daemon=True)
    whole.start()
    _wait([whole], give_up)
    if done == [True]:
        return
    rest = itertools.chain(first, todo)

    def work() -> None:
        while not give_up():
            with lock:
                path = next(rest, None)
            if path is None:
                return
            with contextlib.suppress(OSError):
                opened = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                 | getattr(os, "O_NONBLOCK", 0))
                try:
                    os.fsync(opened)
                finally:
                    os.close(opened)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(FLUSH_AT_ONCE)]
    for thread in threads:
        thread.start()
    _wait(threads, give_up)


def _wait(threads, give_up) -> None:
    for thread in threads:  # daemons: a disk that hangs does not hold the process
        while thread.is_alive() and not give_up():
            thread.join(0.1)


def _flush_filesystem(path) -> bool:
    """Put all that was written to the filesystem of `path` on the disk; False if that
    failed or cannot be done here."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes  # not every Python has it

        opened = os.open(path, os.O_RDONLY)
        try:
            return ctypes.CDLL(None).syncfs(opened) == 0
        finally:
            os.close(opened)
    except (ImportError, OSError, AttributeError):  # a C library without syncfs
        return False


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
