"""`runthere check`: this machine against another one, to decide where to run something."""

from __future__ import annotations

import os
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import RunthereError, Unreachable, __version__, access, manifest, system, upload
from .client import ADDRESS_REPLACED
from .download import printable
from .report import size_text
from .store import user_home

LINK_BYTES = 4 << 20  # posted to measure the speed of the link
PROBE_BYTES = 256 << 10  # tried first: on a slow link it is all that is posted
OVERVIEW_SECONDS = 5  # for each worker of an overview to answer
NONSENSE = "the worker sent a reply that makes no sense"


def here(folder: Path, with_tools: bool = True) -> dict:
    facts = {**system.describe(folder), "version": __version__}
    if with_tools:
        facts["tools"], facts["tools_complete"] = system.tools()
    return facts


def _there(worker, name: str) -> dict:
    status = worker.status()
    version = status.get("version")
    status["version"] = version if isinstance(version, str) and version else None
    status["token"] = access.token_report(status, time.time())  # None from an older worker
    reply = worker.tools()
    found = reply.get("tools")
    status.update(
        name=name, address=f"{worker.host}:{worker.port}",
        tools={key: value for key, value in found.items() if key in system.TOOL_NAMES}
        if isinstance(found, dict) else {},
        tools_complete=reply.get("complete") is True,
    )
    if reply.get("note"):
        status["tools_note"] = str(reply["note"])
    return status


def _link(worker) -> dict:
    latency = worker.echo(b"")
    size = PROBE_BYTES
    seconds = worker.echo(os.urandom(size))  # random, so nothing can compress it
    if seconds < 1:  # fast enough for a larger one, which measures better
        size = LINK_BYTES
        seconds = worker.echo(os.urandom(size))
    speed = size / (1 << 20) / max(seconds, 1e-6)
    return {"latency_ms": round(latency * 1000, 1),
            "mb_per_s": round(speed, 1 if speed >= 1 else 2)}


def _project(worker, directory: Path, limit: int) -> dict | None:
    """What a run from `directory` would upload; None where run refuses to."""
    directory = directory.resolve()
    user = user_home()
    if (directory in ((user.resolve(),) if user else ()) or directory == Path(directory.anchor)
            or manifest.home_held(directory)):
        return None
    project = upload.Project(directory)
    facts = {"files": len(project.files), "bytes": project.size(), "upload_bytes": None}
    if facts["bytes"] > limit:
        facts["note"] = f"over the worker's {limit >> 20} MB limit"
        return facts
    reply = worker.post_job({
        "command": ["true"], "env": {}, "timeout": None, "no_queue": False, "dry_run": True,
        "new": False, "submit_id": secrets.token_hex(16),
        "project": directory.name.encode("utf-8", "replace").decode()[:255],
        "files": list(project.files.values()), "dirs": project.dirs,
    }, 60)
    sizes = {entry[4]: entry[1] for entry in project.files.values()}
    facts["upload_bytes"] = sum(sizes[digest] - offset for digest, offset in reply["missing"])
    return facts


