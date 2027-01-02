"""The HTTPS API served by the machine that lends its compute."""

from __future__ import annotations

import collections
import contextlib
import errno
import http.client
import json
import math
import os
import re
import shutil
import socket
import socketserver
import ssl
import sys
import tempfile
import threading
import time
import traceback
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import (RunthereError, __version__, access, blobs, limits as bounds, manifest, owner,
               results, security, system, workspace)
from .auth import DamagedTokens, WorkerAuth
from .jobs import FINISHED, Busy, JobManager, env_file_problem
from .store import write_json

LOG_CHUNK = 64 * 1024
LONG_POLL_SECONDS = 20
LAST_REPLY_SECONDS = 0.5  # on closing, for requests that wait for a job's output
MAX_JSON_BODY = 4096
MAX_RESULT_BODY = 4 << 20  # of /files and /fetch
MAX_FETCH = 1000  # files in one /fetch
MAX_ECHO = 8 << 20  # for measuring the speed of the link
MAX_CONNECTIONS = 64
UNAUTHENTICATED_SECONDS = 30
MAKE_ROOM_SECONDS = 1  # for a connection that was cut to give up its place
MAX_HEADER_BYTES = 16 << 10  # of one request in all; ours are a few hundred bytes
# A connection is cut this long after its token stopped being valid: meanwhile the
# request under way can still end with a reply that says why.
REVOKED_GRACE_SECONDS = 5
MAX_MANIFEST_BODY = 16 << 20
MAX_MANIFEST = 48 << 20  # once inflated
MAX_UNFINISHED = 20  # jobs of one token
MAX_UPLOAD_REQUESTS = 8  # of one token at once
FREE_SPACE_MARGIN = 1 << 30
DISK_FULL = (errno.ENOSPC, errno.EDQUOT)
JOB_ROUTE = re.compile(r"^/v1/jobs/([0-9a-f]{12})(?:/(log|files|fetch|cancel))?$")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class WorkerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], directory: Path, *, slots: int = 1,
                 docker_image: str | None = None, docker_gpus: bool = False,
                 max_upload_mb: int = 4096, keep_days: float = 7, keeper=None,
                 limits: bounds.Limits = bounds.Limits(), power: bounds.Power | None = None,
                 docker_network: str | None = None, docker_shm_size: str | None = None):
        self.keeper = keeper  # holds off sleep; None leaves sleep alone
        self.keep_days = keep_days
        self.next_purge = 0.0
        self.connections = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.manifests = threading.BoundedSemaphore(2)  # each can take much memory to parse
        self.uploading: collections.Counter = collections.Counter()
        self.uploading_lock = threading.Lock()
        self.live: dict = {}  # connection -> [its token ID, since when that is not valid]
        self.waiting: dict = {}  # connection without a valid token so far -> its address
        self.live_lock = threading.Lock()  # for both
        self.next_check = 0.0
        self.auth = WorkerAuth(directory)
        self.control = owner.Control(directory)
        cert_path, key_path, self.fingerprint = security.ensure_certificate(directory)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(cert_path, key_path)
        self.max_upload = max_upload_mb * 1024 * 1024
        self.max_body = self.max_upload + (64 << 20)  # an upload, with its frame headers
        super().__init__(address, Handler)
        self.jobs = JobManager(
            directory / "jobs", directory / "cache", slots=slots, docker_image=docker_image,
            docker_gpus=docker_gpus, is_active=self.auth.is_active, exists=self.auth.exists,
            store_of=self.auth.store_of, keeps_cache=self.auth.keeps_cache,
            limits=limits, power=power, docker_network=docker_network,
            docker_shm_size=docker_shm_size,
        )
        self.blobs = blobs.BlobStore(directory / "blobs", quota=2 * self.max_upload)
        self.fold_names = _folds_case(directory)

    def disk_margin(self) -> int:
        """What has to stay free beyond the project for a new job to be taken."""
        return max(FREE_SPACE_MARGIN, self.jobs.limits.min_free_mb << 20)

    def server_bind(self) -> None:
        # HTTPServer also looks up the host name here, which stalls for about 35 s on some Macs.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def service_actions(self) -> None:
        owner.apply_flags(self.control, self)  # what the owner asked for from a terminal
        if self.keeper:  # never waits, never raises
            self.keeper.update(self._has_work())
        if time.monotonic() >= self.next_check:
            self.next_check = time.monotonic() + 1
            self._cut_ended()
            with contextlib.suppress(Exception):  # never stop serving
                self.jobs.cancel_inactive()
        if time.monotonic() >= self.next_purge:
            self.next_purge = time.monotonic() + 3600
            # Deleting can take long, and this is the thread that accepts connections.
            threading.Thread(target=self._collect, daemon=True).start()

    def _cut_ended(self) -> None:
        """Close the connections of tokens that were revoked, or ran out, meanwhile:
        one that is slow enough would otherwise stay open for as long as it likes."""
        with self.live_lock, contextlib.suppress(Exception):  # never stop serving
            if not self.live:
                return
            now, tokens = time.time(), self.auth.list_tokens()
            for connection, seen in self.live.items():
                entry = tokens.get(seen[0])
                if entry and access.is_live(entry, now):
                    seen[1] = None
                    continue
                seen[1] = seen[1] or time.monotonic()
                if time.monotonic() - seen[1] >= REVOKED_GRACE_SECONDS:
                    _cut(connection)

    def handle_error(self, request, client_address) -> None:
        """One line for a request that failed unexpectedly, not a traceback that
        anyone who reaches the port could repeat at will."""
        exc = sys.exc_info()[1]
        where = traceback.extract_tb(exc.__traceback__)[-1:] if exc else []
        place = f" ({Path(where[0].filename).name}:{where[0].lineno})" if where else ""
        text = f"{type(exc).__name__}: {exc}"[:200]
        text = "".join(ch if ch.isprintable() else "?" for ch in text)
        with contextlib.suppress(OSError):
            print(f"[{time.strftime('%H:%M:%S')}] {client_address[0]}  request failed: "
                  f"{text}{place}", flush=True)

    def _has_work(self) -> bool:
        """An upload or a job is under way. Waiting jobs of a paused worker are not, nor are
        those that its owner has not agreed to."""
        with self.uploading_lock:
            if sum(self.uploading.values()):
                return True
        queued, running = self.jobs.waiting_and_running()
        queued -= self.jobs.waiting_for_approval()
        return running > 0 or (queued > 0 and self.control.paused() is None
                               and not self.jobs.holding_for_power())

    def _collect(self) -> None:
        self.jobs.purge(self.keep_days)
        self.blobs.collect(self.keep_days, self.auth.store_exists)

    @contextlib.contextmanager
    def upload_slot(self, token_id: str):
        with self.uploading_lock:
            if self.uploading[token_id] >= MAX_UPLOAD_REQUESTS:
                raise ApiError(429, "too many uploads at once; try again shortly")
            self.uploading[token_id] += 1
        try:
            yield
        finally:
            with self.uploading_lock:
                self.uploading[token_id] -= 1

    def process_request(self, request, client_address) -> None:
        if not self.connections.acquire(blocking=False) and not (
                self._make_room() and self.connections.acquire(timeout=MAKE_ROOM_SECONDS)):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def _make_room(self) -> bool:
        """Cut a connection that has shown no valid token, so that those cannot keep
        paired clients out: the oldest one of the address that has the most of them."""
        with self.live_lock:
            if not self.waiting:
                return False
            held = collections.Counter(self.waiting.values())
            oldest = max(self.waiting, key=lambda connection: held[self.waiting[connection]])
            del self.waiting[oldest]
            _cut(oldest)
            return True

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
        with self.live_lock:
            self.waiting[guard] = client_address[0]
        secured = None
        try:
            secured = self.context.wrap_socket(request, server_side=True)
            secured.deadline, secured.guard = deadline, guard
            self.RequestHandlerClass(secured, client_address, self)
            _linger(secured, self.max_body)
        except (ssl.SSLError, OSError):
            pass
        finally:
            deadline.cancel()
            with self.live_lock:
                self.waiting.pop(guard, None)
                self.live.pop(guard, None)
            guard.close()
            if secured:
                secured.close()

    def server_close(self) -> None:
        super().server_close()
        if hasattr(self, "jobs"):
            self.jobs.shutdown()
            # A request that is waiting for a job's output gets to say how it ended.
            until = time.monotonic() + LAST_REPLY_SECONDS
            while self.live and time.monotonic() < until:
                time.sleep(0.05)
        if getattr(self, "keeper", None):  # after the jobs have stopped
            self.keeper.close()


