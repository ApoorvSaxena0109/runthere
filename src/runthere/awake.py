"""Keep the worker machine from sleeping while it has work to do.

Nothing here changes a power setting. A helper program holds a lock for as long as it
runs, and it ends when the worker ends, however the worker ends:

- Linux: `systemd-inhibit ... cat`, where `cat` reads a pipe that only the worker writes to.
  `cat` starts only once the lock is granted, so its echo of one byte is the proof.
- macOS: `caffeinate -w <worker pid>`.

No lock is held on battery power.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

POWER_SUPPLY = Path("/sys/class/power_supply")
MAINS_SECONDS = 30  # how often the power source is read again
SETTLE_SECONDS = 0.5  # caffeinate still running after this is holding
REFUSED_SECONDS = 5  # caffeinate ending sooner than this did not work
RETRY_SECONDS = 600  # who is logged in, and so what is allowed, can change

# (what to ask for, how to describe it), best first
LINUX_LOCKS = (("sleep:idle", "sleep and idle"), ("idle", "idle only"))
MAC_LOCKS = ((None, "idle and system sleep"),)


def linux_on_mains(root: Path = POWER_SUPPLY) -> bool:
    """False only when the computer is clearly running from its battery."""
    def read(entry: Path, name: str) -> str:
        try:
            return (entry / name).read_text().strip()
        except OSError:
            return ""

    try:
        entries = list(root.iterdir())
    except OSError:  # a container or a virtual machine
        return True
    mains, batteries, usb_online = [], [], False
    for entry in entries:
        kind = read(entry, "type")
        if read(entry, "scope") == "Device":  # a mouse or keyboard battery
            continue
        if kind == "Mains":
            mains.append(read(entry, "online") == "1")
        elif kind in ("Battery", "UPS"):
            batteries.append(read(entry, "status"))
        elif kind.startswith("USB"):
            usb_online = usb_online or read(entry, "online") == "1"
    if not batteries or any(mains):
        return True
    if "Discharging" in batteries:
        return False
    return usb_online or not mains


def mac_on_mains(which=shutil.which) -> bool:
    pmset = which("pmset")
    if not pmset:
        return True
    output = subprocess.run([pmset, "-g", "batt"], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=5).stdout
    return "'Battery Power'" not in output and "'UPS Power'" not in output


def _in_thread(task) -> None:
    threading.Thread(target=task, daemon=True).start()


class Keeper:
    """Holds a sleep lock while `busy or stay_awake`, on mains power.

    `update` is made for a server's accept loop: it never waits and never raises. A
    refused lock is noticed on a later call.
    """

    def __init__(self, stay_awake: bool, *, platform: str = sys.platform, pid: int | None = None,
                 spawn=subprocess.Popen, which=shutil.which, on_mains=None,
                 clock=time.monotonic, background=_in_thread):
        self.stay_awake = stay_awake
        self.platform = "linux" if platform.startswith("linux") else platform
        self.pid = os.getpid() if pid is None else pid
        self._spawn, self._which, self._clock = spawn, which, clock
        self._background = background
        if on_mains is None:
            on_mains = (lambda: mac_on_mains(which)) if self.platform == "darwin" else linux_on_mains
        self._read_mains = on_mains
        self._locks = {"linux": LINUX_LOCKS, "darwin": MAC_LOCKS}.get(self.platform, ())
        self._mutex = threading.Lock()
        self._helper = None
        self._lock = 0  # index into _locks of the running helper
        self._since = 0.0
        self._granted = False
        self._refused: dict[int, float] = {}
        self._ending: list = []  # (helper, when it was told to stop)
        self._problem = ""
        self._closed = False
        self._mains = True
        self._checking = False
        self._check_mains()  # here, before anything is waiting on us
        self._checked = clock()

    def update(self, busy: bool) -> str:
        """Acquire or release as needed, and say what is held."""
        try:
            with self._mutex:
                return self._update(bool(busy))
        except Exception as exc:  # this runs on the thread that accepts connections
            return f"not held: {type(exc).__name__}"

    def _update(self, busy: bool) -> str:
        now = self._clock()
        self._reap(now)
        if self._closed:
            return "not held: closed"
        if now - self._checked >= MAINS_SECONDS and not self._checking:
            self._checked, self._checking = now, True
            try:
                self._background(self._check_mains)
            except BaseException:
                self._checking = False
                raise
        if not (busy or self.stay_awake):
            self._release(now)
            return "not held: idle"
        if not self._mains:
            self._release(now)
            return "not held: on battery"
        if self._helper is not None and self._helper.poll() is not None:
            refused = (not self._confirmed(now) if self._helper.stdin is not None
                       else now - self._since < REFUSED_SECONDS)
            helper, self._helper = self._helper, None
            _close_pipes(helper)
            if refused:
                self._refused[self._lock] = now
                self._problem = "the lock was refused"
        if (self._helper is not None and self._lock
                and now - self._refused.get(0, now) >= RETRY_SECONDS):
            self._release(now)  # a worker started at boot may be allowed more by now
        if self._helper is None:
            self._acquire(now)
            return "requested" if self._helper is not None else f"not held: {self._problem}"
        if not self._confirmed(now):
            return "requested"
        return f"held: {self._locks[self._lock][1]}"

    def _confirmed(self, now: float) -> bool:
        if self._helper.stdin is None:  # caffeinate says nothing, so go by its staying up
            return now - self._since >= SETTLE_SECONDS
        if not self._granted:
            try:
                self._granted = os.read(self._helper.stdout.fileno(), 1) == b"\n"
            except BlockingIOError:
                pass
        return self._granted

    def _acquire(self, now: float) -> None:
        program = {"linux": "systemd-inhibit", "darwin": "caffeinate"}.get(self.platform)
        if not program:
            self._problem = "not supported on this system"
            return
        choice = next((n for n in range(len(self._locks))
                       if now - self._refused.get(n, -RETRY_SECONDS) >= RETRY_SECONDS), None)
        if choice is None:
            self._problem = "the lock was refused"
            return
        path = self._which(program)
        if not path:
            self._problem = f"{program} is not installed"
            return
        if self.platform == "linux":
            why = "kept awake by --stay-awake" if self.stay_awake else "running jobs"
            argv = [path, f"--what={self._locks[choice][0]}", "--who=runthere", f"--why={why}",
                    "--mode=block", "cat"]
            stdin, stdout = subprocess.PIPE, subprocess.PIPE
        else:
            argv = [path, "-i", "-s", "-w", str(self.pid)]
            stdin, stdout = subprocess.DEVNULL, subprocess.DEVNULL
        try:
            # A new session has no terminal, so nothing can stop to ask for a password.
            self._helper = self._spawn(argv, stdin=stdin, stdout=stdout,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            self._problem = f"cannot start {program}: {exc.strerror}"
            return
        self._lock, self._since, self._granted = choice, now, False
        if self._helper.stdin is not None:
            os.set_blocking(self._helper.stdout.fileno(), False)
            try:  # for `cat` to echo once it runs
                self._helper.stdin.write(b"\n")
                self._helper.stdin.flush()
            except OSError:
                pass  # it has ended already, which the next call sees

    def _release(self, now: float) -> None:
        if self._helper is None:
            return
        helper, self._helper = self._helper, None
        if helper.stdin is not None:
            _close_input(helper)  # `cat` ends, and systemd-inhibit with it
        else:
            helper.terminate()
        self._ending.append((helper, now))

    def _reap(self, now: float) -> None:
        for helper, told in list(self._ending):
            if helper.poll() is not None:
                _close_pipes(helper)
                self._ending.remove((helper, told))
            elif now - told > 5:
                helper.kill()

    def _check_mains(self) -> None:
        try:
            self._mains = bool(self._read_mains())
        except Exception:
            pass  # keep the last answer
        finally:
            self._checking = False

    def startup_line(self, wait: float = 2.0, sleep=time.sleep) -> str:
        """One line for `serve` to print at start. Unlike `update`, this may wait."""
        deadline = time.monotonic() + wait
        status = self.update(True)
        while status == "requested" and time.monotonic() < deadline:
            sleep(0.05)
            status = self.update(True)
        if not self.stay_awake:
            self.update(False)
        note = ""
        if status == "held: idle only":
            note = "; a suspend from the desktop, the lid or a person is not blocked"
        if status.startswith("held: "):
            lock = status[len("held: "):]
            if self.stay_awake:
                return f"lock held ({lock}) while on mains power{note}"
            return f"not held now; held while jobs run on mains power ({lock}){note}"
        if status == "requested":
            return "lock requested, not confirmed yet"
        return f"lock {status}"

    def close(self) -> None:
        try:
            with self._mutex:
                self._closed = True
                self._release(self._clock())
                for helper, _ in self._ending:
                    try:
                        helper.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        helper.kill()
                        helper.wait(timeout=2)
                    _close_pipes(helper)
                self._ending.clear()
        except Exception:
            pass  # the helper ends by itself once this process does


def _close_input(helper) -> None:
    if helper.stdin is not None:
        try:
            helper.stdin.close()
        except OSError:
            pass


def _close_pipes(helper) -> None:
    _close_input(helper)
    if helper.stdout is not None:
        helper.stdout.close()
