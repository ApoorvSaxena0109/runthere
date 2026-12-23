"""Worker-side pairing codes and tokens.

State lives in files, so `runthere code` and `runthere revoke` take effect on a
running server without restarting it.
"""

from __future__ import annotations

import contextlib
import hmac
import secrets
import time
from pathlib import Path

from . import RunthereError, security
from .store import locked, read_json, write_json

MAX_ATTEMPTS = 5


class WorkerAuth:
    def __init__(self, directory: Path):
        self.pairing_path = directory / "pairing.json"
        self.tokens_path = directory / "tokens.json"
        self.lock_path = directory / "auth.lock"

    def create_code(self, ttl: int = 600, token_days: float = 30) -> str:
        code = security.new_code()
        with locked(self.lock_path):
            write_json(
                self.pairing_path,
                {
                    "code": code,
                    "expires": time.time() + ttl,
                    "attempts_left": MAX_ATTEMPTS,
                    "token_days": token_days,
                },
            )
        return code

    def redeem(self, proof: str, nonce: str, fingerprint: str, label: str) -> dict:
        """Exchange a valid pairing proof for a new token. Each code works once."""
        with locked(self.lock_path):
            pairing = read_json(self.pairing_path, None)
            if not pairing or pairing["expires"] < time.time():
                raise RunthereError("no active pairing code; run `runthere code` on the worker")

            expected = security.pairing_proof("client", pairing["code"], fingerprint, nonce)
            if not hmac.compare_digest(expected.encode(), proof.encode()):
                pairing["attempts_left"] -= 1
                if pairing["attempts_left"] <= 0:
                    self.pairing_path.unlink()
                    raise RunthereError("too many wrong attempts; the code has been cancelled. "
                                        "Run `runthere code` on the worker")
                write_json(self.pairing_path, pairing)
                raise RunthereError("wrong pairing code; check it on that machine and run "
                                    "`runthere pair` again")

            self.pairing_path.unlink()
            token_id, secret, expires = self._add(label, pairing["token_days"])

        return {
            "secret": secret,
            "token_id": token_id,
            "expires": expires,
            "proof": security.pairing_proof("server", pairing["code"], fingerprint, nonce),
        }

    def close_pairing(self) -> None:
        """Cancel the pairing code that is waiting to be used, if any."""
        with locked(self.lock_path):
            with contextlib.suppress(FileNotFoundError):
                self.pairing_path.unlink()

    def issue(self, label: str, token_days: float = 30) -> tuple[str, str, float | None]:
        """Create a token directly. Only for the owner, on the worker itself."""
        with locked(self.lock_path):
            return self._add(label, token_days)

    def _add(self, label: str, token_days: float) -> tuple[str, str, float | None]:
        secret = secrets.token_urlsafe(32)
        token_id = secrets.token_hex(4)
        now = time.time()
        expires = now + token_days * 86400 if token_days > 0 else None
        tokens = read_json(self.tokens_path, {})
        tokens[token_id] = {
            "hash": security.hash_secret(secret),
            # Labels are printed to the owner's terminal.
            "label": "".join(ch for ch in label if ch.isprintable())[:64],
            "created": now,
            "expires": expires,
        }
        write_json(self.tokens_path, tokens)
        return token_id, secret, expires

    def authenticate(self, secret: str) -> str | None:
        digest = security.hash_secret(secret)
        for token_id, entry in read_json(self.tokens_path, {}).items():
            if hmac.compare_digest(entry["hash"], digest):
                return token_id if self._live(entry) else None
        return None

    def is_active(self, token_id: str) -> bool:
        entry = read_json(self.tokens_path, {}).get(token_id)
        return bool(entry) and self._live(entry)

    def exists(self, token_id: str) -> bool:
        return token_id in read_json(self.tokens_path, {})

    def list_tokens(self) -> dict:
        return read_json(self.tokens_path, {})

    def revoke(self, token_id: str) -> bool:
        with locked(self.lock_path):
            tokens = read_json(self.tokens_path, {})
            if tokens.pop(token_id, None) is None:
                return False
            write_json(self.tokens_path, tokens)
        return True

    @staticmethod
    def _live(entry: dict) -> bool:
        return entry["expires"] is None or entry["expires"] > time.time()
