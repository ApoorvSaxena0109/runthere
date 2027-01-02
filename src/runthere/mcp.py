"""`runthere mcp`: runthere as tools for coding agents, over the Model Context Protocol.

The server speaks newline-delimited JSON-RPC 2.0 on standard input and output. Each tool
runs the ordinary command as a separate process, `runthere COMMAND ... --json`,
and hands on its `--json` reply, so a job behaves exactly as it does at the command line.
Standard output carries protocol messages only; everything else goes to standard error.

A tool call can take as long as a job does, so each runs in a thread of its own: the client
still gets its pings answered, can call other tools, and can take a call back.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from . import RunthereError, __version__, report

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")  # newest first
STILL_RUNNING = 75  # the exit code of a command that stopped waiting, not of a job that failed
DEFAULT_WAIT = 60  # seconds: a call that never comes back is worse than one that says "not yet"
LONGEST_WAIT = 3600
MARGIN = 30  # seconds the command gets beyond --max-wait before it is stopped
QUICK = 60  # seconds for commands that only ask the worker something
LAST_CALLS = 10  # seconds that running calls get to end once the client has gone
# `python -m runthere`, except that Python would look for modules in the current folder first.
# That is the project here, and its `json.py` or `secrets.py` must not run on this computer.
START = "import sys; sys.path[:] = [p for p in sys.path if p]; from runthere.cli import main; sys.exit(main())"
OUTPUT_CAP = 64 << 10  # bytes of text in one reply
STDERR_CAP = 2 << 10
DEFAULT_TAIL = 100
MAX_TAIL = 500
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = (
    -32700, -32600, -32601, -32602, -32603)

INSTRUCTIONS = (
    "These tools run commands on another machine the user owns, through runthere. Start with "
    "runthere_check. runthere_run waits at most max_wait seconds; if the reply says the job "
    "is still running, that is not a failure: do not submit the command again, call "
    "runthere_wait with the arguments the reply gives, and repeat until it is finished. "
    "Results stay on the worker unless you name them in outputs (or set changed). Never "
    "put a secret in a command or in a path."
)

READ_ONLY_INSTRUCTIONS = (
    "These tools look at another machine the user owns, through runthere. This server is "
    "read-only: it cannot run jobs, download files or cancel jobs. runthere_check shows what "
    "the worker has, runthere_jobs lists jobs, runthere_logs and runthere_wait read a job's "
    "output."
)

# Patterns that keep a value from being read as an option, or a variable name from holding a value.
NOT_AN_OPTION = "^[^-]"
JOB_ID_PATTERN = "^[0-9a-f]{12}$"
ENV_PATTERN = "^[A-Za-z_][A-Za-z0-9_]*$"


def _text(description: str, pattern: str | None = None) -> dict:
    schema: dict = {"type": "string", "minLength": 1, "description": description}
    if pattern:
        schema["pattern"] = pattern
    return schema


def _paths(description: str) -> dict:
    return {"type": "array", "items": _text("A path relative to the project folder.", NOT_AN_OPTION),
            "description": description}


PROJECT_DIR = _text(
    "The project folder, as an absolute path (or relative to the folder the server was started "
    "in). It must exist. The job's files are read from it and results are written into it.")
WORKER = _text(
    "Name of a saved worker (runthere_workers lists them). Leave out to use the default worker.",
    NOT_AN_OPTION)
JOB_ID = _text("The 12-character job ID that runthere_run, or runthere_jobs, gave.", JOB_ID_PATTERN)
MAX_WAIT = {"type": "number", "minimum": 1, "maximum": LONGEST_WAIT, "default": DEFAULT_WAIT,
            "description": (
                f"Stop waiting after this many seconds, counting upload, waiting and download "
                f"together (default {DEFAULT_WAIT}). The job keeps running on the worker; the "
                "reply then says so and gives the runthere_wait call that goes on. Some MCP "
                "clients end a call sooner than a long wait: lower this if yours does.")}
OUTPUTS = _paths(
    "Files or folders the job writes that you need back, such as dist/ or report.txt. They are "
    "downloaded into the project folder when the job has finished. Without this, results stay "
    "on the worker.")
CHANGED = {"type": "boolean", "description": (
    "Download everything the job added or changed, if it succeeds. Use outputs when you know "
    "which files you want.")}
TAIL = {"type": "integer", "minimum": 0, "maximum": MAX_TAIL, "description": (
    f"How many of the last lines of the job's output to include (default {DEFAULT_TAIL}).")}


class Refused(Exception):
    """The input cannot be used; the message says what to change."""


class Tool:
    """One tool: its schema, and how its input becomes a runthere command line."""

    def __init__(self, name: str, description: str, properties: dict, required: tuple,
                 build: Callable[[dict, "Settings"], tuple], *, read_only: bool,
                 destructive: bool = False, idempotent: bool = False,
                 downloads: tuple = ()):
        self.name = name
        self.description = description
        self.properties = properties
        self.required = required
        self.build = build
        self.read_only = read_only  # needs no write access: allowed with --read-only
        self.destructive = destructive
        self.idempotent = idempotent
        self.downloads = downloads  # inputs that write files here; hidden by --read-only

    def allowed(self, settings: "Settings") -> bool:
        return self.read_only or not settings.read_only

    def visible(self, settings: "Settings") -> dict:
        """The inputs this server offers: no choice of worker if one is pinned, no downloads
        if it is read-only."""
        hidden = set(self.downloads) if settings.read_only else set()
        if settings.worker:
            hidden.add("worker")
        return {key: value for key, value in self.properties.items() if key not in hidden}

    def schema(self, settings: "Settings") -> dict:
        properties = self.visible(settings)
        schema: dict = {"type": "object", "properties": properties, "additionalProperties": False}
        if self.required:
            schema["required"] = [key for key in self.required if key in properties]
        return schema

    def listing(self, settings: "Settings") -> dict:
        return {
            "name": self.name, "description": self.description,
            "inputSchema": self.schema(settings),
            "annotations": {"readOnlyHint": self.read_only and not self.downloads_in_use(settings),
                            "destructiveHint": self.destructive,
                            "idempotentHint": self.idempotent, "openWorldHint": True},
        }

    def downloads_in_use(self, settings: "Settings") -> bool:
        return bool(self.downloads) and not settings.read_only


class Settings:
    """What the person who started the server chose, which the agent cannot change."""

    def __init__(self, read_only: bool = False, worker: str | None = None,
                 environ: dict | None = None, python: str | None = None):
        self.read_only = read_only
        self.worker = worker
        self.environ = environ  # None: the server's own, when a command starts
        self.python = python or sys.executable


# --- checking input ---------------------------------------------------------------------

def _check(value, schema: dict, where: str) -> None:
    """Refuse `value` unless it fits the part of JSON Schema that the tools use."""
    kind = schema.get("type")
    if kind == "string":
        if not isinstance(value, str):
            raise Refused(f"`{where}` must be a string")
        if "\x00" in value:
            raise Refused(f"`{where}` must not contain a null character")
        if len(value) < schema.get("minLength", 0):
            raise Refused(f"`{where}` must not be empty")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            if schema["pattern"] == NOT_AN_OPTION:
                raise Refused(f"`{where}` must not start with '-', which would be read as an option")
            raise Refused(f"`{where}` is not valid: {value!r} does not match {schema['pattern']}")
    elif kind in ("integer", "number"):
        if isinstance(value, bool) or not isinstance(value, (int, float) if kind == "number" else int):
            raise Refused(f"`{where}` must be {'a whole number' if kind == 'integer' else 'a number'}")
        if value != value or value in (float("inf"), float("-inf")):
            raise Refused(f"`{where}` must be a finite number")
        if not schema.get("minimum", value) <= value <= schema.get("maximum", value):
            raise Refused(f"`{where}` must be from {schema.get('minimum')} to {schema.get('maximum')}")
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise Refused(f"`{where}` must be true or false")
    elif kind == "array":
        if not isinstance(value, list):
            raise Refused(f"`{where}` must be a list")
        if len(value) < schema.get("minItems", 0):
            raise Refused(f"`{where}` must have at least {schema['minItems']} item(s)")
        if len(value) > schema.get("maxItems", len(value)):
            raise Refused(f"`{where}` must have at most {schema['maxItems']} items")
        for number, item in enumerate(value):
            _check(item, schema["items"], f"{where}[{number}]")
    if "enum" in schema and value not in schema["enum"]:
        raise Refused(f"`{where}` must be one of: {', '.join(map(str, schema['enum']))}")


def validate(tool: Tool, arguments, settings: Settings) -> dict:
    """The input, if every key is one this tool takes here and every value fits."""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise Refused("the arguments must be an object")
    properties = tool.visible(settings)
    for key in arguments:
        if key in properties:
            continue
        if key == "worker" and settings.worker:
            raise Refused(f"this server is fixed to the worker {settings.worker!r}; leave out `worker`")
        if key in tool.downloads and settings.read_only:
            raise Refused(f"this server is read-only, so `{key}` is not available: "
                          "nothing can be downloaded")
        raise Refused(f"unknown input `{key}`; {tool.name} takes: {', '.join(properties) or 'nothing'}")
    for key in tool.required:
        if key in properties and key not in arguments:
            raise Refused(f"`{key}` is required")
    for key, value in arguments.items():
        _check(value, properties[key], key)
    return arguments


def project_folder(arguments: dict) -> str | None:
    """The folder a command runs in: it must be there."""
    chosen = arguments.get("project_dir")
    if chosen is None:
        return None
    folder = Path(chosen).expanduser()
    if not folder.is_dir():
        raise Refused(f"project_dir {chosen!r} is not a folder; give the project's absolute path")
    return str(folder.resolve())


# --- how each tool's input becomes a command line ---------------------------------------

def _option(name: str, value) -> list:
    return [f"--{name}={value}"]  # one word, so a value can never be read as an option


def _worker_options(arguments: dict, settings: Settings) -> list:
    chosen = settings.worker or arguments.get("worker")
    return _option("host", chosen) if chosen else []


def _wait_options(arguments: dict) -> list:
    return _option("max-wait", f"{arguments.get('max_wait', DEFAULT_WAIT):g}")


def _download_options(arguments: dict) -> list:
    words = []
    for path in arguments.get("outputs", []):
        words += _option("output", path)
    if arguments.get("changed"):
        words.append("--changed")
    if "into" in arguments:
        words += _option("into", arguments["into"])
    return words


def _tail_options(arguments: dict) -> list:
    return _option("tail", arguments.get("tail", DEFAULT_TAIL))


def build_workers(arguments: dict, settings: Settings) -> tuple:
    return ["hosts", "--json"], None, QUICK


def build_check(arguments: dict, settings: Settings) -> tuple:
    return ["check", "--json", *_worker_options(arguments, settings)], None, 120


def build_run(arguments: dict, settings: Settings) -> tuple:
    command = arguments["command"]
    if not command[0].strip():
        raise Refused("`command[0]` is the program to run; it must not be empty")
    argv = ["run", "--json", *_worker_options(arguments, settings), *_wait_options(arguments)]
    for name in arguments.get("env_names", []):
        argv += _option("env", name)
    argv += _download_options(arguments)
    if "timeout" in arguments:
        argv += _option("timeout", arguments["timeout"])
    for flag in ("workspace", "detach"):
        if arguments.get(flag):
            argv.append(f"--{flag}")
    argv += ["--", *command]
    wait = arguments.get("max_wait", DEFAULT_WAIT)
    return argv, project_folder(arguments), wait + MARGIN


def build_jobs(arguments: dict, settings: Settings) -> tuple:
    argv = ["jobs", "--json", *_worker_options(arguments, settings)]
    if "job_id" in arguments:
        if {"states", "newest", "here"} & set(arguments):
            raise Refused("`states`, `newest` and `here` filter a list; leave out `job_id`")
        argv.append(arguments["job_id"])
    for state in arguments.get("states", []):
        argv += _option("state", state)
    if "newest" in arguments:
        argv += ["-n", str(arguments["newest"])]
    if arguments.get("here"):
        argv.append("--here")
    return argv, project_folder(arguments), QUICK


def build_wait(arguments: dict, settings: Settings) -> tuple:
    argv = ["wait", "--json", *_worker_options(arguments, settings), *_wait_options(arguments),
            *_tail_options(arguments), *_download_options(arguments), arguments["job_id"]]
    return argv, project_folder(arguments), arguments.get("max_wait", DEFAULT_WAIT) + MARGIN


def build_logs(arguments: dict, settings: Settings) -> tuple:
    argv = ["logs", "--json", *_worker_options(arguments, settings), *_tail_options(arguments),
            arguments["job_id"]]
    return argv, project_folder(arguments), QUICK


def build_pull(arguments: dict, settings: Settings) -> tuple:
    paths = arguments.get("paths", [])
    if not paths and not arguments.get("changed"):
        raise Refused("name the files to download in `paths`, or set `changed`")
    if paths and arguments.get("changed"):
        raise Refused("give `paths` or `changed`, not both")
    argv = ["pull", "--json", *_worker_options(arguments, settings), *_wait_options(arguments)]
    if arguments.get("changed"):
        argv.append("--changed")
    if "into" in arguments:
        argv += _option("into", arguments["into"])
    argv += [arguments["job_id"], *paths]
    return argv, project_folder(arguments), arguments.get("max_wait", DEFAULT_WAIT) + MARGIN


def build_cancel(arguments: dict, settings: Settings) -> tuple:
    ids = arguments.get("job_ids", [])
    if bool(ids) == bool(arguments.get("all")):
        raise Refused("give `job_ids`, or set `all` to cancel every unfinished job, not both and not neither")
    argv = ["cancel", "--json", *_worker_options(arguments, settings)]
    argv += ["--all"] if arguments.get("all") else ids
    return argv, project_folder(arguments), QUICK


def _tools() -> list:
    into = _text("Folder to download into. Default: the project the job came from.", NOT_AN_OPTION)
    return [
        Tool("runthere_workers",
             "List the workers saved on this computer: name, address and which is the default. "
             "Use it to see which machines runthere_check and runthere_run can use.",
             {}, (), build_workers, read_only=True, idempotent=True),
        Tool("runthere_check",
             "Show what the worker has that this computer does not: operating system, CPUs, "
             "memory, disk, GPUs and installed tools, and whether this computer can reach it. "
             "Run it before the first runthere_run, to choose the right machine and command.",
             {"worker": WORKER}, (), build_check, read_only=True, idempotent=True),
        Tool("runthere_run",
             "Send the project folder to the worker, run a command there and wait for it. "
             "Use it for heavy commands such as builds, tests and training. The command is an "
             "array, not a shell string: [\"python3\", \"-m\", \"pytest\", \"-q\"]; to use a pipe "
             "or `&&`, run [\"sh\", \"-c\", \"...\"]. The reply holds the job's state and "
             "exit_code, and the end of its output in output_tail. If the job is still running "
             "when max_wait is up, the reply says so under `mcp`: that is not a failure, so do "
             "not submit the command again; call runthere_wait as it says. Files the job writes "
             "stay on the worker unless named in outputs. `next` in the reply is a command line "
             "for a shell; use `mcp.next_tool` instead.",
             {"command": {"type": "array", "minItems": 1, "items": {"type": "string"},
                          "description": "The program and its arguments, one string each, run "
                                         "in the project folder on the worker."},
              "project_dir": PROJECT_DIR, "outputs": OUTPUTS,
              "env_names": {
                  "type": "array", "items": _text(
                      "The name of a variable, such as HF_TOKEN.", ENV_PATTERN),
                  "description": ("Names of environment variables to pass to the job, taking the "
                                  "value from the environment this server runs in. Give names "
                                  "only, never KEY=value: values would be visible to other "
                                  "users of the machine. Never put a secret in the command.")},
              "timeout": {"type": "integer", "minimum": 1, "maximum": 10 ** 9,
                          "description": "Stop the job after this many seconds."},
              "changed": CHANGED,
              "workspace": {"type": "boolean", "description": (
                  "Keep the project's folder on the worker from run to run, so that caches and "
                  "built files are still there next time.")},
              "detach": {"type": "boolean", "description": (
                  "Submit the job and return at once with its ID; fetch the outcome later with "
                  "runthere_wait. Use it for jobs of unknown length.")},
              "max_wait": MAX_WAIT, "worker": WORKER},
             ("command", "project_dir"), build_run, read_only=False, downloads=("outputs", "changed")),
        Tool("runthere_jobs",
             "List your jobs on the worker, newest last, or show one job with what it changed. "
             "Use it to find a job after losing its ID, or to see whether anything is still "
             "running.",
             {"job_id": JOB_ID,
              "states": {"type": "array", "items": {"type": "string", "enum": list(report.STATES)},
                         "description": "Only jobs in these states."},
              "newest": {"type": "integer", "minimum": 1, "maximum": 1000,
                         "description": "Only the newest N matching jobs."},
              "here": {"type": "boolean", "description": (
                  "Only jobs started from project_dir on this computer.")},
              "project_dir": PROJECT_DIR, "worker": WORKER},
             (), build_jobs, read_only=True, idempotent=True),
        Tool("runthere_wait",
             "Wait for a job that runthere_run left running (or started with detach), then "
             "report its outcome and the end of its output, and download outputs. Waits at most "
             "max_wait seconds; if the reply says the job is still running, call it again.",
             {"job_id": JOB_ID, "max_wait": MAX_WAIT, "tail": TAIL, "outputs": OUTPUTS,
              "changed": CHANGED, "into": into, "project_dir": PROJECT_DIR, "worker": WORKER},
             ("job_id",), build_wait, read_only=True, idempotent=True,
             downloads=("outputs", "changed", "into")),
        Tool("runthere_logs",
             "Print the last lines of a job's output, whether it is running or finished. Use "
             "it to read more than runthere_run or runthere_wait showed.",
             {"job_id": JOB_ID, "tail": TAIL, "project_dir": PROJECT_DIR, "worker": WORKER},
             ("job_id",), build_logs, read_only=True, idempotent=True),
        Tool("runthere_pull",
             "Download files from a finished job into the project folder, without waiting: "
             "name them in paths, or set changed for everything the job added or changed. "
             "Files that you edited meanwhile are not overwritten; they are reported as conflicts.",
             {"job_id": JOB_ID,
              "paths": _paths("Files or folders to download, such as dist/ or report.txt."),
              "changed": CHANGED, "into": into, "max_wait": MAX_WAIT,
              "project_dir": PROJECT_DIR, "worker": WORKER},
             ("job_id",), build_pull, read_only=False, idempotent=True),
        Tool("runthere_cancel",
             "Stop jobs on the worker: the ones named in job_ids, or every unfinished job of "
             "yours with all. A cancelled job cannot be resumed. Cancel only what you started "
             "and no longer need.",
             {"job_ids": {"type": "array", "items": JOB_ID, "description": "Jobs to stop."},
              "all": {"type": "boolean", "description": "Stop all of your unfinished jobs."},
              "project_dir": PROJECT_DIR, "worker": WORKER},
             (), build_cancel, read_only=False, destructive=True),
    ]


TOOLS = {tool.name: tool for tool in _tools()}


# --- running a command and shaping its reply --------------------------------------------

def clip(text: str, limit: int) -> str:
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return text
    return data[-limit:].decode("utf-8", "replace")


def _fit(reply: dict) -> str:
    """The reply as JSON text of at most OUTPUT_CAP bytes: the end of the output goes first."""
    text = json.dumps(reply)
    if len(text.encode()) <= OUTPUT_CAP:
        return text
    tail = reply.get("output_tail")
    if isinstance(tail, str):
        note = {"truncated": "output_tail was shortened to its last part; runthere_logs with "
                             "a smaller tail shows the end of the output"}
        bare = {**reply, "output_tail": "", "mcp": {**reply.get("mcp", {}), **note}}
        room = OUTPUT_CAP - len(json.dumps(bare).encode()) - 64  # escapes may grow the text
        if room > 0:
            reply = {**bare, "output_tail": clip(tail, room // 2)}
            text = json.dumps(reply)
    if len(text.encode()) > OUTPUT_CAP:
        text = json.dumps({"mcp": {"truncated": "the reply was too long and was cut short"},
                           "text": clip(text, OUTPUT_CAP // 2)})
    return text


def _next_wait(arguments: dict, job_id: str) -> dict:
    """The runthere_wait call that goes on with a job, with the options of this call."""
    follow = {"job_id": job_id}
    for key in ("project_dir", "worker", "outputs", "changed", "into"):
        if key in arguments:
            follow[key] = arguments[key]
    return {"name": "runthere_wait", "arguments": follow}


def _annotate(tool: Tool, arguments: dict, reply: dict, code: int) -> tuple:
    """Add what an MCP client needs to the CLI's reply; whether the call failed."""
    state = reply.get("state")
    job = reply.get("job") or {}
    job_id = job.get("id") if isinstance(job, dict) else None
    # A job that exits 75 itself is finished: `state` tells it from a command that stopped waiting.
    unfinished = code == STILL_RUNNING and state not in ("succeeded", "failed", "cancelled",
                                                         "timeout", "lost")
    info: dict = {}
    if unfinished and tool.name in ("runthere_run", "runthere_wait", "runthere_pull"):
        if tool.name == "runthere_pull":
            info = {"outcome": "still_running",
                    "note": "The download did not finish within max_wait. Call runthere_pull "
                            "again with the same arguments to fetch the rest."}
        elif job_id and job.get("waits_for") == "approval":
            info = {"outcome": "waits_for_approval", "job_id": job_id,
                    "note": f"Job {job_id} has not started: the worker's owner has to approve it. "
                            "Tell the user, who can run this on the worker: runthere worker approve "
                            f"{job_id}. Do not submit the command again. Once it is approved, call "
                            "runthere_wait with next_tool.arguments.",
                    "next_tool": _next_wait(arguments, job_id)}
        elif job_id:
            info = {"outcome": "still_running", "job_id": job_id,
                    "note": f"Job {job_id} is still running on the worker; it was not stopped. "
                            "This is not a failure and the command must not be submitted again. "
                            "Call runthere_wait with next_tool.arguments, and repeat until the "
                            "outcome is no longer still_running.",
                    "next_tool": _next_wait(arguments, job_id)}
        else:
            info = {"outcome": "still_running",
                    "note": "max_wait ran out before the job was submitted. Call runthere_run "
                            "again with the same arguments and a larger max_wait."}
        return info, False
    if code == 0:
        return {"outcome": "succeeded"}, False
    if reply.get("error"):
        return {"outcome": "error"}, True
    return {"outcome": "job_failed",
            "note": "The command ran on the worker and exited with a non-zero status."}, True


