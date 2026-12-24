"""Talking to a worker over a certificate-pinned connection."""

from __future__ import annotations

import gzip
import hmac
import http.client
import json
import secrets
import ssl
import time
from pathlib import Path
from urllib.parse import quote

from . import OutOfTime, RunthereError, Unreachable, download, security, upload

CONNECT_SECONDS = 15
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
        super().__init__(host, port, context=context, timeout=timeout)
        self.fingerprint = fingerprint

    def connect(self) -> None:
        super().connect()
        seen = security.fingerprint_of(self.sock.getpeercert(binary_form=True))
        if self.fingerprint is None:
            self.fingerprint = seen
        elif not hmac.compare_digest(seen, self.fingerprint):
            self.close()
            raise RunthereError(
                "the worker's certificate does not match the token. Either this is a "
                "different machine or someone is intercepting the connection. Nothing was sent.",
                "certificate",
            )


def _unreachable(host: str, port: int, exc: Exception) -> Unreachable:
    return Unreachable(
        f"cannot reach {host}:{port} ({download.printable(str(exc))}). Check that `runthere serve` is running there, "
        f"that its firewall allows TCP port {port} and that the two machines can see each other "
        "(same network, VPN or `runthere tunnel`)."
    )


def _error_from(response: http.client.HTTPResponse) -> RunthereError:
    try:
        message = json.loads(response.read())["error"]
    except (ValueError, KeyError, TypeError, RecursionError):
        message = f"HTTP {response.status}"
    error = RunthereError(download.printable(str(message)), KINDS.get(response.status))
    error.status = response.status
    return error


def pair(host: str, port: int, code: str, label: str) -> tuple[str, dict]:
    """Trade a pairing code for a token. The code itself is never transmitted."""
    connection = PinnedConnection(host, port, None, timeout=30)
    try:
        connection.connect()
        nonce = secrets.token_hex(16)
        body = json.dumps({
            "nonce": nonce,
            "label": label,
            "proof": security.pairing_proof("client", code, connection.fingerprint, nonce),
        })
        connection.request("POST", "/v1/pair", body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise _error_from(response)
        result = json.loads(response.read())
    except (OSError, http.client.HTTPException) as exc:
        raise _unreachable(host, port, exc) from exc
    finally:
        connection.close()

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
    """The same for a job. Its command stays as it is: it may rightly hold several
    lines, and is made printable where it is shown."""
    if not isinstance(job, dict):
        return job
    plain = {key: value if key == "command" else _plain(value) for key, value in job.items()}
    if type(plain.get("exit_code")) is not int:
        plain["exit_code"] = None
    return plain


class Worker:
    deadline: float | None = None  # when the caller stops waiting (monotonic)
    contacted = False  # whether it has answered at all

    def __init__(self, token: str, address: str | None = None):
        details = security.decode_token(token)
        self.host, self.port = details["host"], details["port"]
        if address:
            host, separator, port = address.rpartition(":")
            if not separator or not port.isdigit():
                raise RunthereError("the address override must look like host:port")
            self.host, self.port = host, int(port)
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

    def _lost(self, exc: Exception) -> RunthereError:
        """What a failed request means: a worker that answered before and is slow
        now has run us out of time; one that never did is unreachable."""
        if self.contacted and self.out_of_time():
            return OutOfTime()
        return _unreachable(self.host, self.port, exc)

    def _request(self, method: str, path: str, body=None, headers: dict | None = None,
                 timeout: float = 60) -> tuple[PinnedConnection, http.client.HTTPResponse]:
        connection = PinnedConnection(self.host, self.port, self.fingerprint,
                                      self.patience(CONNECT_SECONDS))
        try:
            connection.connect()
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
            raise self._lost(exc) from exc
        except BaseException:
            connection.close()
            raise
        self.contacted = True
        if response.status >= 300:
            error = _error_from(response)
            connection.close()
            raise error
        return connection, response

    def _reply(self, method: str, path: str, body=None, headers: dict | None = None,
               timeout: float = 60) -> dict:
        connection, response = self._request(method, path, body, headers, timeout)
        try:
            return json.loads(response.read())
        except (OSError, ValueError, RecursionError, http.client.HTTPException) as exc:
            raise self._lost(exc) from exc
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
            response.read()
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

    def remove(self, job_id: str) -> dict:
        return self._reply("DELETE", f"/v1/jobs/{quote(job_id, safe='')}")

    def submit(self, directory: Path, command: list[str], env: dict | None = None,
               timeout: int | None = None, no_queue: bool = False,
               new: bool = False) -> upload.Submitted:
        return upload.submit(self, directory, command, env, timeout, no_queue, new)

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
        return self._reply("POST", "/v1/blobs", body, headers, upload.POST_SECONDS)

    def read_log(self, job_id: str, offset: int,
                 wait: float | None = None) -> tuple[bytes, int, str, int | None]:
        """Output from `offset` (negative: from the end), long-polling up to `wait` seconds."""
        query = f"offset={offset}" + ("" if wait is None else f"&wait={wait:.1f}")
        connection, response = self._request(
            "GET", f"/v1/jobs/{quote(job_id, safe='')}/log?{query}"
        )
        try:
            data = response.read()
            code = response.getheader("X-Exit-Code")
            return (data, int(response.getheader("X-Offset")),
                    _plain(response.getheader("X-State")), int(code) if code else None)
        except (OSError, http.client.HTTPException) as exc:
            raise self._lost(exc) from exc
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
        report = download.download(self, job_id, destination, paths=[path])
        if report.unmatched:
            raise RunthereError(f"nothing in the job matches {report.unmatched[0]}", "not_found")
        if report.conflicts:
            raise RunthereError("not written over local files: "
                                + ", ".join(name for name, _ in report.conflicts), "conflict")
        return report.written
