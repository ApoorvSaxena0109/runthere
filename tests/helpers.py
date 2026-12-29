"""Small helpers shared between test modules."""

import os
import socket
from pathlib import Path

import runthere


def environment(home: Path, **extra) -> dict:
    """Build a clean client environment isolated from the developer's runthere state."""
    package_parent = str(Path(runthere.__file__).resolve().parents[1])
    env = {key: value for key, value in os.environ.items() if not key.startswith("RUNTHERE_")}
    env.update({"RUNTHERE_HOME": str(home), "PYTHONPATH": package_parent, **extra})
    return env


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
