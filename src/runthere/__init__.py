"""runthere: lend the compute of one personal machine to another."""

__version__ = "0.1.0"

DEFAULT_PORT = 7722


class RunthereError(Exception):
    """An error with a message that is safe and useful to show the user."""


class Unreachable(RunthereError):
    """A network failure, as opposed to the worker refusing a request."""
