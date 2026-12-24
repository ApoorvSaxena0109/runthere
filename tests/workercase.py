"""A real worker in a thread, with every file of runthere's in a temporary directory."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from runthere import blobs
from runthere.client import PinnedConnection, Worker, pair
from runthere.jobs import FINISHED
from runthere.server import WorkerServer


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_of(*contents: bytes) -> list:
    return [[f"f{n}", len(data), 0o644, 1_000_000_000, sha(data)] for n, data in enumerate(contents)]


def frames(*contents: bytes) -> bytes:
    return b"".join(blobs.header(sha(data), len(data), 0) + data for data in contents)


def job_body(files=(), dirs=(), command=("true",), **fields) -> bytes:
    spec = {"command": command, "env": {}, "timeout": None, "no_queue": False,
            "dry_run": False, "new": False, "submit_id": secrets.token_hex(16), "project": "p",
            "files": list(files), "dirs": list(dirs), **fields}
    return gzip.compress(json.dumps(spec).encode(), 1)


class WorkerCase(unittest.TestCase):
    max_upload_mb = 8
    server_options: dict = {}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        patch = mock.patch.dict(os.environ, {"RUNTHERE_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)
        self.project = self.root / "project"
        self.project.mkdir()
        (self.root / "server").mkdir()
        self.server = WorkerServer(("127.0.0.1", 0), self.root / "server",
                                   max_upload_mb=self.max_upload_mb, **self.server_options)
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def worker(self) -> Worker:
        code = self.server.auth.create_code()
        token, _ = pair("127.0.0.1", self.server.server_address[1], code, "test")
        return Worker(token)

    def post(self, worker: Worker, path: str, body, headers: dict | None = None):
        """The status and decoded reply, whatever the status is."""
        connection = PinnedConnection(worker.host, worker.port, worker.fingerprint, 15)
        try:
            connection.connect()
            connection.sock.settimeout(30)
            connection.request("POST", path, body, {
                "Authorization": f"Bearer {worker.secret}", **(headers or {})
            })
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def wait(self, worker: Worker, job_id: str, states=FINISHED) -> dict:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = worker.job(job_id)
            if job["state"] in states:
                return job
            time.sleep(0.05)
        self.fail("job did not reach the expected state")

    def work(self, job_id: str) -> Path:
        return self.server.jobs.directory(job_id) / "work"

    def stored(self) -> list:
        return [p for p in (self.root / "server" / "blobs").rglob("*") if p.is_file()]
