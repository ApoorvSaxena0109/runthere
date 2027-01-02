"""Talking to a worker over a certificate-pinned connection."""

from __future__ import annotations

import contextlib
import gzip
import hmac
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import OutOfTime, RunthereError, Unreachable, download, security, upload

CONNECT_SECONDS = 15
FALLBACK_SECONDS = 5  # for each address, when there are others to try
# TCP keepalive: after this long without traffic the peer is asked whether it is still
# there, this often, this many times.
KEEPALIVE = (30, 15, 20)
QUIET_SECONDS = 30  # an upload that has not moved for this long is mentioned
# The most that is read of a worker's reply, so that it cannot fill this machine's memory.
MAX_REPLY = 64 << 20  # the longest are lists of jobs and of files
MAX_LOG_REPLY = 1 << 20  # a worker sends 64 KB of output at a time
MAX_SMALL_REPLY = 64 << 10  # errors and pairing
CHANGE_COUNTS = ("added", "modified", "deleted", "bytes", "unlisted")
SEND_BLOCK = 64 << 10  # http.client reads and sends a body 8 KB at a time unless told
# What a refusal of the worker is called, by its HTTP status.
KINDS = {400: "usage", 401: "auth", 403: "auth", 404: "not_found", 409: "busy",
         413: "too_large", 429: "busy", 503: "busy",
         507: "too_large"}


class PinnedConnection(http.client.HTTPSConnection):
    """HTTPS that trusts exactly one certificate, identified by its fingerprint.

    With no fingerprint (first contact, during pairing) it records the one it sees.
    """

    def __init__(self, host: str, port: int, fingerprint: str | None, timeout: float):
        if not host or not host.isprintable() or " " in host:  # http.client would raise its own
            raise RunthereError(f"not an address: {host!r}", "usage")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        super().__init__(host, port, context=context, timeout=timeout, blocksize=SEND_BLOCK)
        self.fingerprint = fingerprint

    def connect(self) -> None:
        super().connect()
        _keep_alive(self.sock)
        seen = security.fingerprint_of(self.sock.getpeercert(binary_form=True))
        if self.fingerprint is None:
            self.fingerprint = seen
        elif not hmac.compare_digest(seen, self.fingerprint):
            self.close()
            raise RunthereError(
                "the worker's certificate does not match the token. Either this is a "
                "different machine, its owner ran `runthere worker reset` (then pair again), or "
                "someone is intercepting the connection. Nothing was sent. Find out which before "
                "pairing again.",
                "certificate",
            )


def _keep_alive(sock: socket.socket) -> None:
    """Notice a worker that is gone without a word, as after a restart in the middle of
    a download. A worker that is only busy still answers, however long it takes."""
    idle = getattr(socket, "TCP_KEEPIDLE", 0x10 if sys.platform == "darwin" else None)
    options = (idle, getattr(socket, "TCP_KEEPINTVL", None), getattr(socket, "TCP_KEEPCNT", None))
    with contextlib.suppress(OSError):  # only an improvement
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in zip(options, KEEPALIVE):
        if option is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, option, value)


