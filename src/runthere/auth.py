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

from . import RunthereError, access, security
from .store import locked, read_json, write_json

MAX_ATTEMPTS = 5


class WorkerAuth:
    def __init__(self, directory: Path):
        self.pairing_path = directory / "pairing.json"
        self.tokens_path = directory / "tokens.json"
        self.lock_path = directory / "auth.lock"

    def create_code(self, ttl: int = 600, token_days: float = access.DEFAULT_TOKEN_DAYS,
                    max_days: float = access.DEFAULT_MAX_DAYS, renew: bool = True) -> str:
        code = security.new_code()
        with locked(self.lock_path):
            write_json(
                self.pairing_path,
                {
                    "code": code,
                    "expires": time.time() + ttl,
                    "attempts_left": MAX_ATTEMPTS,
                    "token_days": token_days,
                    "max_days": max_days,
                    "renew": renew,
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
            # From the owner's record only: the client has no say in how long it lasts.
            token_id, secret, fields = self._add(
                label, "pair", pairing["token_days"],
                pairing.get("max_days", access.DEFAULT_MAX_DAYS), pairing.get("renew", False))

        return {
            "secret": secret,
            "token_id": token_id,
            "expires": fields["expires"],
            "hard_expires": fields["hard_expires"],
            "window": fields["window"],
            "proof": security.pairing_proof("server", pairing["code"], fingerprint, nonce),
        }

    def close_pairing(self) -> None:
        """Cancel the pairing code that is waiting to be used, if any."""
        with locked(self.lock_path):
            with contextlib.suppress(FileNotFoundError):
                self.pairing_path.unlink()

    def issue(self, label: str, token_days: float = access.DEFAULT_TOKEN_DAYS) \
            -> tuple[str, str, float | None]:
        """Create a token directly. Only for the owner, on the worker itself.

        It keeps the date it is given: use does not renew it.
        """
        with locked(self.lock_path):
            token_id, secret, fields = self._add(label, "new-token", token_days)
        return token_id, secret, fields["expires"]

    def _add(self, label: str, how: str, token_days: float,
             max_days: float = access.DEFAULT_MAX_DAYS, renew: bool = True) \
            -> tuple[str, str, dict]:
        secret = secrets.token_urlsafe(32)
        token_id = secrets.token_hex(4)
        fields = access.new_fields(how, token_days, max_days, renew, now=time.time())
        tokens = read_json(self.tokens_path, {})
        tokens[token_id] = {
            "hash": security.hash_secret(secret),
            # Labels are printed to the owner's terminal.
            "label": "".join(ch for ch in label if ch.isprintable())[:64],
            **fields,
        }
        write_json(self.tokens_path, tokens)
        return token_id, secret, fields

    def authenticate(self, secret: str, address: str | None = None,
                     renew: bool = True) -> str | None:
        """The token's ID. A successful call is what renews a paired token."""
        digest = security.hash_secret(secret)
        for token_id, entry in read_json(self.tokens_path, {}).items():
            if hmac.compare_digest(entry["hash"], digest):
                usable = access.use(self.tokens_path, self.lock_path, token_id, entry,
                                    time.time(), address, extend=renew)
                return token_id if usable else None
        return None

    def is_active(self, token_id: str) -> bool:
        entry = read_json(self.tokens_path, {}).get(token_id)
        return bool(entry) and access.is_live(entry, time.time())

    def lifetime(self, token_id: str) -> dict | None:
        entry = read_json(self.tokens_path, {}).get(token_id)
        return access.lifetime(entry) if entry else None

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
