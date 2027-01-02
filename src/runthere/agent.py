"""Teaching coding agents to use runthere: one skill file, where they look for skills.

Codex, Cursor and Gemini CLI read `.agents/skills/`, Claude Code reads `.claude/skills/`,
both under the home directory and under a project. No instruction file of the user's
is edited.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

from . import RunthereError, portable

SKILL = Path(__file__).with_name("SKILL.md")
NAME = "runthere"
SHORT = """\
Use runthere when a command is too heavy for this machine and another machine you own is available.

Run `runthere check --json`, then `runthere run --json --max-wait 90 -- <command>`. While `next` is not null, run it. Read `state`, `job.exit_code`, `output_tail` and `error`. Exit code 75 means not finished, not failed: do not submit the command again (only with `state` `failed` is it the job's own). Before the `--`, add `-o PATH` to download results, which otherwise stay on that machine, and `--host NAME` to pick a machine.

Never pair, log in, or manage tokens: never run `pair`, `login`, `token`, `new-token`, `code`, `revoke` or `forget`. Never run `use`, `rename`, `serve`, `tunnel`, `setup`, `service install`, `service remove`, `worker clean` or `worker reset`, and not `worker pause`, `worker resume` or `worker stop` unless the user asks. Do not send secrets with `--env` or `--env-file` unless the user asks. Run only what the task needs.

Full instructions: `runthere agent show`
"""


def _mkdir(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except FileExistsError as exc:
        link = Path(exc.filename)
        if portable.is_link(link) and not link.exists():
            raise RunthereError(f"{link} points nowhere; repair the link or remove it and try again",
                                "usage") from None
        raise


def _write(folder: Path) -> None:
    """Put the skill in `folder`, replacing what is there without writing through a link."""
    _mkdir(folder)
    fd, temporary = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(SKILL.read_bytes())
        os.chmod(temporary, 0o644)
        portable.replace(temporary, folder / "SKILL.md")
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def _link(folder: Path, shared: Path) -> str:
    """Make `folder` show the skill in `shared`; how it was done."""
    _mkdir(folder.parent)
    if portable.is_link(folder):  # a junction is not a symlink, and is not followed either
        folder.unlink()  # ours by its name, wherever it pointed
    elif folder.is_dir():
        if folder.samefile(shared):  # the two skills folders are one already
            return "shared"
        _write(folder)
        return "written"
    elif folder.exists():
        raise RunthereError(f"{folder} is a file; remove it and try again", "usage")
    try:
        os.symlink(os.path.relpath(os.path.realpath(shared), os.path.realpath(folder.parent)),
                   folder, target_is_directory=True)
    except (OSError, ValueError):  # no right to make links (Windows), or another drive
        _write(folder)
        return "copy"
    return "link"


def _inside(root: Path, targets: list) -> None:
    """A project may hold links made by others: nothing of it may lead outside."""
    real = Path(os.path.realpath(root))
    for target in targets:
        for path in (target, target / "SKILL.md"):
            if not Path(os.path.realpath(path)).is_relative_to(real):
                raise RunthereError(f"{path} leads outside the project; nothing was written",
                                    "usage")


def _skill_folders(project: Path | None) -> tuple[Path, Path]:
    base = project if project is not None else Path.home()
    claude = base / ".claude"
    if project is None and os.environ.get("CLAUDE_CONFIG_DIR"):
        claude = Path(os.environ["CLAUDE_CONFIG_DIR"])
    return base / ".agents" / "skills" / NAME, claude / "skills" / NAME


def outdated(project: Path) -> list[dict[str, str]]:
    """Installed copies that differ from the package, with their update commands."""
    # Line endings aside: git may check a project's copy out with CRLF on Windows.
    expected = SKILL.read_bytes().replace(b"\r\n", b"\n")
    seen: set[Path] = set()
    result = []
    for root in (None, project):
        command = "runthere agent install" if root is None else "runthere agent install --project"
        for folder in _skill_folders(root):
            path = folder / "SKILL.md"
            try:
                resolved = path.resolve(strict=True)
                if root is not None and not resolved.is_relative_to(root.resolve()):
                    continue
                if resolved in seen or not resolved.is_file():
                    continue
                seen.add(resolved)
                with resolved.open("rb") as handle:
                    if handle.read(2 * len(expected) + 1).replace(b"\r\n", b"\n") != expected:
                        result.append({"path": str(path), "command": command})
            except (OSError, RuntimeError):
                continue
    return result


def install(project: Path | None = None, directory: str | None = None) -> list[dict]:
    """Install for every agent of this user, for a project's, or into one skills
    folder. Returns `{"path", "how"}` for each folder."""
    if directory is not None:
        folder = Path(directory).expanduser() / NAME
        for place in (folder.parent, folder):
            if place.exists() and not place.is_dir():
                raise RunthereError(f"--dir {directory}: {place} is not a folder", "usage")
        _write(folder)
        return [{"path": str(folder), "how": "written"}]
    shared, linked = _skill_folders(project)
    if project is not None:
        _inside(project, [shared, linked])
    _write(shared)
    return [{"path": str(shared), "how": "written"},
            {"path": str(linked), "how": _link(linked, shared)}]
