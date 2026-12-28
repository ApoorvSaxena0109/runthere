"""Run client commands against a temporary worker and check their output."""

import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from helpers import environment
from workercase import WorkerCase

from runthere import security

CLOSED_TOKEN = security.encode_token("127.0.0.1", 9, "00" * 32, "nobody-listens")
KEYS = {"ok", "command", "state", "exit_code", "job", "output_tail", "downloaded",
        "downloaded_total", "conflicts", "conflicts_total", "skipped", "skipped_total",
        "unchanged_total", "data", "error", "next"}


class ResultCommandCase(WorkerCase):
    def setUp(self):
        super().setUp()
        self.user_home = self.root / "user"
        self.user_home.mkdir()
        self.login("box", self.server)

    def login(self, name, server):
        secret = server.auth.issue(name)[1]
        token = security.encode_token("127.0.0.1", server.server_address[1], server.fingerprint,
                                      secret)
        self.ok("login", "--name", name, stdin=token)

    def cli(self, *args, stdin="", cwd=None, env=None):
        return subprocess.run(
            [sys.executable, "-m", "runthere", *args], cwd=cwd or self.project, input=stdin,
            env=environment(self.root / "home", HOME=str(self.user_home), **(env or {})),
            capture_output=True, text=True, timeout=60,
        )

    def ok(self, *args, **kwargs) -> str:
        result = self.cli(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def run_job(self, script, *options):
        """`runthere run` to the end; the result and the job ID."""
        result = self.cli("run", *options, "--", "sh", "-c", script)
        found = re.search(r"job ([0-9a-f]{12}) on", result.stderr)
        self.assertTrue(found, result.stderr)
        return result, found[1]


class JsonCase(ResultCommandCase):
    def json(self, *args, **kwargs) -> dict:
        """One command: its stdout must be exactly one envelope."""
        result = self.cli(*args, **kwargs)
        try:
            reply = json.loads(result.stdout)
        except ValueError:
            self.fail(f"not one JSON object: {result.stdout!r} {result.stderr}")
        self.assertEqual(set(reply), KEYS, result.stdout)
        self.assertEqual(reply["exit_code"], result.returncode, result.stderr)
        self.assertEqual(reply["ok"], result.returncode == 0)
        return reply

    def follow(self, reply: dict, limit: int = 30) -> list:
        """Run `next` until there is none; every envelope on the way."""
        seen = [reply]
        while seen[-1]["next"]:
            self.assertLess(len(seen), limit, "next does not come to an end")
            words = shlex.split(seen[-1]["next"])
            self.assertEqual(words[0], "runthere")
            self.assertIn("--json", words)
            before_command = words[:words.index("--")] if "--" in words else words
            for never in ("-f", "--follow", "--new", "cancel", "rm"):
                self.assertNotIn(never, before_command)
            seen.append(self.json(*words[1:]))
        return seen

    def old(self, name: str, text: str = "x") -> Path:
        """A file whose hash is worth remembering."""
        path = self.project / name
        path.write_text(text)
        os.utime(path, (time.time() - 60, time.time() - 60))
        return path
