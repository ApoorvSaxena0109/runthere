"""runthere: lend the compute of one personal machine to another."""

from __future__ import annotations

__version__ = "0.1.2"

DEFAULT_PORT = 7722


class RunthereError(Exception):
    """An error with a message that is safe and useful to show the user.

    `kind` is what `--json` calls it: usage, unreachable, auth, certificate, busy,
    not_found, conflict, too_large, transfer or internal.
    """

    kind = "internal"

    def __init__(self, message: str = "", kind: str | None = None):
        super().__init__(message)
        if kind:
            self.kind = kind


class Unreachable(RunthereError):
    """A network failure, as opposed to the worker refusing a request."""

    kind = "unreachable"


class OutOfTime(RunthereError):
    """--max-wait ran out. `progress`: whether doing the same again would get further."""

    def __init__(self, progress: bool = False):
        super().__init__("--max-wait ran out")
        self.progress = progress
