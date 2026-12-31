"""What `--json` prints: one object, and at most one command to run next."""

from __future__ import annotations

import re
from pathlib import Path

from . import portable
from .download import JOB_ID

LIST_CAP = 50  # entries of a list; `<name>_total` has the full count
NEWEST_JOBS = 20
MAX_WAIT = 90  # suggested in `next` when the caller gave none
TAIL_LINES, TAIL_BYTES = 100, 16 << 10
RUNNING_LINES, RUNNING_BYTES = 10, 2 << 10
UNFINISHED = ("uploading", "queued", "running")
STATES = UNFINISHED + ("succeeded", "failed", "cancelled", "timeout", "lost")
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")


def visible_jobs(jobs: list[dict], newest: int | None = None) -> list[dict]:
    """Drop the oldest finished jobs first, keeping all active jobs in order."""
    if newest is not None:
        return jobs[-newest:]
    skip = len(jobs) - NEWEST_JOBS
    if skip <= 0:
        return jobs
    visible = []
    for job in jobs:
        if skip and job.get("state") not in UNFINISHED:
            skip -= 1
        else:
            visible.append(job)
    return visible


class Outcome:
    """What a command found, filled in as it runs."""

    def __init__(self, command: str | None):
        self.command = command
        self.state: str | None = None
        self.job: dict | None = None
        self.output_tail = ""
        self.downloaded: list = []
        self.conflicts: list = []  # {"path", "reason"}
        self.skipped: list = []  # {"path", "reason"}
        self.unchanged = 0
        self.data: dict = {}
        self.newest_jobs: int | None = None
        self.error: dict | None = None
        # Only for choosing `next`:
        self.host: str | None = None  # the worker to name in it
        self.into: str | None = None  # where results go, as an absolute path
        self.truncated = False  # there is more output than output_tail shows
        self.progress = False  # a failed transfer got further than the one before
        self.unpaired = False  # no worker is saved, so no command can get further
        self.unfinished = False  # the 75 is runthere's own, not the job's exit status
        self.unanswered = False  # a job may have been created: the worker did not answer

    def fail(self, kind: str, message: str) -> None:
        """Remember what went wrong; the first problem is the one reported."""
        if not self.error:
            self.error = {"type": kind, "message": message}

    def envelope(self, exit_code: int, next_command: str | None = None) -> dict:
        data = {}
        for key, value in self.data.items():
            if isinstance(value, list):
                data[f"{key}_total"] = len(value)
                value = visible_jobs(value, self.newest_jobs) if key == "jobs" else value[:LIST_CAP]
            data[key] = value
        return {
            "ok": exit_code == 0, "command": self.command, "state": self.state,
            "exit_code": exit_code, "job": self.job, "output_tail": self.output_tail,
            "downloaded": self.downloaded[:LIST_CAP], "downloaded_total": len(self.downloaded),
            "conflicts": self.conflicts[:LIST_CAP], "conflicts_total": len(self.conflicts),
            "skipped": self.skipped[:LIST_CAP], "skipped_total": len(self.skipped),
            "unchanged_total": self.unchanged, "data": data, "error": self.error,
            "next": next_command,
        }


def upload_facts(directory: str, files: int, left_out: list, skipped: list) -> dict:
    """Bound nested lists here, since envelope only caps lists directly under data."""
    # A name that is not UTF-8 would be a lone surrogate, which strict JSON readers refuse.
    left_out, skipped = ([name.encode("utf-8", "replace").decode() for name in names]
                         for names in (left_out, skipped))
    return {
        "dir": directory, "files": files,
        "left_out": left_out[:LIST_CAP], "left_out_total": len(left_out),
        "skipped": skipped[:LIST_CAP], "skipped_total": len(skipped),
    }


def job_facts(job: dict) -> dict:
    """The parts of a worker's job record that are passed on."""
    keys = ("id", "command", "state", "exit_code", "changes", "created", "started", "finished")
    facts = {key: job.get(key) for key in keys}
    if facts["state"] not in STATES:
        facts["state"] = None
    if "name" in job:
        facts["name"] = job["name"]
    if "worker" in job:
        facts["worker"] = job["worker"]
    return facts


def tail_text(data: bytes, lines: int, limit: int) -> tuple[str, bool]:
    """The last `lines` lines of output, as a terminal would leave them, within
    `limit` bytes; and whether anything was left out."""
    if lines <= 0:
        return "", bool(data)
    parts = data.decode("utf-8", "replace").split("\n")
    if parts[-1] == "":
        parts.pop()
    cut = len(parts) > lines
    # Progress bars redraw a line with \r: only what was drawn last is kept.
    parts = [ANSI.sub("", part.rstrip("\r").rsplit("\r", 1)[-1]) for part in parts[-lines:]]
    text = "".join(f"{part}\n" for part in parts)
    encoded = text.encode()
    if len(encoded) > limit:
        text, cut = encoded[-limit:].decode("utf-8", "ignore"), True
    return text, cut


def size_text(count: int) -> str:
    return f"{count / (1 << 20):.1f} MB" if count >= 1 << 20 else f"{(count + 1023) >> 10} KB"


# --- commands to suggest ----------------------------------------------------

def _paths(paths: list) -> list:
    # A name that looks like an option is written as ./-name.
    return [f"./{path}" if path.startswith("-") else path for path in paths]


