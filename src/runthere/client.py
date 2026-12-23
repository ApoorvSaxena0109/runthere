"""Talking to a worker over a certificate-pinned connection."""

from __future__ import annotations

import base64
import hmac
import http.client
import json
import secrets
import ssl
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import quote

from . import RunthereError, archive, security

CONNECT_SECONDS = 15


class PinnedConnection(http.client.HTTPSConnection):
    """HTTPS that trusts exactly one certificate, identified by its fingerprint.

    With no fingerprint (first contact, during pairing) it records the one it sees.
    """

    def __init__(self, host: str, port: int, fingerprint: str | None, timeout: float):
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
                "different machine or someone is intercepting the connection. Nothing was sent."
            )


class Unreachable(RunthereError):
    """A network failure, as opposed to the worker refusing a request."""


def _unreachable(host: str, port: int, exc: Exception) -> Unreachable:
    return Unreachable(
        f"cannot reach {host}:{port} ({exc}). Check that `runthere serve` is running there "
        "and that the two machines can see each other (same network, VPN or `runthere tunnel`)."
    )


def _error_from(response: http.client.HTTPResponse) -> RunthereError:
    try:
        message = json.loads(response.read())["error"]
    except (ValueError, KeyError, TypeError):
        message = f"HTTP {response.status}"
    return RunthereError(message)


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
        raise RunthereError("the other side does not know the pairing code; not saving its token")
    token = security.encode_token(host, port, connection.fingerprint, result["secret"])
    return token, result


class Worker:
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

    def _request(self, method: str, path: str, body=None, headers: dict | None = None,
                 timeout: float = 60) -> tuple[PinnedConnection, http.client.HTTPResponse]:
        connection = PinnedConnection(self.host, self.port, self.fingerprint, CONNECT_SECONDS)
        try:
            connection.connect()
            connection.sock.settimeout(timeout)
            connection.request(method, path, body, {
                "Authorization": f"Bearer {self.secret}", **(headers or {})
            })
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            connection.close()
            raise _unreachable(self.host, self.port, exc) from exc
        if response.status >= 300:
            error = _error_from(response)
            connection.close()
            raise error
        return connection, response

    def _json(self, method: str, path: str) -> dict:
        connection, response = self._request(method, path)
        try:
            return json.loads(response.read())
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise _unreachable(self.host, self.port, exc) from exc
        finally:
            connection.close()

    def status(self) -> dict:
        return self._json("GET", "/v1/status")

    def jobs(self) -> list[dict]:
        return self._json("GET", "/v1/jobs")["jobs"]

    def job(self, job_id: str) -> dict:
        return self._json("GET", f"/v1/jobs/{quote(job_id, safe='')}")

    def cancel(self, job_id: str) -> dict:
        return self._json("POST", f"/v1/jobs/{quote(job_id, safe='')}/cancel")

    def remove(self, job_id: str) -> dict:
        return self._json("DELETE", f"/v1/jobs/{quote(job_id, safe='')}")

    def submit(self, directory: Path, command: list[str], env: dict | None = None,
               timeout: int | None = None, no_queue: bool = False) -> tuple[dict, list[str], int]:
        limit = self.status()["max_upload_bytes"]
        spec = {"command": command, "env": env or {}, "timeout": timeout, "no_queue": no_queue}
        with tempfile.TemporaryFile() as bundle:
            skipped = archive.pack_project(directory, bundle)
            size = bundle.tell()
            if size > limit:
                raise RunthereError(
                    f"the project is {size >> 20} MB compressed, over the worker's "
                    f"{limit >> 20} MB limit. Exclude data with a {archive.IGNORE_FILE} file."
                )
            bundle.seek(0)
            connection, response = self._request("POST", "/v1/jobs", bundle, {
                "Content-Type": "application/gzip",
                "Content-Length": str(size),
                "X-Runthere-Spec": base64.b64encode(json.dumps(spec).encode()).decode(),
            }, timeout=600)
            try:
                return json.loads(response.read()), skipped, size
            except (OSError, ValueError, http.client.HTTPException) as exc:
                raise _unreachable(self.host, self.port, exc) from exc
            finally:
                connection.close()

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
                    response.getheader("X-State"), int(code) if code else None)
        except (OSError, http.client.HTTPException) as exc:
            raise _unreachable(self.host, self.port, exc) from exc
        finally:
            connection.close()

    def pull(self, job_id: str, path: str, destination: Path) -> list[str]:
        path = archive.safe_relative(path)
        url = f"/v1/jobs/{quote(job_id, safe='')}/files?path={quote(path, safe='')}"
        connection, response = self._request("GET", url, timeout=600)
        try:
            destination.mkdir(parents=True, exist_ok=True)
            files = archive.extract(response, destination, within=path)
            while response.read(1 << 16):
                pass
            if response.length:  # bytes promised but never received
                raise RunthereError(f"the download of {path} was cut off; run `runthere pull` again")
            return files
        except (OSError, EOFError, tarfile.TarError, http.client.HTTPException) as exc:
            raise RunthereError(f"the download of {path} was incomplete: {exc}") from exc
        finally:
            connection.close()