class Call:
    """A tool call under way, and the command it runs. Ending the command leaves the job
    alone, as a lost connection does."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self.stopped = False  # nobody waits for its reply any more

    def start(self, argv: list, **options) -> subprocess.Popen:
        with self._lock:
            if self.stopped:
                raise Refused("the call was cancelled")
            self._process = subprocess.Popen(argv, **options)
            return self._process

    def stop(self) -> None:
        with self._lock:
            self.stopped = True
            if self._process is not None and self._process.poll() is None:
                self._process.terminate()


def run_command(tool: Tool, arguments: dict, settings: Settings, argv: list,
                folder: str | None, limit: float, call: Call) -> dict:
    """Run one tool's command; the tool result for the protocol."""
    environ = dict(os.environ if settings.environ is None else settings.environ)
    # The worker named here is the one used, whatever the environment says.
    if settings.worker:
        environ.pop("RUNTHERE_HOST", None)
    try:
        with call.start([settings.python, "-c", START, *argv], cwd=folder, env=environ,
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE) as process:
            try:
                out, err = process.communicate(timeout=limit)
            except BaseException:
                process.kill()
                raise
    except subprocess.TimeoutExpired:
        return failure(f"{tool.name} did not finish within {limit:g} seconds and was stopped. A "
                       "job that was already sent keeps running: runthere_jobs lists it, and "
                       "runthere_wait goes on with it. Try again with a smaller max_wait.")
    except OSError as exc:
        return failure(f"could not start runthere: {exc}")
    code = process.returncode
    error_text = err.decode("utf-8", "replace")
    try:
        reply = json.loads(out.decode("utf-8", "replace"))
        if not isinstance(reply, dict):
            raise ValueError("not an object")
    except ValueError:
        # Something other than runthere's own reply, such as argparse help or a crash.
        shown = clip(error_text or out.decode("utf-8", "replace"), STDERR_CAP).strip()
        if not call.stopped:
            log(f"{tool.name}: exit {code} and no result: {shown}")
        return failure(f"runthere exited with status {code} and gave no result"
                       + (f": {shown}" if shown else ""))
    if tool.name == "runthere_workers" and settings.worker:
        data = reply.get("data") or {}
        if isinstance(data.get("hosts"), list):
            data["hosts"] = [host for host in data["hosts"] if host.get("name") == settings.worker]
            data["hosts_total"] = len(data["hosts"])
    info, is_error = _annotate(tool, arguments, reply, code)
    reply["mcp"] = info
    text = _fit(reply)
    return {"content": [{"type": "text", "text": text}], "isError": is_error,
            "structuredContent": json.loads(text)}