def _results(outputs: list, changed: bool, into: str | None) -> list:
    words = []
    for path in _paths(outputs):
        words += ["-o", path]
    if changed:
        words.append("--changed")
    if (outputs or changed) and into:
        words += ["--into", portable.typed_path(into)]
    return words


def wait_command(job_id: str, host: str | None, outputs: list, into: str | None,
                 changed: bool = False, *, json: bool = False,
                 max_wait: float | None = None, tail: int | None = None) -> str:
    """The command that picks a job up again without losing where its results go."""
    words = ["runthere", "wait", job_id]
    if json:
        words.append("--json")
    if host:
        words += ["--host", host]
    if max_wait is not None:
        words += ["--max-wait", f"{max_wait:g}"]
    if tail is not None:
        words += ["--tail", str(tail)]
    return portable.join_command(words + _results(outputs, changed, into))


def pull_command(job_id: str, host: str | None, paths: list, changed: bool = False,
                 into: str | None = None, options: tuple = ()) -> str:
    words = ["runthere", "pull", job_id, *_paths(paths), *options]
    if host:
        words += ["--host", host]
    if changed:
        words.append("--changed")
    if into:
        words += ["--into", portable.typed_path(into)]
    return portable.join_command(words)


def _common(args, host: str | None) -> list:
    return (["--json"] if args.json else []) + (["--host", host] if host else [])


def _run_command(args, host: str | None) -> str:
    """The same `run` again: it continues the upload, or attaches to the job."""
    words = ["runthere", "run", *_common(args, host)]
    wait = MAX_WAIT if args.max_wait is None else args.max_wait
    words += ["--max-wait", f"{wait:g}", "--dir", portable.typed_path(str(Path(args.dir).resolve()))]
    if args.name is not None:
        words.append(f"--name={args.name}")
    if args.env_file:
        words += ["--env-file", portable.typed_path(str(Path(args.env_file).resolve()))]
    for item in args.env:
        words += ["--env", item]
    if args.timeout is not None:
        words += ["--timeout", str(args.timeout)]
    if args.no_queue:
        words.append("--no-queue")
    if args.detach:
        words.append("--detach")
    if args.workspace:
        words.append("--workspace")
    if args.tail is not None:
        words += ["--tail", str(args.tail)]
    words += _results(args.output, args.changed, None)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    return portable.join_command(words + ["--", *command])


def nothing_to_list(state: str | None, job: dict | None, links: list | None) -> bool:
    """A job that did not succeed and changed no file, so that a path it was asked for
    is not there: `jobs JOB_ID` would show an empty list and lead away from why."""
    changes = (job or {}).get("changes")
    return state != "succeeded" and not links and isinstance(changes, dict) and bool(changes) \
        and not any(changes.get(key) for key in ("added", "modified", "unlisted"))


def next_command(args, out: Outcome, exit_code: int) -> str | None:
    """One command that gets further than this one did, or None. Running it, and
    then whatever it suggests, always comes to an end. It never holds --follow,
    --new, cancel or rm, nor anything a worker said except a checked job ID."""
    name = args.command_name
    kind = out.error["type"] if out.error else None
    # A `pull` of an unfinished job is refused as busy: `wait` gets its results.
    early = name == "pull" and kind == "busy" and out.state in ("queued", "running")
    # Not `check` at itself, and nothing for a `run` or another command refused as busy.
    if name == "check" or kind == "usage" or (kind == "busy" and not early) or out.unpaired:
        return None
    host = out.host or getattr(args, "host", None)
    if early:
        wait = MAX_WAIT if args.max_wait is None else args.max_wait
        return wait_command(args.job_id, host, args.paths, out.into, args.changed,
                            json=args.json, max_wait=wait)

    def simple(*words: str, tail: tuple = ()) -> str:
        return portable.join_command(["runthere", *words, *_common(args, host), *tail])

    unfinished = exit_code == 75 and out.unfinished  # then `wait` is what gets further
    if kind in ("unreachable", "auth", "certificate") and not unfinished:
        if name == "run" and not out.job and not args.host:
            # Nothing was sent to the default worker: `check` for all shows the others.
            host = None
        return simple("check")
    job_id = out.job and out.job.get("id")
    if not (isinstance(job_id, str) and JOB_ID.fullmatch(job_id)):
        job_id = None
    waiting = name in ("run", "wait")
    if waiting and (unfinished or (kind == "transfer" and out.progress)):
        if not job_id:
            return _run_command(args, host) if name == "run" else None
        wait = MAX_WAIT if args.max_wait is None else args.max_wait
        return wait_command(job_id, host, args.output, out.into, args.changed,
                            json=args.json, max_wait=wait, tail=args.tail)
    if name == "pull" and (unfinished or (kind == "transfer" and out.progress)):
        options = ["--json"] if args.json else []
        if args.max_wait is not None:
            options += ["--max-wait", f"{args.max_wait:g}"]
        return pull_command(args.job_id, host, args.paths, args.changed, out.into, tuple(options))
    if kind == "transfer":
        if out.unanswered:  # running it again could run the job twice
            return simple("jobs")
        return simple("check")
    if job_id and (waiting or name == "pull"):
        missing = kind == "not_found" and not nothing_to_list(out.state, out.job,
                                                              out.data.get("links"))
        if kind in ("conflict", "too_large") or missing or out.skipped:
            return simple("jobs", job_id)
        if waiting and out.state in ("failed", "timeout") and out.truncated:
            return simple("logs", job_id, tail=("--tail", "200"))
    return None
