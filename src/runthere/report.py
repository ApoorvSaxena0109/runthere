"""The one JSON object that `--json` prints."""

from __future__ import annotations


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
        self.error: dict | None = None

    def fail(self, kind: str, message: str) -> None:
        """Remember what went wrong; the first problem is the one reported."""
        if not self.error:
            self.error = {"type": kind, "message": message}

    def envelope(self, exit_code: int, next_command: str | None = None) -> dict:
        return {
            "ok": exit_code == 0, "command": self.command, "state": self.state,
            "exit_code": exit_code, "job": self.job, "output_tail": self.output_tail,
            "downloaded": self.downloaded, "conflicts": self.conflicts, "skipped": self.skipped,
            "unchanged_total": self.unchanged, "data": self.data, "error": self.error,
            "next": next_command,
        }


def size_text(count: int) -> str:
    return f"{count / (1 << 20):.1f} MB" if count >= 1 << 20 else f"{(count + 1023) >> 10} KB"
