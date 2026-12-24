"""Which worker and which project each job came from.

One file per job, `HOME/jobs/<worker>-<job id>.json`, and beside it for a while
`....sent.json`, the `path -> sha256` that was uploaded. Best effort: without them a
job is still reachable, with `--host` and `--into` given by hand.
"""

from __future__ import annotations

import contextlib
import time
from pathlib import Path
from urllib.parse import quote

from .store import home, private_dir, read_json, write_json


# Uploaded lists are as long as the project; old ones are dropped.
SENT_SECONDS = 30 * 86400


def _folder() -> Path:
    return home() / "jobs"


def _files(job_id: str) -> list[Path]:
    return list(_folder().glob(f"*-{job_id}.json"))


def _sent_files(job_id: str) -> list[Path]:
    return list(_folder().glob(f"*-{job_id}.sent.json"))


def _expire() -> None:
    for path in _folder().glob("*.sent.json"):
        with contextlib.suppress(OSError):
            if path.stat().st_mtime < time.time() - SENT_SECONDS:
                path.unlink()


def save(host: str, job_id: str, root: Path, submitted: float | None,
         uploaded: dict | None = None) -> bool:
    """False if it could not be written. `submitted` is None when this client does
    not know when the job was sent."""
    try:  # agent sandboxes may forbid the write
        private_dir(home())
        private_dir(_folder())
        name = quote(host, safe=" @._")[:100]
        write_json(_folder() / f"{name}-{job_id}.json",
                   {"host": host, "root": str(root), "submitted": submitted})
        _expire()
        if uploaded is not None:
            write_json(_folder() / f"{name}-{job_id}.sent.json", uploaded)
    except OSError:
        return False
    return True


def find(job_id: str) -> dict | None:
    """`{"host", "root", "submitted"}` of a job ID, which must be checked already."""
    for path in _files(job_id):
        try:
            record = read_json(path, None)
        except (OSError, ValueError, RecursionError):
            continue
        if (isinstance(record, dict) and isinstance(record.get("host"), str)
                and isinstance(record.get("root"), str)
                and isinstance(record.get("submitted"), (int, float, type(None)))):
            return record
    return None


def uploaded(job_id: str) -> dict | None:
    """What was sent for a job ID, which must be checked already; None if not known."""
    for path in _sent_files(job_id):
        try:
            sent = read_json(path, None)
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(sent, dict):
            return sent
    return None


def forget(job_id: str) -> None:
    for path in _files(job_id) + _sent_files(job_id):
        with contextlib.suppress(OSError):
            path.unlink()
