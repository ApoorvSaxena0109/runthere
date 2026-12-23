"""The HTTPS API served by the machine that lends its compute."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import socketserver
import ssl
import tarfile
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import RunthereError, __version__, archive, security, system
from .auth import WorkerAuth
from .jobs import FINISHED, Busy, JobManager

LOG_CHUNK = 64 * 1024
LONG_POLL_SECONDS = 20
MAX_JSON_BODY = 4096
MAX_CONNECTIONS = 64
UNAUTHENTICATED_SECONDS = 30
JOB_ROUTE = re.compile(r"^/v1/jobs/([0-9a-f]{12})(?:/(log|files|cancel))?$")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class WorkerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], directory: Path, *, slots: int = 1,
                 docker_image: str | None = None, docker_gpus: bool = False,
                 max_upload_mb: int = 2048, keep_days: float = 7):
        self.keep_days = keep_days
        self.next_purge = 0.0
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.auth = WorkerAuth(directory)
        cert_path, key_path, self.fingerprint = security.ensure_certificate(directory)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(cert_path, key_path)
        self.max_upload = max_upload_mb * 1024 * 1024
        super().__init__(address, Handler)
        self.jobs = JobManager(
            directory / "jobs", directory / "cache", slots=slots, docker_image=docker_image,
            docker_gpus=docker_gpus, is_active=self.auth.is_active, exists=self.auth.exists,
        )

    def server_bind(self) -> None:
        # HTTPServer also looks up the host name here, which stalls for about 35 s on some Macs.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def service_actions(self) -> None:
        if time.monotonic() >= self.next_purge:
            self.next_purge = time.monotonic() + 3600
            self.jobs.purge(self.keep_days)

    def process_request(self, request, client_address) -> None:
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def finish_request(self, request: socket.socket, client_address) -> None:
        # Handshake in the request thread so a slow client cannot stall the others.
        request.settimeout(60)
        # A per-read timeout does not stop a peer that trickles bytes, so cap the
        # whole unauthenticated part of a connection too.
        guard = request.dup()
        deadline = threading.Timer(UNAUTHENTICATED_SECONDS, _cut, [guard])
        deadline.daemon = True
        deadline.start()
        secured = None
        try:
            secured = self.context.wrap_socket(request, server_side=True)
            secured.deadline = deadline
            self.RequestHandlerClass(secured, client_address, self)
        except (ssl.SSLError, OSError):
            pass
        finally:
            deadline.cancel()
            guard.close()
            if secured:
                secured.close()

    def server_close(self) -> None:
        super().server_close()
        if hasattr(self, "jobs"):
            self.jobs.shutdown()


def _cut(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class Handler(BaseHTTPRequestHandler):
    server: WorkerServer
    server_version = "runthere"
    sys_version = ""

    def log_message(self, *args) -> None:
        pass

    def _event(self, message: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {self.client_address[0]}  {message}", flush=True)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        try:
            self._route(method, urlsplit(self.path))
        except ApiError as exc:
            self._json({"error": str(exc)}, exc.status)
        except RunthereError as exc:
            self._json({"error": str(exc)}, 400)

    def _route(self, method: str, url) -> None:
        if (method, url.path) == ("POST", "/v1/pair"):
            return self._pair()

        token_id = self._authenticate()
        jobs = self.server.jobs

        if (method, url.path) == ("GET", "/v1/status"):
            return self._json({
                **system.describe(),
                "version": __version__,
                "slots": jobs.slots,
                "active_jobs": jobs.active_count(),
                "docker_image": jobs.docker_image,
                "max_upload_bytes": self.server.max_upload,
            })
        if (method, url.path) == ("GET", "/v1/jobs"):
            return self._json({"jobs": [_public(job) for job in jobs.list(token_id)]})
        if (method, url.path) == ("POST", "/v1/jobs"):
            return self._submit(token_id)

        match = JOB_ROUTE.match(url.path)
        job = match and jobs.get(match[1], token_id)
        if not job:
            raise ApiError(404, "not found")
        action = match[2]
        query = parse_qs(url.query)

        if method == "GET" and action is None:
            return self._json(_public(job))
        if method == "GET" and action == "log":
            return self._log(job, query)
        if method == "GET" and action == "files":
            return self._files(job, query)
        if method == "POST" and action == "cancel":
            jobs.cancel(job)
            self._event(f"job {job['id']} cancel requested")
            return self._json(_public(job))
        if method == "DELETE" and action is None:
            if job["state"] not in FINISHED:
                raise ApiError(409, "cancel the job before removing it")
            jobs.remove(job["id"])
            return self._json({"removed": job["id"]})
        raise ApiError(404, "not found")

    def _authenticate(self) -> str:
        scheme, _, secret = self.headers.get("Authorization", "").partition(" ")
        token_id = self.server.auth.authenticate(secret) if scheme == "Bearer" and secret else None
        if not token_id:
            raise ApiError(401, "token is invalid, expired or revoked; pair again")
        self.request.deadline.cancel()
        return token_id

    def _length(self, limit: int) -> int:
        try:
            length = int(self.headers["Content-Length"])
        except (TypeError, ValueError):
            raise ApiError(411, "Content-Length is required") from None
        if not 0 <= length <= limit:
            raise ApiError(413, f"request is larger than the limit of {limit} bytes")
        return length

    def _pair(self) -> None:
        try:
            body = json.loads(self.rfile.read(self._length(MAX_JSON_BODY)))
            proof, nonce = str(body["proof"]), str(body["nonce"])
            label = str(body.get("label", ""))[:64]
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ApiError(400, "malformed pairing request") from None
        if not re.fullmatch(r"[0-9a-f]{32}", nonce):
            raise ApiError(400, "malformed pairing request")
        try:
            result = self.server.auth.redeem(proof, nonce, self.server.fingerprint, label)
        except RunthereError as exc:
            self._event(f"pairing refused: {exc}")
            raise ApiError(403, str(exc)) from None
        self._event(f"paired new token {result['token_id']} ({label!r})")
        self._json(result)

    def _submit(self, token_id: str) -> None:
        length = self._length(self.server.max_upload)
        try:
            spec = json.loads(base64.b64decode(self.headers["X-Runthere-Spec"]))
            command, env, timeout = spec["command"], spec.get("env", {}), spec.get("timeout")
            valid = (
                isinstance(command, list) and command
                and all(isinstance(part, str) for part in command)
                and isinstance(env, dict)
                and all(re.fullmatch(r"[A-Za-z_]\w*", k) and isinstance(v, str) for k, v in env.items())
                and (timeout is None or (isinstance(timeout, int) and timeout > 0))
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
        if not valid:
            self._discard(length)
            raise ApiError(400, "malformed job description")

        jobs = self.server.jobs
        try:
            job = jobs.create(token_id, command, env, timeout, bool(spec.get("no_queue")))
        except Busy as exc:
            self._discard(length)
            raise ApiError(409, str(exc)) from None

        directory = jobs.directory(job["id"])
        try:
            with tempfile.TemporaryFile(dir=directory) as upload:
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ApiError(400, "upload ended early")
                    upload.write(chunk)
                    remaining -= len(chunk)
                upload.seek(0)
                archive.extract(upload, directory / "work", max_bytes=self.server.max_upload * 4)
        except tarfile.TarError:
            jobs.remove(job["id"])
            raise ApiError(400, "the uploaded project is not a valid archive") from None
        except BaseException:
            jobs.remove(job["id"])
            raise
        jobs.enqueue(job)
        summary = "".join(ch if ch.isprintable() else " " for ch in " ".join(command))
        self._event(f"job {job['id']} queued: {summary[:100]}")
        self._json(_public(job), 201)

    def _discard(self, length: int) -> None:
        # Replying while the client is still sending would lose the error message.
        while length:
            chunk = self.rfile.read(min(length, 1024 * 1024))
            if not chunk:
                break
            length -= len(chunk)

    def _log(self, job: dict, query: dict) -> None:
        try:
            offset = int(query.get("offset", ["0"])[0])
            wait = min(float(query.get("wait", [LONG_POLL_SECONDS])[0]), LONG_POLL_SECONDS)
        except ValueError:
            raise ApiError(400, "offset and wait must be numbers") from None
        path = self.server.jobs.directory(job["id"]) / "output.log"
        if offset < 0:  # count back from the end
            offset = max(0, os.path.getsize(path) + offset)
        deadline = time.monotonic() + wait
        while True:
            # Read the state first: once finished, the log can no longer grow.
            state, exit_code = job["state"], job["exit_code"]
            if os.path.getsize(path) > offset or state in FINISHED or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read(LOG_CHUNK)
        self._headers(200, "application/octet-stream", len(data), {
            "X-Offset": str(offset + len(data)),
            "X-State": state,
            "X-Exit-Code": "" if exit_code is None else str(exit_code),
        })
        self.wfile.write(data)

    def _files(self, job: dict, query: dict) -> None:
        if job["state"] not in FINISHED:
            raise ApiError(409, "the job is still running")
        paths = query.get("path", [])
        if len(paths) != 1:
            raise ApiError(400, "give exactly one path")
        directory = self.server.jobs.directory(job["id"])
        with tempfile.TemporaryFile(dir=directory) as bundle:
            archive.pack_path(directory / "work", paths[0], bundle)
            size = bundle.tell()
            bundle.seek(0)
            self._headers(200, "application/gzip", size)
            shutil.copyfileobj(bundle, self.wfile)

    def _headers(self, status: int, content_type: str, length: int, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data).encode()
        self._headers(status, "application/json", len(body))
        self.wfile.write(body)


def _public(job: dict) -> dict:
    keys = ("id", "command", "state", "created", "started", "finished", "exit_code")
    return {key: job[key] for key in keys}