def failure(message: str) -> dict:
    """A tool result for something that went wrong before or outside runthere's own reply."""
    return {"content": [{"type": "text", "text": message}], "isError": True}


def log(message: str) -> None:
    try:
        print(f"runthere mcp: {message}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


# --- the protocol -------------------------------------------------------------------------

def _error(ident, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def _is_id(value) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def _calls_in(message) -> list:
    """The IDs of the tool calls in a parsed message, or a batch of them."""
    return [one["id"] for one in (message if isinstance(message, list) else [message])
            if isinstance(one, dict) and one.get("method") == "tools/call" and _is_id(one.get("id"))]


class Server:
    """Answers JSON-RPC messages for one connection."""

    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings()
        self.protocol = PROTOCOLS[0]
        self._calls: dict = {}  # request ID: the call, from when it was read until it is done

    def tools(self) -> list:
        return [tool for tool in TOOLS.values() if tool.allowed(self.settings)]

    # Each handler returns the result, or raises Failure for a protocol error.
    def initialize(self, params) -> dict:
        if not isinstance(params, dict) or not isinstance(params.get("protocolVersion"), str):
            raise Failure(INVALID_PARAMS, "initialize needs params with a protocolVersion string")
        asked = params["protocolVersion"]
        self.protocol = asked if asked in PROTOCOLS else PROTOCOLS[0]
        lines = [READ_ONLY_INSTRUCTIONS if self.settings.read_only else INSTRUCTIONS]
        if self.settings.worker:
            lines.append(f"This server always uses the worker {self.settings.worker!r}.")
        return {"protocolVersion": self.protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "runthere", "version": __version__},
                "instructions": " ".join(lines)}

    def tools_list(self, params) -> dict:
        if params is not None and not isinstance(params, dict):
            raise Failure(INVALID_PARAMS, "params must be an object")
        return {"tools": [tool.listing(self.settings) for tool in self.tools()]}

    def expect(self, ident) -> None:
        """Note a call before its thread starts, so that it can be taken back from then on."""
        self._calls[ident] = Call()

    def cancelled(self, params) -> None:
        ident = params.get("requestId") if isinstance(params, dict) else None
        call = self._calls.get(ident) if _is_id(ident) else None
        if call is not None:
            call.stop()

    def stop(self) -> None:
        for call in list(self._calls.values()):
            call.stop()

    def tools_call(self, params, call: Call) -> dict:
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            raise Failure(INVALID_PARAMS, "tools/call needs params with the tool's name")
        tool = TOOLS.get(params["name"])
        if tool is None or not tool.allowed(self.settings):
            raise Failure(INVALID_PARAMS, f"unknown tool: {params['name']!r}")
        arguments = params.get("arguments")
        try:
            arguments = validate(tool, arguments, self.settings)
            argv, folder, limit = tool.build(arguments, self.settings)
            result = run_command(tool, arguments, self.settings, argv, folder, limit, call)
        except Refused as exc:
            return failure(str(exc))
        except RunthereError as exc:
            return failure(str(exc))
        if self.protocol == PROTOCOLS[-1]:
            result.pop("structuredContent", None)  # not part of that version
        return result

    def handle(self, message):
        """The reply to one parsed message, or None when none is due."""
        if isinstance(message, list):
            if not message:
                return _error(None, INVALID_REQUEST, "an empty batch is not a request")
            replies = [reply for reply in map(self.handle_one, message) if reply is not None]
            return replies or None
        return self.handle_one(message)

    def handle_one(self, message):
        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, "a message is a JSON object")
        has_id = "id" in message
        ident = message.get("id")
        if (message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str)
                or (has_id and not _is_id(ident))):
            return _error(ident if _is_id(ident) else None, INVALID_REQUEST,
                          'a request has "jsonrpc": "2.0", a string "method" and a string or '
                          "number \"id\"")
        method, params = message["method"], message.get("params")
        if not has_id:
            if method == "notifications/cancelled":
                self.cancelled(params)
            return None  # a notification (initialized, cancelled, ...): never answered
        call = (self._calls.get(ident) or Call()) if method == "tools/call" else None
        handlers = {"initialize": self.initialize, "tools/list": self.tools_list,
                    "tools/call": lambda given: self.tools_call(given, call), "ping": lambda _: {}}
        handler = handlers.get(method)
        if handler is None:
            return _error(ident, METHOD_NOT_FOUND, f"method not found: {method}")
        try:
            result = handler(params)
            if call is not None and call.stopped:
                return None  # taken back: the client expects no reply
            return {"jsonrpc": "2.0", "id": ident, "result": result}
        except Failure as exc:
            return _error(ident, exc.code, str(exc))
        except Exception as exc:  # one bad request must not end the server
            log(f"internal error in {method}: {type(exc).__name__}: {exc}")
            return _error(ident, INTERNAL_ERROR, f"internal error: {type(exc).__name__}")
        finally:
            if call is not None and self._calls.get(ident) is call:
                del self._calls[ident]

    def handle_line(self, line: bytes):
        """The reply to one line of input (bytes), or None."""
        message, problem = parse(line)
        return problem if message is None else self.handle(message)