def _linger(connection: socket.socket, limit: int) -> None:
    """Swallow what the peer is still sending: closing on it would destroy the reply."""
    connection.shutdown(socket.SHUT_WR)
    connection.settimeout(10)
    while limit > 0:
        chunk = connection.recv(64 * 1024)
        if not chunk:
            break
        limit -= len(chunk)


def _folds_case(directory: Path) -> bool:
    """Whether the filesystem here treats `a` and `A` as the same name."""
    with tempfile.NamedTemporaryFile(prefix="probe-", dir=directory) as probe:
        name = Path(probe.name)
        return name.with_name(name.name.upper()).exists()


def _submission(data: bytes, fold: bool) -> dict:
    """The job description in the body of a submission, checked."""
    inflater = zlib.decompressobj(31)
    try:
        text = inflater.decompress(data, MAX_MANIFEST + 1)
        if len(text) > MAX_MANIFEST:
            raise ApiError(413, "the job description is too large")
        spec = json.loads(text)
        command, env, timeout = spec["command"], spec["env"], spec["timeout"]
        files, dirs = spec["files"], spec["dirs"]
        valid = (
            inflater.eof and not inflater.unused_data
            and isinstance(command, list) and command
            and all(isinstance(part, str) for part in command)
            and isinstance(env, dict)
            and all(re.fullmatch(r"[A-Za-z_]\w*", k) and isinstance(v, str) for k, v in env.items())
            and (timeout is None or (type(timeout) is int and 0 < timeout <= manifest.MAX_NUMBER))
            and all(type(spec[flag]) is bool for flag in ("no_queue", "dry_run", "new"))
            and isinstance(spec["submit_id"], str)
            and re.fullmatch(r"[0-9a-f]{32}", spec["submit_id"])
            and isinstance(spec["project"], str) and len(spec["project"]) <= 255
            and (spec.get("workspace") is None
                 or (isinstance(spec["workspace"], str)
                     and workspace.KEY.fullmatch(spec["workspace"]) is not None))
            and isinstance(spec.get("left_out", []), list)
            and all(isinstance(path, str) for path in spec.get("left_out", []))
        )
    except (zlib.error, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        valid = False
    if not valid:
        raise ApiError(400, "malformed job description")
    manifest.validate(files, dirs, fold=fold)
    return spec


def _cut(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _HeaderBudget:
    """Where a request's headers are read from, no further than MAX_HEADER_BYTES."""

    def __init__(self, source):
        self.source, self.left = source, MAX_HEADER_BYTES

    def readline(self, limit: int = -1) -> bytes:
        most = self.left + 1 if limit < 0 else min(limit, self.left + 1)
        line = self.source.readline(most)
        self.left -= len(line)
        if self.left < 0:  # answered with 431 before the token is even looked at
            raise http.client.HTTPException(f"headers over {MAX_HEADER_BYTES} bytes")
        return line


class Handler(BaseHTTPRequestHandler):
    server: WorkerServer
    server_version = "runthere"
    answered = False  # a reply was begun, so an error cannot become one
    sys_version = ""

    def log_message(self, *args) -> None:
        pass

    def _event(self, message: str) -> None:
        """One line for the owner. A log that cannot be written (a full disk) must never
        turn an action that was done into a dropped connection."""
        with contextlib.suppress(OSError, ValueError):
            print(f"[{time.strftime('%H:%M:%S')}] {self.client_address[0]}  {message}",
                  flush=True)

    def parse_request(self) -> bool:
        source, self.rfile = self.rfile, _HeaderBudget(self.rfile)
        try:
            return super().parse_request()
        finally:
            self.rfile = source

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        try:
            try:
                url = urlsplit(self.path)
            except ValueError:  # such as "http://["
                raise ApiError(400, "malformed request") from None
            self._route(method, url)
        except ApiError as exc:
            self._json({"error": str(exc)}, exc.status)
        except DamagedTokens as exc:  # a fault of the worker, not a bad request
            self._json({"error": str(exc)}, 503)
        except RunthereError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:
            # After a dropped connection the client asks for the same job again and is given
            # the one that was made, if one was. An error would read as "there is none".
            if self.answered or _connection_lost(exc) or (method, self.path) == ("POST", "/v1/jobs"):
                raise
            self.server.handle_error(None, self.client_address)  # one line for the owner
            self._json({"error": "something went wrong on the worker, which is not a fault of the "
                                 "connection; `runthere serve` printed a line about it there"}, 500)

    def _route(self, method: str, url) -> None:
        if (method, url.path) == ("POST", "/v1/pair"):
            return self._pair()

        token_id = self._authenticate()
        jobs = self.server.jobs

        if (method, url.path) == ("GET", "/v1/status"):
            queued, running = jobs.waiting_and_running()
            return self._json({
                **system.describe(jobs.root),
                "version": __version__,
                "slots": jobs.slots,
                "keep_days": self.server.keep_days,
                "active_jobs": queued + running,
                "running": running,
                "queued": queued,
                "paused": self.server.control.paused() is not None,
                "docker_image": jobs.docker_image,
                "docker_network": jobs.docker_network,
                "limits": jobs.limits.public(),
                "refusing_on_battery": jobs.holding_for_power(),
                "refusing_on_disk": shutil.disk_usage(jobs.root).free < self.server.disk_margin(),
                "max_upload_bytes": self.server.max_upload,
                "token": self.server.auth.lifetime(token_id),  # the caller's own, only
            })
        if (method, url.path) == ("GET", "/v1/tools"):
            return self._json(jobs.tools())
        if (method, url.path) == ("POST", "/v1/echo"):
            with self.server.upload_slot(token_id):
                return self._echo()
        if (method, url.path) == ("GET", "/v1/jobs"):
            listed = jobs.list(token_id, self.server.auth.earlier(token_id))
            return self._json({"jobs": [_public(job) for job in listed]})
        if (method, url.path) == ("POST", "/v1/jobs"):
            return self._submit(token_id)
        if (method, url.path) == ("POST", "/v1/blobs"):
            return self._blobs(token_id)
        if (method, url.path) == ("GET", "/v1/storage"):
            return self._storage(token_id)
        if (method, url.path) == ("DELETE", "/v1/storage/cache"):
            return self._free_cache(token_id)

        match = JOB_ROUTE.match(url.path)
        job = match and jobs.get(match[1], token_id, self.server.auth.earlier(token_id))
        if not job:
            raise ApiError(404, f"job {match[1]} not found on this worker; see `runthere jobs`"
                                if match else "not found")
        action = match[2]
        query = parse_qs(url.query)

        if method == "GET" and action is None:
            return self._json({**_public(job), "keep_days": self.server.keep_days})
        if method == "GET" and action == "log":
            return self._log(job, query)
        if method == "POST" and action in ("files", "fetch"):
            if job["state"] not in FINISHED:
                raise ApiError(409, "the job is still running")
            with self.server.upload_slot(token_id):
                return self._files(job) if action == "files" else self._fetch(token_id, job)
        if method == "POST" and action == "cancel":
            jobs.cancel(job)
            self._event(f"job {job['id']} cancel requested")
            self.server.control.log("cancel", job=job["id"], token=token_id, by="client")
            return self._json(_public(job))
        if method == "DELETE" and action is None:
            if job["state"] not in FINISHED:
                raise ApiError(409, "cancel the job before removing it")
            store = job.get("store") or self.server.auth.store_of(token_id)
            with self.server.blobs.lock(store):  # not while its files are being written
                if not jobs.remove(job["id"]):
                    raise ApiError(500, "some files of this job could not be deleted on the "
                                        "worker; delete them there, then remove it again")
            self.server.control.log("removed", job=job["id"], token=token_id, by="client")
            return self._json({"removed": job["id"]})
        raise ApiError(404, "not found")

    def _authenticate(self) -> str:
        scheme, _, secret = self.headers.get("Authorization", "").partition(" ")
        token_id = None
        if scheme == "Bearer" and secret:
            token_id = self.server.auth.authenticate(
                secret, self.client_address[0],
                renew=self.server.control.paused() is None)  # a pause renews nothing
        if not token_id:
            raise ApiError(401, "token is invalid, expired or revoked; pair again")
        self.request.deadline.cancel()
        with self.server.live_lock:
            self.server.waiting.pop(self.request.guard, None)
            self.server.live[self.request.guard] = [token_id, None]
        return token_id

    STORAGE_SECONDS = 10.0  # how long the sizes of job folders may take to add up

    def _storage(self, token_id: str) -> None:
        """What the worker keeps for this token: the files it uploaded, and its jobs' folders."""
        jobs, auth = self.server.jobs, self.server.auth
        store = auth.store_of(token_id)
        files, held = self.server.blobs.holdings(store)
        deadline = time.monotonic() + self.STORAGE_SECONDS
        rows = []
        for job in reversed(jobs.list(token_id, auth.earlier(token_id))):
            size = None
            if time.monotonic() < deadline:  # a long list is cut, not waited for
                size = bounds.folder_bytes(jobs.directory(job["id"]), 1_000_000,
                                           lambda: time.monotonic() > deadline)
                size = size if time.monotonic() < deadline else None
            rows.append({"id": job["id"], "state": job["state"], "created": job["created"],
                         "bytes": size, "workspace": bool(jobs.keeps_workspace(job))})
        self._json({"cache": {"files": files, "bytes": held}, "jobs": rows,
                    "disk_free": shutil.disk_usage(jobs.root).free})

    def _free_cache(self, token_id: str) -> None:
        """Delete this token's uploaded files, unless a job of it has yet to use them."""
        jobs, auth = self.server.jobs, self.server.auth
        store = auth.store_of(token_id)
        waiting = [job["id"] for job in jobs.list(token_id, auth.earlier(token_id))
                   if job["state"] not in FINISHED]
        if waiting:
            raise ApiError(409, f"{len(waiting)} of your jobs are not finished; they may still "
                                "need the uploaded files. Wait for them or cancel them first")
        with self.server.blobs.lock(store):
            files, freed = self.server.blobs.clear(store)
        self.server.control.log("cache-cleared", token=token_id, by="client")
        self._json({"files": files, "bytes": freed})

    def _refuse_if_paused(self, token_id: str) -> None:
        if self.server.control.paused() is not None:
            self.server.control.log("refused", token=token_id, reason="paused")
            raise ApiError(503, owner.PAUSED_MESSAGE)

    def _echo(self) -> None:
        """Take what is sent and say how much it was."""
        length = self._length(MAX_ECHO)
        left = length
        while left:
            chunk = self.rfile.read(min(left, LOG_CHUNK))
            if not chunk:
                raise ApiError(400, "the request was cut off")
            left -= len(chunk)
        self._json({"bytes": length})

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
            identity = body.get("identity")
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise ApiError(400, "malformed pairing request") from None
        if identity is not None and not (isinstance(identity, str)
                                         and re.fullmatch(r"[0-9a-f]{64}", identity)):
            raise ApiError(400, "malformed pairing request")
        if not (re.fullmatch(r"[0-9a-f]{32}", nonce) and re.fullmatch(r"[0-9a-f]{64}", proof)):
            raise ApiError(400, "malformed pairing request")
        # Refusals are logged only while a code is open: otherwise anyone who reaches the
        # port could fill the log and push the history out.
        code_open = self.server.control.pairing() is not None
        try:
            result = self.server.auth.redeem(proof, nonce, self.server.fingerprint, label,
                                             identity)
        except DamagedTokens:
            self._event("pairing failed: tokens.json is damaged; the code is still valid")
            raise
        except OSError as exc:  # nothing was saved, and the code still works
            self._event(f"pairing failed: could not save the token: {exc}")
            raise ApiError(503, "the worker could not save the new token (is its disk full?). "
                                "The pairing code is still valid: try again once it is fixed") \
                from None
        except RunthereError as exc:
            self._event(f"pairing refused: {exc}")
            if code_open:
                self.server.control.log("refused", address=self.client_address[0], reason=str(exc))
            raise ApiError(403, str(exc)) from None
        terms = access.terms(result["expires"], result["hard_expires"], result["window"])
        again = ("; it takes over the cache, uploads and jobs of an earlier pairing of that client"
                 if result["resumed"] else "")
        result["wake"] = system.mac_addresses()  # only to a client that knew the code
        self._event(f"paired new token {result['token_id']} ({label!r}); its access {terms}{again}")
        self.server.control.log("paired", token=result["token_id"], label=label,
                                address=self.client_address[0])
        self._json(result)

    def _submit(self, token_id: str) -> None:
        length = self._length(MAX_MANIFEST_BODY)
        with self.server.upload_slot(token_id):
            data = self.rfile.read(length)
            with self.server.manifests:
                spec = _submission(data, self.server.fold_names)
            self._create_job(token_id, spec)

    def _create_job(self, token_id: str, spec: dict) -> None:
        """Answer a submission: the job, or the contents that have to be uploaded first."""
        jobs, store = self.server.jobs, self.server.blobs
        command, env = spec["command"], spec["env"]
        files = spec["files"]
        key = self.server.auth.store_of(token_id)
        total = sum(entry[1] for entry in files)
        if total > self.server.max_upload:
            raise ApiError(413, f"the project is {total >> 20} MB, over the worker's "
                                f"{self.server.max_upload >> 20} MB limit. Exclude data with "
                                f"a {manifest.IGNORE_FILE} file.")
        contents = {entry[4]: entry[1] for entry in files}
        if sum(max(size, blobs.MIN_CHARGE) for size in contents.values()) > store.quota:
            raise ApiError(413, "the project has more files than the worker can store. "
                                f"Exclude data with a {manifest.IGNORE_FILE} file.")
        problem = jobs.docker_image and env_file_problem(env)
        if problem:
            raise ApiError(400, problem)
        if spec["dry_run"]:
            return self._json({"missing": store.missing(key, files)})

        with store.lock(key):  # no eviction, and no second copy of this job, meanwhile
            job, answer = self._new_job(token_id, spec, total)
        if answer:  # sent without the lock: a slow reader must not hold up other uploads
            return self._json(answer)

        jobs.flush_upload(job["id"])  # before the job can be run or lost
        jobs.enqueue(job)
        summary = "".join(ch if ch.isprintable() else " " for ch in " ".join(command))
        ask = f" (to let it run: runthere worker approve {job['id']})" \
            if owner.waits_for_approval(job) else ""
        self._event(f"job {job['id']} queued: {summary[:100]}{ask}")
        self._json({"job": _public(job)}, 201)

    def _new_job(self, token_id: str, spec: dict, total: int) -> tuple[dict | None, dict | None]:
        """A job with its files in place, or else the answer to send instead of one."""
        jobs, store = self.server.jobs, self.server.blobs
        command, env, timeout = spec["command"], spec["env"], spec["timeout"]
        files, dirs = spec["files"], spec["dirs"]
        key = self.server.auth.store_of(token_id)
        digest = manifest.digest_of(files, dirs)
        job = jobs.submitted(token_id, spec["submit_id"])
        if job:  # the reply to this very request was lost: the job is still its own
            return None, {"job": _public(job), "existing": False}
        kept = spec.get("workspace") if workspace.supported() else None
        job = None if spec["new"] else jobs.twin(token_id, command, env, timeout, digest, kept)
        if job:
            return None, {"job": _public(job), "existing": True}
        self._refuse_if_paused(token_id)  # an existing job may still be found again
        if jobs.holding_for_power():
            self.server.control.log("refused", token=token_id, reason="on battery")
            raise ApiError(503, bounds.BATTERY_MESSAGE)
        if spec["no_queue"] and jobs.busy():
            raise ApiError(409, "the worker is busy")
        holder = jobs.workspace_user(key, kept) if kept else None
        if holder:  # two builds in one folder would spoil each other
            raise ApiError(409, f"job {holder['id']} is using this project's workspace; wait "
                                "for it or cancel it, or run without --workspace")
        if len(jobs.unfinished(token_id)) >= MAX_UNFINISHED:
            raise ApiError(409, f"you already have {MAX_UNFINISHED} unfinished jobs; "
                                "wait for them or cancel some")
        free, needed = shutil.disk_usage(jobs.root).free, total + self.server.disk_margin()
        if free < needed:
            raise ApiError(507, f"the worker does not have enough free disk space ({free >> 20} "
                                f"MB free, {needed >> 20} MB needed)")
        missing = store.missing(key, files)
        if missing:
            return None, {"missing": missing}
        try:
            job = jobs.create(token_id, command, env, timeout, spec["no_queue"],
                              submit_id=spec["submit_id"], digest=digest,
                              project=spec["project"], store=key,
                              **({"workspace": kept} if kept else {}))
        except Busy as exc:
            raise ApiError(409, str(exc)) from None
        except OSError as exc:
            if exc.errno not in DISK_FULL:
                raise
            raise ApiError(507, "the worker's disk is full") from None
        directory = jobs.directory(job["id"])
        try:
            record, bad = store.materialise(key, files, dirs, directory / "work")
            write_json(directory / "files.json", record, compact=True)
            if kept:
                write_json(directory / workspace.LEFT_OUT, spec.get("left_out", []), compact=True)
        except OSError as exc:
            jobs.remove(job["id"])
            status = 507 if exc.errno in DISK_FULL else 400
            raise ApiError(status, f"could not write the project: {exc.strerror}") from None
        except BaseException:
            jobs.remove(job["id"])
            raise
        if bad:  # damaged in the store: ask for those again
            jobs.remove(job["id"])
            return None, {"missing": store.missing(key, files)}
        return job, None

    def _blobs(self, token_id: str) -> None:
        self._refuse_if_paused(token_id)
        length = self._length(self.server.max_body)
        body = blobs.Body(self.rfile, length, self.headers.get("Content-Encoding") == "gzip")
        try:
            with self.server.upload_slot(token_id):
                reply = self.server.blobs.receive(
                    self.server.auth.store_of(token_id), body, self.server.max_upload,
                    live=lambda: self.server.auth.is_active(token_id),
                )
        except blobs.Revoked:
            raise ApiError(401, "token is invalid, expired or revoked; pair again") from None
        except OSError as exc:
            if exc.errno not in DISK_FULL:
                raise
            raise ApiError(507, "the worker's disk is full") from None
        self._json(reply)

    def _log(self, job: dict, query: dict) -> None:
        try:
            offset = int(query.get("offset", ["0"])[0])
            wait = float(query.get("wait", [LONG_POLL_SECONDS])[0])
            if math.isnan(wait):  # would compare false with every deadline
                raise ValueError
        except ValueError:
            raise ApiError(400, "offset and wait must be numbers") from None
        wait = min(wait, LONG_POLL_SECONDS)
        path = self.server.jobs.directory(job["id"]) / "output.log"
        if offset < 0:  # count back from the end
            offset = max(0, os.path.getsize(path) + offset)
        deadline = time.monotonic() + wait
        while True:
            # Read the state first: once finished, the log can no longer grow.
            state, exit_code = job["state"], job["exit_code"]
            # A worker that is closing takes no next request: answer with the end.
            more = os.path.getsize(path) > offset and not self.server.jobs.closing
            if more or state in FINISHED or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        with open(path, "rb") as handle:
            handle.seek(min(offset, os.fstat(handle.fileno()).st_size))
            data = handle.read(LOG_CHUNK)
        self._headers(200, "application/octet-stream", len(data), {
            "X-Offset": str(offset + len(data)),
            "X-State": state,
            "X-Exit-Code": "" if exit_code is None else str(exit_code),
        })
        self.wfile.write(data)

    def _result_request(self) -> dict:
        data = self.rfile.read(self._length(MAX_RESULT_BODY))
        try:
            request = json.loads(data)
        except (ValueError, RecursionError):
            request = None
        if not isinstance(request, dict):
            raise ApiError(400, "malformed request")
        return request

    def _refuse_if_taken(self, job: dict) -> None:
        later = job.get("taken_by")
        if later:
            raise ApiError(409, f"a later run, job {later}, took over this workspace, so the "
                                f"files of this job are no longer kept; job {later} has them "
                                "as it left them")

    def _files(self, job: dict) -> None:
        self._refuse_if_taken(job)
        request = self._result_request()
        paths = request.get("paths")
        if request.get("changed") is not True:
            if not (isinstance(paths, list) and paths):
                raise ApiError(400, 'give "paths" or "changed"')
            for path in paths:
                manifest.check_path(path)
        if job["state"] in FINISHED and job["started"] is None:
            # It never ran, so it has no results; and a power cut during the upload can
            # have left the uploaded files empty, which would pass for changed ones.
            return self._json({"files": [], "deleted": [], "unmatched": paths or [],
                               "unreadable": [], "links": []})
        directory = self.server.jobs.directory(job["id"])
        try:
            reply = results.describe(directory, request)
        except OSError as exc:
            raise ApiError(400, f"could not list the files of this job: {exc.strerror}") from None
        self._json(reply)

    def _fetch(self, token_id: str, job: dict) -> None:
        self._refuse_if_taken(job)
        entries = self._result_request().get("files")
        if not (isinstance(entries, list) and 0 < len(entries) <= MAX_FETCH
                and all(isinstance(entry, list) and len(entry) == 2 and type(entry[1]) is int
                        and 0 <= entry[1] <= manifest.MAX_NUMBER for entry in entries)):
            raise ApiError(400, f'give "files": up to {MAX_FETCH} pairs of path and offset')
        for path, _ in entries:
            manifest.check_path(path)
        directory = self.server.jobs.directory(job["id"])
        store, key = self.server.blobs, self.server.auth.store_of(token_id)

        def copy_of(digest: str, size: int) -> blobs.Copy:
            return store.copy_of(key, digest, size)

        # No length is given: the frames say how much comes, and a file that is gone or
        # has changed ends the connection early.
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for path, offset in entries:
            if not self.server.auth.is_active(token_id):
                return
            try:
                results.send(directory, path, offset, self.wfile.write, copy_of)
            except (OSError, RunthereError):
                return

    def _headers(self, status: int, content_type: str, length: int, extra: dict | None = None) -> None:
        self.answered = True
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


def _connection_lost(exc: Exception) -> bool:
    """Whether an error is the client's connection, and not a file or a disk here."""
    if isinstance(exc, (ConnectionError, TimeoutError, socket.timeout, ssl.SSLError)):
        return True
    return isinstance(exc, OSError) and exc.filename is None \
        and exc.errno not in (errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EMFILE, errno.ENFILE)


def _public(job: dict) -> dict:
    keys = ("id", "command", "state", "created", "started", "finished", "exit_code")
    return {**{key: job[key] for key in keys}, "changes": job.get("changes"),
            "workspace": bool(job.get("workspace")),
            **({"waits_for": "approval"} if owner.waits_for_approval(job) else {})}
