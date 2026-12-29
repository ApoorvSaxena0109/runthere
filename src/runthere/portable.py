"""Where Windows differs from Linux and macOS.

On Windows only the client runs: the worker needs Linux or macOS. Everything here
does on POSIX exactly what was done before it was gathered in one place.

`WINDOWS` decides policy (names, quoting), and tests switch it on anywhere. Calls
into the operating system look at `os.name` instead.
"""

from __future__ import annotations

import errno
import getpass
import os
import re
import shlex
import shutil
import stat
import time
from types import SimpleNamespace

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _create_file = _kernel32.CreateFileW
    _create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _create_file.restype = wintypes.HANDLE
    _final_name = _kernel32.GetFinalPathNameByHandleW
    _final_name.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    _final_name.restype = wintypes.DWORD
    _file_info = _kernel32.GetFileInformationByHandleEx
    _file_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _file_info.restype = wintypes.BOOL

    class _BasicInfo(ctypes.Structure):  # FILE_BASIC_INFO
        _fields_ = [("created", ctypes.c_longlong), ("accessed", ctypes.c_longlong),
                    ("written", ctypes.c_longlong), ("changed", ctypes.c_longlong),
                    ("attributes", wintypes.DWORD)]
else:
    import fcntl

WINDOWS = os.name == "nt"

# A Windows lock stops others reading the bytes it covers, so it sits past any content.
_LOCK_AT = 1 << 30
_NAME_SURROGATE = 0x20000000  # a reparse point that stands for another path
_RETRIES = 100  # about ten seconds
_EPOCH = 116444736000000000  # 1970 in Windows file time

_DEVICES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"]
    + [port + digit for port in ("COM", "LPT") for digit in "0123456789\u00b9\u00b2\u00b3"]
)
_FORBIDDEN = frozenset('<>:"/\\|?*') | frozenset(map(chr, range(32)))
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_./:=+-]+")


# --- files that several processes use ---------------------------------------

def lock(handle, blocking: bool = True) -> None:
    """Lock an open file against every other opening of it, until `unlock` or close.

    Without `blocking`, BlockingIOError if it is taken.
    """
    if os.name != "nt":
        fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    while True:
        try:
            _locking(handle.fileno(), msvcrt.LK_NBLCK)
            return
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EDEADLK):
                raise
            if not blocking:
                raise BlockingIOError(errno.EWOULDBLOCK, "the file is locked") from None
            time.sleep(0.02)


def unlock(handle) -> None:
    """Closing does this on POSIX; Windows may take a while unless told."""
    if os.name == "nt":
        _locking(handle.fileno(), msvcrt.LK_UNLCK)


def _locking(fd: int, mode: int) -> None:
    before = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, _LOCK_AT, os.SEEK_SET)
    try:
        msvcrt.locking(fd, mode, 1)
    finally:
        os.lseek(fd, before, os.SEEK_SET)


def retry(action, *arguments):
    """Windows refuses to replace a file, or to open one being replaced, while somebody
    else (another runthere, a virus scanner) has it open. That passes."""
    for attempt in range(_RETRIES):
        try:
            return action(*arguments)
        except PermissionError:
            if os.name != "nt" or attempt == _RETRIES - 1 or any(map(_stays_refused, arguments)):
                raise
            time.sleep(min(0.1, 0.005 * (attempt + 1)))


def _stays_refused(name) -> bool:
    """A folder, or a read-only file: waiting will not change the answer."""
    try:
        mode = os.stat(name).st_mode
    except OSError:
        return False
    return stat.S_ISDIR(mode) or not mode & stat.S_IWRITE


def replace(source, target) -> None:
    retry(os.replace, source, target)


# --- who is at the keyboard -------------------------------------------------

def user_name() -> str:
    """Who runs this. A user ID with no passwd entry, as some containers use, has no
    name unless a variable gives one: its number stands for it then."""
    try:
        return getpass.getuser()
    except (KeyError, OSError, ImportError):  # by the version and system of Python
        return str(os.getuid()) if hasattr(os, "getuid") else "user"


# --- reading without being led elsewhere ------------------------------------