def detail(worker, name: str, directory: Path) -> dict:
    """Everything about one worker, next to the same about this machine."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        local = pool.submit(here, directory)
        data = {"there": _there(worker, name)}
        data["here"] = local.result()
    try:
        data["link"] = _link(worker)
    except Unreachable:  # it has just answered twice: the link is what failed
        data["link"] = None
        data["link_note"] = "the speed test did not get through; the link is slow or unsteady"
    except RunthereError as exc:
        data["link"] = None
        data["link_note"] = str(exc)
    try:
        data["project"] = _project(worker, directory, int(data["there"]["max_upload_bytes"]))
        if data["project"] is None:
            data["project_note"] = ("not looked at in a home or root directory, or one that "
                                    "holds your home directory")
    except (RunthereError, OSError, KeyError, TypeError, ValueError) as exc:
        data["project"] = None
        data["project_note"] = str(exc)
    return data


def overview(workers: list, directory: Path) -> dict:
    """One line for each `(name, is default, connect)`, asked at the same time."""
    def ask(entry) -> dict:
        name, default, connect = entry
        found = {"name": name, "default": default, "reachable": True, "error": None}
        try:
            worker = connect()
            worker.deadline = time.monotonic() + OVERVIEW_SECONDS
            status = worker.status()
            for key in ("os", "cpus", "load", "memory_gb", "disk_free_gb", "gpus", "power",
                        "running", "queued", "slots"):
                found[key] = status[key]
            version = status.get("version")
            if "keep_days" in status:
                found["keep_days"] = status["keep_days"]
            found["version"] = version if isinstance(version, str) and version else None
            found["paused"] = status.get("paused") is True
            found["refusing_on_battery"] = status.get("refusing_on_battery") is True
            found["refusing_on_disk"] = status.get("refusing_on_disk") is True
            image = status.get("docker_image")  # None: jobs run as the worker's user
            found["docker_image"] = image if isinstance(image, str) else None
            found["docker_network"] = status.get("docker_network")
            limits = status.get("limits")  # None from an older worker
            found["limits"] = limits if isinstance(limits, dict) else None
            found["token"] = access.token_report(status, time.time())
        except RunthereError as exc:
            found.update(reachable=not isinstance(exc, Unreachable), error=str(exc), error_type=exc.kind)
        except (KeyError, TypeError, ValueError, AttributeError):
            found["error"] = NONSENSE
            found["error_type"] = "internal"
        return found

    with ThreadPoolExecutor(max_workers=min(8, len(workers))) as pool:
        answers = list(pool.map(ask, workers))
    return {"workers": answers, "here": here(directory, with_tools=False)}


# --- for a person ----------------------------------------------------------

def _image(facts: dict) -> str:
    """The image jobs run in, and whether their containers have a network."""
    offline = ", without network" if facts.get("docker_network") == "none" else ""
    return printable(str(facts["docker_image"])) + offline


def _cpu(facts: dict) -> str:
    load = "" if facts["load"] is None else f", load {facts['load']}"  # Windows has none
    return f"{facts['cpus']} CPUs{load}"


def _memory(facts: dict) -> str:
    memory = facts["memory_gb"]
    free = "" if memory["available"] is None else f"{memory['available']} GB free of "
    return f"{free}{memory['total']} GB"


def _gpu(facts: dict) -> str:
    return "; ".join(f"{gpu['name']} ({gpu['memory_free_mb']} of {gpu['memory_total_mb']} MB free, "
                     f"{gpu['busy_percent']}% busy)" for gpu in facts["gpus"]) or "none detected"


def _power(facts: dict) -> str:
    source, percent = facts["power"]["source"], facts["power"]["battery_percent"]
    return (source or "unknown") + ("" if percent is None else f", battery at {percent}%")


def _state(facts: dict) -> str:
    free = facts["running"] + facts["queued"] < facts["slots"]
    word = "paused" if facts.get("paused") is True else "free" if free else "busy"
    if facts.get("refusing_on_disk") is True:
        word = "low on disk, takes no new jobs"
    if facts.get("refusing_on_battery") is True:
        word = "on battery, takes no new jobs"
    return f"{word} ({facts['running']} running, {facts['queued']} queued)"


UPDATE_GUIDE = "https://github.com/ApoorvSaxena0109/runthere/blob/main/docs/getting-started.md#update"


def version_advice(here: str, there: str, name: str = "The worker") -> str:
    """Which of two differing versions to upgrade, and how."""
    mine, theirs = (tuple(int(n) for n in re.findall(r"\d+", v)) for v in (here, there))
    # A development or pre-release version is not ordered by its numbers alone.
    plain = all(re.fullmatch(r"\d+(\.\d+)*", v) for v in (here, there))
    if plain and theirs < mine:
        advice = (f"{name} is older: upgrade runthere there, then restart `runthere serve` or "
                  "run `runthere service install` again there.")
    elif plain and mine < theirs:
        advice = "This computer is older: upgrade runthere here."
    else:
        advice = ("Upgrade the older one; on a worker, then restart `runthere serve` or run "
                  "`runthere service install` again.")
    return f"{advice} See {UPDATE_GUIDE}"


def _version_warning(mine: dict, there: dict) -> str | None:
    local, remote = mine.get("version"), there.get("version")
    if isinstance(local, str) and isinstance(remote, str) and local and remote and local != remote:
        return (f"Warning: runthere versions differ (here {local}, there {remote}). "
                + version_advice(local, printable(remote)))
    return None


def _limits(there: dict) -> str:
    """The limits in force there."""
    given = there.get("limits")
    if not isinstance(given, dict):  # an older worker
        return ""
    words = (("max_timeout", "{} s a job"), ("memory_mb", "{} MB of memory"),
             ("cpus", "{} CPUs"), ("processes", "{} processes"), ("job_disk_mb", "{} MB of files"),
             ("log_mb", "{} MB of output"), ("min_free_mb", "{} MB of disk kept free"),
             ("nice", "nice {}"))
    found = [text.format(f"{given[key]:g}") for key, text in words
             if type(given.get(key)) in (int, float) and given[key]]
    if given.get("approve") is True:
        found.append("each job needs its owner's approval")
    if given.get("allow_battery") is False:
        found.append("no new jobs on battery")
    return ", ".join(found)


def retention(info: dict) -> str:
    """Older workers do not report the cleanup interval."""
    days = info.get("keep_days")
    if type(days) not in (float, int) or not 0 <= days <= 100_000:
        return ""
    if days == 0:
        return "Jobs can be removed as soon as they finish."
    unit = "day" if days == 1 else "days"
    return f"Finished jobs can be removed after {days:g} {unit}."


def render(data: dict) -> list[str]:
    """The detailed report as lines of text."""
    there, mine = data["there"], data["here"]
    rows = [("", "here", "there")]
    for label, text in (("system", lambda f: f["os"]), ("CPU", _cpu), ("memory", _memory),
                        ("disk", lambda f: f"{f['disk_free_gb']} GB free"), ("GPU", _gpu),
                        ("version", lambda f: f.get("version") or "unknown"),
                        ("power", _power)):
        rows.append((label, text(mine), text(there)))
    for tool in system.TOOL_NAMES:
        if tool in mine["tools"] or tool in there["tools"]:
            rows.append((tool, mine["tools"].get(tool, "-"), there["tools"].get(tool, "-")))
    width = max(len(row[1]) for row in rows) + 3
    lines = [f"worker '{there['name']}' ({there['address']}): {_state(there)}, "
             f"{there['slots']} slot(s)"]
    lines += [f"  {label:<8}{left:<{width}}{right}" for label, left, right in rows]
    if note := retention(there):
        lines.append(f"  {note}")
    warning = _version_warning(mine, there)
    if warning:
        lines.append(warning)
    token = there.get("token")
    if token:
        lines.append(f"  your access: {access.until(token['expires'], token['hard_expires'])}")
        if token["warning"]:
            lines.append(f"  Warning: {token['warning']}")
    bounded = _limits(there)
    if bounded:
        lines.append(f"  Its owner's limits: {bounded}")
    if there.get("docker_image"):
        lines.append(f"  Jobs there run in {_image(there)}; the tools listed are those "
                     "inside it.")
    if there.get("tools_note"):
        lines.append(f"  tools there: {there['tools_note']}")
    if not (there["tools_complete"] and mine["tools_complete"]):
        lines.append("  The list of tools is not complete.")
    link = data["link"]
    lines.append(f"link: {link['latency_ms']} ms latency, {link['mb_per_s']} MB/s" if link
                 else f"link: not measured: {data['link_note']}")
    project = data["project"]
    if not project:
        lines.append(f"project: {data['project_note']}")
    else:
        upload_text = (project["note"] if project["upload_bytes"] is None
                       else f"{size_text(project['upload_bytes'])} not yet on the worker")
        lines.append(f"project: {project['files']} file(s), {size_text(project['bytes'])}; "
                     f"{upload_text}")
    return lines


def render_overview(data: dict) -> list[str]:
    def summary(facts: dict) -> str:
        return f"{facts['os']}  {_cpu(facts)}  memory {_memory(facts)}  GPU {_gpu(facts)}"

    width = max(len(worker["name"]) for worker in data["workers"] + [{"name": "here"}]) + 2
    lines = []
    for worker in data["workers"]:
        mark = "*" if worker["default"] else " "
        if worker["error"]:
            what = "unreachable" if not worker["reachable"] else "error"
            short = worker["error"].split(". Check")[0]
            if ADDRESS_REPLACED in worker["error"][len(short):]:  # cut off with the advice
                short += f". {ADDRESS_REPLACED}"
            text = f"{what}: {short}"
        else:
            try:
                version = worker.get("version") or "unknown"
                text = f"{_state(worker):<30}{summary(worker)}  runthere {version}"
            except (KeyError, TypeError, ValueError):
                text = f"error: {NONSENSE}"
        lines.append(f"{mark} {worker['name']:<{width}}{text}")
        if note := retention(worker):
            lines.append(f"    {note}")
        warning = _version_warning(data["here"], worker)
        if warning:
            lines.append(f"    {warning}")
        if not worker["error"] and worker.get("docker_image"):
            lines.append(f"    Jobs run in the Docker image {_image(worker)}")
        token = worker.get("token")
        if token and token["warning"]:
            lines.append(f"    Warning: {token['warning']}")
    version = data["here"].get("version") or "unknown"
    lines.append(f"  {'here':<{width}}{'':<30}{summary(data['here'])}  runthere {version}")
    lines.append("For the link speed, tools and upload size of one: runthere check --host NAME")
    return lines