def parse(line: bytes) -> tuple:
    """A line's message and None, or None and the reply it gets instead, if any."""
    if not line.strip():
        return None, None
    try:
        message = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None, _error(None, PARSE_ERROR, "the line is not valid JSON")
    if message is None:
        return None, _error(None, INVALID_REQUEST, "a message is a JSON object")
    return message, None


class Failure(Exception):
    """A JSON-RPC error to send."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def serve(settings: Settings | None = None, stdin=None, stdout=None) -> int:
    """Answer messages from `stdin` until it ends; replies go to `stdout`, one per line."""
    stdin = stdin or getattr(sys.stdin, "buffer", sys.stdin)
    stdout = stdout or getattr(sys.stdout, "buffer", sys.stdout)
    server = Server(settings)
    log(f"ready ({'read-only, ' if server.settings.read_only else ''}"
        f"{len(server.tools())} tools); waiting for a client on standard input")
    writing = threading.Lock()
    threads: list = []

    def send(reply) -> None:
        if reply is not None:
            with writing:
                stdout.write(json.dumps(reply).encode("ascii") + b"\n")
                stdout.flush()

    def answer(message) -> None:
        try:
            reply = server.handle(message)
        except Exception as exc:  # never stop for one line
            log(f"internal error: {type(exc).__name__}: {exc}")
            reply = _error(None, INTERNAL_ERROR, "internal error")
        send(reply)

    def answer_later(message) -> None:
        with contextlib.suppress(OSError, ValueError):  # the client went away
            answer(message)

    patience: float = 0
    try:
        for line in stdin:
            if isinstance(line, str):
                line = line.encode("utf-8", "replace")
            message, problem = parse(line)
            if message is None:
                send(problem)
                continue
            calls = _calls_in(message)
            if not calls:
                answer(message)
                continue
            for ident in calls:
                server.expect(ident)
            threads = [thread for thread in threads if thread.is_alive()]
            threads.append(threading.Thread(target=answer_later, args=(message,), daemon=True))
            threads[-1].start()
        patience = LAST_CALLS  # all was asked; what is nearly done may still be read
    except (BrokenPipeError, KeyboardInterrupt):
        pass  # the client went away
    except OSError as exc:
        log(f"connection lost: {exc}")
    try:
        _join(threads, patience)
    except KeyboardInterrupt:
        pass
    server.stop()
    _join(threads, 5)
    return 0


def _join(threads: list, seconds: float) -> None:
    end = time.monotonic() + seconds
    for thread in threads:
        thread.join(max(0, end - time.monotonic()))