def is_link(path) -> bool:
    """A symbolic link, or on Windows a junction or anything else that leads elsewhere."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE)


def extended(path: str) -> str:
    """On Windows, the form of an absolute path that is not cut off at 260 characters."""
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _plain(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def open_file(path: str) -> int:
    """Open a file for reading without following a link at the end of its path."""
    if os.name != "nt":
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    folder, name = os.path.split(path)
    return _open_exactly(path, os.path.join(os.path.realpath(folder), name))


def open_partial(path) -> int:
    """Open or create, for writing, a file that other processes may also be after.

    It can be renamed or deleted while open, as POSIX allows, and a link is not followed.
    """
    if os.name != "nt":
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)

    def create(name: str) -> int:
        # read and write; share read, write and delete; open or create; the link itself
        handle = _create_file(name, 0xC0000000, 7, None, 4, 0x00200080, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY | os.O_NOINHERIT)

    fd = retry(create, str(path))
    if is_link(path):
        os.close(fd)
        raise OSError(errno.ELOOP, "it is a link", str(path))
    return fd


def open_below(root, parts: list) -> int:
    """Windows: open `root/parts...` for reading, following no link below `root`."""
    return _open_exactly(extended(os.path.join(str(root), *parts)),
                         os.path.join(os.path.realpath(root), *parts))


def _open_exactly(path: str, expected: str) -> int:
    """Windows has no O_NOFOLLOW: open, then ask which file was really opened.

    Asking the open handle leaves no moment in which a link could be swapped in.
    """
    fd = os.open(path, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        length = _final_name(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
        if not 0 < length < len(buffer):
            raise ctypes.WinError(ctypes.get_last_error())
        if os.path.normcase(_plain(buffer.value)) != os.path.normcase(_plain(expected)):
            raise OSError(errno.ELOOP, "it is, or lies behind, a link", path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def fstat(fd: int):
    """`os.fstat`, with `st_ctime` the time of the last change on Windows as well.

    There `os` gives the time of creation, which rewriting or moving a file leaves
    alone, and both matter: to notice that a file is not the one it was.
    """
    info = os.fstat(fd)
    if os.name != "nt":
        return info
    basic = _BasicInfo()
    if not _file_info(msvcrt.get_osfhandle(fd), 0, ctypes.byref(basic), ctypes.sizeof(basic)):
        raise ctypes.WinError(ctypes.get_last_error())
    changed = (basic.changed - _EPOCH) * 100
    return SimpleNamespace(
        st_mode=info.st_mode, st_size=info.st_size, st_ino=info.st_ino, st_mtime=info.st_mtime,
        st_mtime_ns=info.st_mtime_ns, st_ctime=changed / 1e9, st_ctime_ns=changed)


def examine(path: str) -> tuple:
    """Windows: the status of a file, and whether it is a script."""
    fd = open_file(path)
    try:
        return fstat(fd), os.read(fd, 2) == b"#!"
    finally:
        os.close(fd)


# --- running programs -------------------------------------------------------

def find_program(name: str, path: str | None = None) -> str | None:
    """`shutil.which`, but on Windows never a program of the current folder.

    Windows looks there first, and that folder may hold what a job sent back.
    """
    if os.name != "nt":
        return shutil.which(name)
    for folder in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        folder = folder.strip('"')
        if os.path.isabs(folder):
            for suffix in (".exe", ".bat", ".cmd"):
                candidate = os.path.join(folder, name + suffix)
                if os.path.isfile(candidate):
                    return candidate
    return None


# --- names that come from somewhere else ------------------------------------

def name_problem(path: str) -> str | None:
    """Why this computer must not create a relative `a/b/c` path; None if it may.

    Only Windows has such names. There a backslash separates folders, a colon names a
    drive or a hidden stream, some names are devices, and others are silently changed.
    """
    if not WINDOWS:
        return None
    for part in path.split("/"):
        bad = sorted(_FORBIDDEN.intersection(part))
        if bad:
            return f"Windows does not allow {bad[0]!r} in a name"
        if part.endswith((".", " ")):
            return "Windows drops a dot or space at the end of a name"
        if part.split(".")[0].rstrip(" ").upper() in _DEVICES:
            return "it is a device name on Windows"
    return None


def name_key(path: str) -> str:
    """Equal for two paths that are one file to Windows."""
    return "".join(ch.upper() if len(ch.upper()) == 1 else ch for ch in path)


def other_spelling(path) -> bool:
    """Whether an existing file here goes by another name than the one asked for.

    Windows gives long names a second, short one (`SETTIN~1.JSO`), which would let a
    file be overwritten under a name that no check recognises.
    """
    if not WINDOWS or not os.path.lexists(path) or is_link(path):
        return False
    asked, real = os.path.basename(str(path)), os.path.basename(os.path.realpath(path))
    return name_key(asked) != name_key(real)


# --- what the person types and reads ----------------------------------------

def typed_path(path: str) -> str:
    """A path as typed here, with the `/` that manifests and workers use."""
    return path.replace("\\", "/") if WINDOWS else path


def join_command(words: list) -> str:
    """A command line to suggest, quoted for the shell it will be pasted into."""
    if not WINDOWS:
        return shlex.join(words)

    def quote(word: str) -> str:
        if _PLAIN_WORD.fullmatch(word):
            return word
        # Double quotes mean the same to cmd, PowerShell and Git Bash, for most words.
        # Git Bash reads a doubled or final backslash differently, so those words, like
        # ones with expansions, get single quotes (PowerShell and Git Bash).
        if not (set(word).intersection('"$`%!') or "\\\\" in word or word.endswith("\\")):
            return f'"{word}"'
        # Git Bash sets MSYSTEM. PowerShell doubles an embedded apostrophe,
        # but Bash reads adjacent single-quoted strings as one word.
        if os.environ.get("MSYSTEM"):
            return shlex.quote(word)
        return "'" + word.replace("'", "''") + "'"

    return " ".join(map(quote, words))


def closed_pipe(error: BaseException) -> bool:
    """Whether writing our output failed because the reader went away."""
    if isinstance(error, BrokenPipeError):
        return True
    # Windows reports it as "invalid argument", with no file name.
    return (WINDOWS and isinstance(error, OSError) and error.errno == errno.EINVAL
            and error.filename is None and getattr(error, "winerror", None) is None)