class _Watched:
    """A request body that says so when the network stops taking it."""

    def __init__(self, source, notice):
        self.source, self.notice = source, notice
        self.moved, self.quiet, self.ended = time.monotonic(), False, threading.Event()

    def read(self, size: int = -1) -> bytes:
        self.moved = time.monotonic()
        if self.quiet:
            self.quiet = False
            self.notice("the upload is moving again")
        data = self.source.read(size)
        if not data:  # all handed over: now the worker may take its time
            self.ended.set()
        return data

    def watch(self) -> None:
        while not self.ended.wait(QUIET_SECONDS / 4):
            if not self.quiet and time.monotonic() - self.moved >= QUIET_SECONDS:
                self.quiet = True
                self.notice(f"the upload has not moved for {QUIET_SECONDS:g} s; "
                            "still waiting for the network")

    def __enter__(self):
        threading.Thread(target=self.watch, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.ended.set()


def _reason(exc: Exception) -> str:
    """What went wrong on the way, without the system's error number."""
    return re.sub(r"^\[(Errno|WinError) -?\d+\] ", "", download.printable(str(exc)))


# Added to what goes wrong with a saved worker while the variable is set.
ADDRESS_REPLACED = "The saved address was replaced by RUNTHERE_ADDRESS."


def _unreachable(host: str, port: int, exc: Exception) -> Unreachable:
    if isinstance(exc, http.client.RemoteDisconnected):  # so it was reached
        return Unreachable(f"{host}:{port} took the connection and closed it without an answer. "
                           "`runthere serve` may have printed why, on that machine.")
    return Unreachable(
        f"cannot reach {host}:{port} ({_reason(exc)}). Check that `runthere serve` is running there, "
        f"that its firewall allows TCP port {port} and that the two machines can see each other "
        "(same network, VPN or `runthere tunnel`)."
    )


def _body(response: http.client.HTTPResponse, limit: int) -> bytes:
    """The whole reply, if it is no longer than `limit`."""
    data = response.read(limit + 1)
    if len(data) > limit:
        raise RunthereError("the worker sent a reply that is too large", "transfer")
    if isinstance(response.length, int) and response.length:  # ended before the length it gave
        raise http.client.IncompleteRead(data, response.length)
    return data


def _error_from(response: http.client.HTTPResponse) -> RunthereError:
    try:
        message = json.loads(_body(response, MAX_SMALL_REPLY))["error"]
    except (RunthereError, ValueError, KeyError, TypeError, RecursionError):
        message = f"HTTP {response.status}"
    error = RunthereError(download.printable(str(message)), KINDS.get(response.status))
    error.status = response.status
    return error


def pair(host: str, port: int, code: str, label: str,
         secret: str | None = None) -> tuple[str, dict]:
    """Trade a pairing code for a token. The code itself is never transmitted.

    With `secret`, this client's own, the worker can tell that it has paired before.
    """
    connection = PinnedConnection(host, port, None, timeout=30)
    try:
        connection.connect()
        nonce = secrets.token_hex(16)
        request = {
            "nonce": nonce,
            "label": label,
            "proof": security.pairing_proof("client", code, connection.fingerprint, nonce),
        }
        if secret:
            request["identity"] = security.client_identity(secret, connection.fingerprint)
        body = json.dumps(request)
        connection.request("POST", "/v1/pair", body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise _error_from(response)
        try:
            result = json.loads(_body(response, MAX_SMALL_REPLY))
        except (ValueError, RecursionError):
            result = None
    except (OSError, http.client.HTTPException) as exc:
        raise _unreachable(host, port, exc) from exc
    finally:
        connection.close()

    if not isinstance(result, dict):
        raise RunthereError(f"{host}:{port} did not answer like a runthere worker. Check the "
                            "address and the port", "usage")
    expected = security.pairing_proof("server", code, connection.fingerprint, nonce)
    if not hmac.compare_digest(expected, str(result.get("proof"))):
        raise RunthereError("the other side does not know the pairing code; not saving its token",
                            "auth")
    token = security.encode_token(host, port, connection.fingerprint, result["secret"])
    return token, _plain(result)


def _plain(value):
    """What a worker says about itself, unable to steer the terminal."""
    if isinstance(value, str):
        return download.printable(value)
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {_plain(key): _plain(item) for key, item in value.items()}
    return value


def _plain_job(job):
    """The same for a job, with each field of the type it should be, since they are
    passed on with --json as runthere's own. Its command stays as it is: it may
    rightly hold several lines, and is made printable where it is shown."""
    if not isinstance(job, dict):
        return job
    plain = {key: value if key == "command" else _plain(value) for key, value in job.items()}
    plain.pop("worker", None)  # the client's own word for where a job is
    if type(plain.get("exit_code")) is not int:
        plain["exit_code"] = None
    for key in ("created", "started", "finished"):
        value = plain.get(key)
        plain[key] = value if type(value) in (int, float) and 0 <= value < 1e11 else None
    changes = plain.get("changes")
    plain["changes"] = {key: changes[key] for key in CHANGE_COUNTS
                        if type(changes.get(key)) is int and changes[key] >= 0} \
        if isinstance(changes, dict) else None
    command = plain.get("command")
    if not (isinstance(command, list) and all(isinstance(part, str) for part in command)):
        plain["command"] = []
    job_id = plain.get("id")
    if not (isinstance(job_id, str) and download.JOB_ID.fullmatch(job_id)):
        plain["id"] = ""
    if not isinstance(plain.get("state"), str):
        plain["state"] = ""
    return plain


def _count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _held(said) -> dict:
    """How many uploaded files the worker holds (or deleted), and their size."""
    said = said if isinstance(said, dict) else {}
    return {key: _count(said.get(key)) or 0 for key in ("files", "bytes")}


def split_address(text: str, port: int | None = None) -> tuple[str, int]:
    """Read a worker address, requiring an explicit port for RUNTHERE_ADDRESS."""
    given, text = text, re.sub(r"^https?://", "", text.strip(), flags=re.I).rstrip("/")
    if port is not None and text.count(":") > 1:  # a bare IPv6 address, such as a forwarder's
        with contextlib.suppress(ValueError):
            ipaddress.IPv6Address(text)
            return text, port
    if port is None and "@" not in text:  # ::1:7722, as RUNTHERE_ADDRESS has always taken
        literal, _, last = text.rpartition(":")
        if ":" in literal and re.fullmatch(r"[0-9]{1,5}", last) and 0 < int(last) < 65536:
            with contextlib.suppress(ValueError):
                ipaddress.IPv6Address(literal)
                return literal, int(last)
    host, separator, number = text.partition(":")
    if "@" in text:
        raise RunthereError("leave out user@ from the worker address", "usage")
    if "[" in text or "]" in text or ":" in number:
        raise RunthereError("use a hostname or IPv4 address for host:port", "usage")
    if not host or not host.isprintable() or re.search(r"[\s/\\?#]", host):
        raise RunthereError(f"not an address: {given!r}; use host:port without a path", "usage")
    if not separator and port is not None:
        return host, port
    if not re.fullmatch(r"[0-9]{1,5}", number) or not 0 < int(number) < 65536:
        source = "RUNTHERE_ADDRESS" if port is None else "the worker address"
        raise RunthereError(f"{source} must look like host:port, with a port from 1 to 65535",
                            "usage")
    return host, int(number)


class Worker:
    deadline: float | None = None  # when the caller stops waiting (monotonic)
    contacted = False  # whether it has answered at all
    hint = ""  # what to add when none of its addresses answers
    auth_hint = ""  # what to add when it refuses the token
    certificate_hint = ""  # what to add when it shows another certificate
    progress = None  # told what has moved, as `progress(verb, bytes, total)`
    notice = None  # told in words when the connection is lost and when it is back
    dropped = False

    def __init__(self, token: str, address: str | None = None, addresses: list | None = None,
                 on_move=None, hint: str = ""):
        """`addresses` are `(host, port)` pairs where this worker may be, best first;
        `address`, an explicit `host:port`, is used alone. `on_move` is told which one
        answered if it was not the first, and `hint` is added when none does."""
        details = security.decode_token(token)
        self.addresses = list(addresses or [(details["host"], details["port"])])
        if address:
            self.addresses = [split_address(address)]
        self.host, self.port = self.addresses[0]
        self.on_move, self.hint = on_move, "" if address else hint
        self.fingerprint = details["fingerprint"]
        self.secret = details["secret"]

    def remaining(self) -> float | None:
        """Seconds left until the deadline, or None if there is none."""
        return None if self.deadline is None else max(0.0, self.deadline - time.monotonic())

    def out_of_time(self) -> bool:
        return self.remaining() == 0

    def patience(self, seconds: float, slack: float = 3) -> float:
        """`seconds`, or `slack` more than what is left until the deadline."""
        left = self.remaining()
        return seconds if left is None else min(seconds, left + slack)

    def retrying(self) -> None:
        """A request failed and is about to be tried again: say so, once."""
        if not self.dropped and self.notice:
            self.notice("lost the connection to the worker; retrying")
        self.dropped = True

    def _lost(self, exc: Exception) -> RunthereError:
        """What a failed request means: a worker that answered before and is slow
        now has run us out of time; one that never did is unreachable."""
        if self.contacted and self.out_of_time():
            return OutOfTime()
        error = _unreachable(self.host, self.port, exc)
        return Unreachable(f"{error} {self.hint}") if self.hint else error

    def _connect(self) -> PinnedConnection:
        """A connection, over which nothing has been sent yet, to the first address
        that shows the worker's certificate. The one that answered last goes first."""
        first = (self.host, self.port)
        order = [first] + [other for other in self.addresses if other != first]
        seconds = CONNECT_SECONDS if len(order) == 1 else FALLBACK_SECONDS
        failures = []
        for host, port in order:
            if failures and self.out_of_time():
                break
            connection = None
            try:
                connection = PinnedConnection(host, port, self.fingerprint,
                                              self.patience(seconds))
                connection.connect()
            except (OSError, ValueError, http.client.HTTPException, RunthereError) as exc:
                if connection:
                    connection.close()
                failures.append(exc)
                continue
            if (host, port) != first:
                self.host, self.port = host, port
                if self.on_move:
                    self.on_move(host, port)
            return connection
        # What the preferred address said counts: a stranger at a spare one is no alarm.
        if isinstance(failures[0], RunthereError):
            extra = self.certificate_hint if failures[0].kind == "certificate" else ""
            added = " ".join(filter(None, (extra, self.hint)))
            if added:
                raise RunthereError(f"{failures[0]} {added}", failures[0].kind)
            raise failures[0]
        if len(order) == 1 or (self.contacted and self.out_of_time()):
            raise self._lost(failures[0]) from failures[0]
        tried = "; ".join(f"{host}:{port}: {_reason(exc)}"
                          for (host, port), exc in zip(order, failures))
        raise Unreachable(
            f"cannot reach the worker at any of its saved addresses ({tried}). Check that "
            "`runthere serve` is running there and that the two machines can see each other. "
            f"{self.hint}".rstrip()
        )

    def _request(self, method: str, path: str, body=None, headers: dict | None = None,
                 timeout: float = 60) -> tuple[PinnedConnection, http.client.HTTPResponse]:
        connection = self._connect()
        try:
            # Longer for a submission: the worker may be copying the whole project.
            slack = 10 if (method, path) == ("POST", "/v1/jobs") else 3
            connection.sock.settimeout(self.patience(timeout, slack))
            begun = time.monotonic()
            connection.request(method, path, body, {
                "Authorization": f"Bearer {self.secret}", **(headers or {})
            })
            response = connection.getresponse()
            connection.seconds = time.monotonic() - begun
        except (OSError, http.client.HTTPException) as exc:
            connection.close()
            lost = self._lost(exc)
            lost.sent = True  # the request may have reached the worker
            raise lost from exc
        except BaseException:
            connection.close()
            raise
        self.contacted = True
        if self.dropped:
            self.dropped = False
            if self.notice:
                self.notice("connected to the worker again")
        if response.status >= 300:
            error = _error_from(response)
            connection.close()
            if self.auth_hint and error.kind == "auth":
                error.args = (f"{error}. {self.auth_hint}",)
            raise error
        return connection, response

    def _reply(self, method: str, path: str, body=None, headers: dict | None = None,
               timeout: float = 60) -> dict:
        connection, response = self._request(method, path, body, headers, timeout)
        try:
            return json.loads(_body(response, MAX_REPLY))
        except (OSError, ValueError, RecursionError, http.client.HTTPException) as exc:
            lost = self._lost(exc)
            lost.sent = True
            raise lost from exc
        finally:
            connection.close()

    def status(self) -> dict:
        return _plain(self._reply("GET", "/v1/status"))

    def tools(self) -> dict:
        """The versions of the tools a job on the worker would find."""
        return _plain(self._reply("GET", "/v1/tools", timeout=45))

    def echo(self, data: bytes) -> float:
        """Seconds the worker takes to receive `data` and answer."""
        connection, response = self._request(
            "POST", "/v1/echo", data, {"Content-Type": "application/octet-stream"})
        try:
            _body(response, MAX_SMALL_REPLY)
        except (OSError, http.client.HTTPException) as exc:
            raise self._lost(exc) from exc
        finally:
            connection.close()
        return connection.seconds

    def jobs(self) -> list[dict]:
        return [_plain_job(job) for job in self._reply("GET", "/v1/jobs")["jobs"]]

    def job(self, job_id: str) -> dict:
        return _plain_job(self._reply("GET", f"/v1/jobs/{quote(job_id, safe='')}"))

    def cancel(self, job_id: str) -> dict:
        return _plain_job(self._reply("POST", f"/v1/jobs/{quote(job_id, safe='')}/cancel"))

    def storage(self) -> dict:
        """What the worker keeps for this token: uploaded files and job folders, with sizes."""
        said = self._reply("GET", "/v1/storage", timeout=30)
        said = said if isinstance(said, dict) else {}
        rows = said.get("jobs")
        jobs = []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict):
                job = _plain_job(row)
                jobs.append({**{key: job[key] for key in ("id", "state", "created")},
                             "bytes": _count(row.get("bytes")),
                             "workspace": row.get("workspace") is True})
        return {"cache": _held(said.get("cache")), "jobs": jobs,
                "disk_free": _count(said.get("disk_free"))}

    def free_cache(self) -> dict:
        return _held(self._reply("DELETE", "/v1/storage/cache"))

    def remove(self, job_id: str) -> dict:
        return self._reply("DELETE", f"/v1/jobs/{quote(job_id, safe='')}")

    def submit(self, directory: Path, command: list[str], env: dict | None = None,
               timeout: int | None = None, no_queue: bool = False,
               new: bool = False, keep_workspace: bool = False,
               listed=None) -> upload.Submitted:
        return upload.submit(self, directory, command, env, timeout, no_queue, new,
                             keep_workspace, listed)

    def post_job(self, spec: dict, timeout: float) -> dict:
        """The new (or matching) job, or what has to be uploaded first."""
        body = gzip.compress(json.dumps(spec).encode(), 1)
        reply = self._reply("POST", "/v1/jobs", body, {"Content-Type": "application/json",
                                                       "Content-Encoding": "gzip"}, timeout)
        if "job" in reply:
            reply["job"] = _plain_job(reply["job"])
        return reply

    def post_blobs(self, body, length: int, compressed: bool) -> dict:
        headers = {"Content-Type": "application/octet-stream", "Content-Length": str(length)}
        if compressed:
            headers["Content-Encoding"] = "gzip"
        with _Watched(body, self.notice or (lambda text: None)) as watched:
            return self._reply("POST", "/v1/blobs", watched, headers, upload.POST_SECONDS)

    def read_log(self, job_id: str, offset: int,
                 wait: float | None = None) -> tuple[bytes, int, str, int | None]:
        """Output from `offset` (negative: from the end), long-polling up to `wait` seconds."""
        query = f"offset={offset}" + ("" if wait is None else f"&wait={wait:.1f}")
        connection, response = self._request(
            "GET", f"/v1/jobs/{quote(job_id, safe='')}/log?{query}"
        )
        try:
            data = _body(response, MAX_LOG_REPLY)
            code = response.getheader("X-Exit-Code")
            return (data, int(response.getheader("X-Offset")),
                    _plain(response.getheader("X-State")), int(code) if code else None)
        except (OSError, http.client.HTTPException) as exc:
            raise self._lost(exc) from exc
        except (TypeError, ValueError):
            raise RunthereError("the worker sent output that makes no sense", "transfer") from None
        finally:
            connection.close()

    def files(self, job_id: str, request: dict) -> dict:
        """The files of a finished job: `{"paths": [...]}` or `{"changed": True}`."""
        return self._reply("POST", f"/v1/jobs/{quote(job_id, safe='')}/files",
                           json.dumps(request).encode(), {"Content-Type": "application/json"},
                           timeout=600)

    def fetch(self, job_id: str, entries: list) -> tuple[PinnedConnection,
                                                        http.client.HTTPResponse]:
        """The contents of `[path, offset]` entries, as frames. The caller closes."""
        return self._request("POST", f"/v1/jobs/{quote(job_id, safe='')}/fetch",
                             json.dumps({"files": entries}).encode(),
                             {"Content-Type": "application/json"}, timeout=600)

    def pull(self, job_id: str, path: str, destination: Path) -> list[str]:
        """Download one file or folder; the paths written."""
        report = download.download(self, job_id, destination, paths=[path],
                                   lost=self.job(job_id)["state"] == "lost")
        if report.unmatched and report.unmatched[0] in report.links:
            raise RunthereError(f"{report.unmatched[0]} is, or lies behind, a link or special "
                                "file, which is not downloaded", "not_found")
        if report.unmatched:
            raise RunthereError(f"nothing in the job matches {report.unmatched[0]}", "not_found")
        if report.conflicts:
            raise RunthereError("not written over local files: "
                                + ", ".join(name for name, _ in report.conflicts), "conflict")
        return report.written
