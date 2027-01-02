"""Which worker and which project each job came from.

One file per job, `HOME/jobs/<worker>-<job id>.json`, and beside it for a while
`....sent.json`, the `path -> sha256` that was uploaded. The file keeps its name when
the worker gets another: `host` inside it is what counts. Best effort: without them a
job is still reachable, with `--host` and `--into` given by hand.
"""

from __future__ import annotations

import contextlib
import time
from pathlib import Path
from urllib.parse import quote

from .store import home, private_dir, read_json, write_json


# An idle workspace can live longer than the worker's default job retention.
RECORD_SECONDS = 90 * 86400
SENT_SECONDS = RECORD_SECONDS


def _folder() -> Path:
    return home() / "jobs"


def _files(job_id: str) -> list[Path]:
    return list(_folder().glob(f"*-{job_id}.json"))


def _sent_files(job_id: str) -> list[Path]:
    return list(_folder().glob(f"*-{job_id}.sent.json"))


def _expire() -> None:
    cutoff = time.time() - RECORD_SECONDS
    for path in _folder().glob("*.json"):
        with contextlib.suppress(OSError):
            if path.stat().st_mtime < cutoff:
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
    return _first_record(_files(job_id))


def _first_record(paths: list[Path]) -> dict | None:
    for path in paths:
        try:
            record = read_json(path, None)
        except (OSError, ValueError, RecursionError):
            continue
        if (isinstance(record, dict) and isinstance(record.get("host"), str)
                and isinstance(record.get("root"), str)
                and isinstance(record.get("submitted"), (int, float, type(None)))):
            with contextlib.suppress(OSError):
                path.touch()
            return record
    return None


def projects(job_ids: set[str]) -> dict[str, str]:
    """Look up a page of jobs in one pass over the records folder."""
    paths: dict[str, list[Path]] = {}
    for path in _folder().glob("*-*.json"):
        job_id = path.stem.rsplit("-", 1)[-1]
        if job_id in job_ids:
            paths.setdefault(job_id, []).append(path)
    return {job_id: record["root"] for job_id, files in paths.items()
            if (record := _first_record(files))}


def uploaded(job_id: str) -> dict | None:
    """What was sent for a job ID, which must be checked already; None if not known."""
    for path in _sent_files(job_id):
        try:
            sent = read_json(path, None)
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(sent, dict):
            with contextlib.suppress(OSError):
                path.touch()
            return sent
    return None


def rename(old: str, new: str) -> None:
    """Point the records of the worker `old` to `new`. What cannot be read stays as it is;
    what cannot be written is an error, or its jobs would lose their worker."""
    for path in _folder().glob("*-*.json"):
        if path.name.endswith(".sent.json"):
            continue
        try:
            record = read_json(path, None)
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(record, dict) and record.get("host") == old:
            write_json(path, {**record, "host": new})


def forget(job_id: str) -> None:
    for path in _files(job_id) + _sent_files(job_id):
        with contextlib.suppress(OSError):
            path.unlink()
