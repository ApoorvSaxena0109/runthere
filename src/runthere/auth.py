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
# How long after a paired token ran out its client can pair again and keep its cache.
CACHE_SECONDS = 30 * 86400


DAMAGED = ("the worker's token list (tokens.json) is damaged, so it cannot check tokens. "
           "On the worker, run `runthere revoke --all` to discard it, then pair every "
           "computer again")


class DamagedTokens(RunthereError):
    """tokens.json cannot be read as a list of tokens. Not the same as "no such token":
    nothing may be revoked, ended or deleted because of it."""

    kind = "busy"

    def __init__(self) -> None:
        super().__init__(DAMAGED)


def _sound(tokens) -> bool:
    return isinstance(tokens, dict) and all(
        isinstance(entry, dict) and isinstance(entry.get("hash"), str)
        and all(entry.get(key) is None or type(entry[key]) in (int, float)
                for key in ("expires", "hard_expires"))
        for entry in tokens.values())


def _store(token_id: str, entry: dict) -> str:
    """The name a token's cache and uploads are kept under."""
    return entry.get("store") or token_id


def _keeps(entry: dict, now: float) -> bool:
    if access.is_live(entry, now):
        return True
    ended = [end for end in (entry.get("expires"), entry.get("hard_expires")) if end is not None]
    return bool(entry.get("client") and ended and now < min(ended) + CACHE_SECONDS)


def _ago(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} seconds ago"
    if seconds < 5400:
        return f"{round(seconds / 60)} minutes ago"
    return f"{round(seconds / 3600)} hours ago"


class WorkerAuth:
    def __init__(self, directory: Path):
        self.pairing_path = directory / "pairing.json"
        self.tokens_path = directory / "tokens.json"
        self.lock_path = directory / "auth.lock"
        self.ended_path = directory / "pairing-ended.json"  # why the last code stopped working

    def _tokens(self) -> dict:
        """The tokens, or DamagedTokens if the file cannot be read as such."""
        try:
            tokens = read_json(self.tokens_path, {})
        except (ValueError, RecursionError):
            raise DamagedTokens from None
        if not _sound(tokens):
            raise DamagedTokens
        return tokens

    def create_code(self, ttl: int = 600, token_days: float = access.DEFAULT_TOKEN_DAYS,
                    max_days: float = access.DEFAULT_MAX_DAYS, renew: bool = True) -> str:
        code = security.new_code()
        with locked(self.lock_path):
            with contextlib.suppress(OSError):
                self.ended_path.unlink()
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

    def redeem(self, proof: str, nonce: str, fingerprint: str, label: str,
               identity: str | None = None) -> dict:
        """Exchange a valid pairing proof for a new token. Each code works once.

        `identity` is what a client derives from a secret of its own. One that was
        seen before gets the cache, uploads and jobs of its earlier token. Never the label:
        the client chooses that.
        """
        with locked(self.lock_path):
            pairing = self._open_code()
            if not pairing or pairing["expires"] < time.time():
                raise RunthereError(self._why_no_code(pairing))

            expected = security.pairing_proof("client", pairing["code"], fingerprint, nonce)
            if not hmac.compare_digest(expected.encode(), proof.encode()):
                pairing["attempts_left"] -= 1
                if pairing["attempts_left"] <= 0:
                    self.pairing_path.unlink()
                    self._note_end("cancelled")
                    raise RunthereError("too many wrong attempts; the code has been cancelled. "
                                        "Run `runthere code` on the worker")
                write_json(self.pairing_path, pairing)
                left = pairing["attempts_left"]
                raise RunthereError("wrong pairing code; check it on that machine and run "
                                    f"`runthere pair` again ({left} "
                                    f"{'try' if left == 1 else 'tries'} left)")

            # From the owner's record only: the client has no say in how long it lasts.
            # One write, then the code goes: a failure before that keeps the code usable
            # and leaves no token that nobody holds.
            token_id, secret, fields, resumed = self._add(
                label, "pair", pairing["token_days"],
                pairing.get("max_days", access.DEFAULT_MAX_DAYS), pairing.get("renew", False),
                client=security.hash_secret(identity) if identity else None)
            with contextlib.suppress(FileNotFoundError):
                self.pairing_path.unlink()
            self._note_end("used")

        return {
            "resumed": resumed,
            "secret": secret,
            "token_id": token_id,
            "expires": fields["expires"],
            "hard_expires": fields["hard_expires"],
            "window": fields["window"],
            "proof": security.pairing_proof("server", pairing["code"], fingerprint, nonce),
        }

    def _note_end(self, how: str) -> None:
        """Keep why the code stopped, to say so to the next one who tries it."""
        with contextlib.suppress(OSError):
            write_json(self.ended_path, {"how": how, "at": time.time()})

    def _open_code(self) -> dict | None:
        """The code that waits for a client. A damaged file holds none."""
        try:
            found = read_json(self.pairing_path, None)
        except ValueError:
            return None
        sound = (isinstance(found, dict) and isinstance(found.get("code"), str)
                 and type(found.get("attempts_left")) is int
                 and all(type(found.get(key)) in (int, float) for key in ("expires", "token_days")))
        return found if sound else None

    def _why_no_code(self, pairing) -> str:
        """Said to a client that tried a code that no longer works: the cause and the next step."""
        nxt = "run `runthere code` on the worker for a new one"
        if pairing:  # there, but past its time
            ago = max(0, int(time.time() - pairing["expires"]))
            return f"that code expired {_ago(ago)}; {nxt}"
        try:
            ended = read_json(self.ended_path, None)
        except ValueError:  # damaged: then the cause is not known
            ended = None
        if isinstance(ended, dict):
            when = ended.get("at")
            ago = _ago(max(0, int(time.time() - when))) if isinstance(when, (int, float)) else ""
            if ended.get("how") == "used":
                return f"that code was already used {ago}; {nxt}".replace("  ", " ")
            if ended.get("how") == "cancelled":
                return (f"that code was cancelled {ago} after too many wrong tries; {nxt}"
                        .replace("  ", " "))
        return f"no active pairing code; {nxt}"

    def earlier(self, token_id: str) -> frozenset:
        """The tokens the same computer paired before `token_id`, whose jobs it may
        reach as its own. A revoked token is gone from the list, and its jobs with it."""
        tokens = self._tokens()
        mine = tokens.get(token_id) or {}
        client, made = mine.get("client"), mine.get("created") or 0
        return frozenset(other for other, entry in tokens.items()
                         if client and other != token_id and entry.get("client") == client
                         and (entry.get("created") or 0) <= made)

    def store_of(self, token_id: str) -> str:
        return _store(token_id, self._tokens().get(token_id) or {})

    def store_exists(self, store: str) -> bool:
        """Whether a token uses this store. True while the list is damaged: nothing
        may be deleted for want of a list that cannot be read."""
        try:
            tokens = self._tokens()
        except DamagedTokens:
            return True
        return any(_store(token_id, entry) == store for token_id, entry in tokens.items())

    def keeps_cache(self, store: str) -> bool:
        """Whether a token may still use this store, now or by pairing again. True while
        the list is damaged, as for `store_exists`."""
        try:
            tokens = self._tokens()
        except DamagedTokens:
            return True
        now = time.time()
        return any(_store(token_id, entry) == store and _keeps(entry, now)
                   for token_id, entry in tokens.items())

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
            token_id, secret, fields, _ = self._add(label, "new-token", token_days)
        return token_id, secret, fields["expires"]

    def _add(self, label: str, how: str, token_days: float,
             max_days: float = access.DEFAULT_MAX_DAYS, renew: bool = True,
             client: str | None = None) -> tuple[str, str, dict, bool]:
        """Store a new token. `client` is the hash of the identity of the computer that
        paired; if it paired before, the token takes over the store of the earlier one.
        Called with the lock held. True at the end if it took over an earlier store."""
        secret = secrets.token_urlsafe(32)
        token_id = secrets.token_hex(4)
        fields = access.new_fields(how, token_days, max_days, renew, now=time.time())
        tokens = self._tokens()
        earlier = [(entry.get("created") or 0, _store(other, entry))
                   for other, entry in tokens.items() if client and entry.get("client") == client]
        tokens[token_id] = {
            "hash": security.hash_secret(secret),
            # Labels are printed to the owner's terminal.
            "label": "".join(ch for ch in label if ch.isprintable())[:64],
            **fields,
        }
        if client:
            tokens[token_id]["client"] = client
            if earlier:
                tokens[token_id]["store"] = max(earlier)[1]
        write_json(self.tokens_path, tokens)
        return token_id, secret, fields, bool(earlier)

    def authenticate(self, secret: str, address: str | None = None,
                     renew: bool = True) -> str | None:
        """The token's ID. A successful call is what renews a paired token."""
        digest = security.hash_secret(secret)
        for token_id, entry in self._tokens().items():
            if hmac.compare_digest(entry["hash"], digest):
                usable = access.use(self.tokens_path, self.lock_path, token_id, entry,
                                    time.time(), address, extend=renew)
                return token_id if usable else None
        return None

    def is_active(self, token_id: str) -> bool:
        """False once a token ended or was revoked. True while the list is damaged: that
        is not a revocation, and a healthy job must not be stopped for it."""
        try:
            entry = self._tokens().get(token_id)
        except DamagedTokens:
            return True
        return bool(entry) and access.is_live(entry, time.time())

    def lifetime(self, token_id: str) -> dict | None:
        entry = self._tokens().get(token_id)
        return access.lifetime(entry) if entry else None

    def exists(self, token_id: str) -> bool:
        """False once a token was revoked. True while the list is damaged, as for `is_active`."""
        try:
            return token_id in self._tokens()
        except DamagedTokens:
            return True

    def forget_all(self) -> None:
        """Close pairing and forget every token, with what would let one take over a cache."""
        with locked(self.lock_path):
            for path in (self.pairing_path, self.tokens_path):
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()

    def list_tokens(self) -> dict:
        return self._tokens()

    def revoke(self, token_id: str) -> bool:
        with locked(self.lock_path):
            tokens = self._tokens()
            gone = tokens.pop(token_id, None)
            if gone is None:
                return False
            # Revoking wins: an ended token must not hand the same cache to a new one.
            store, now = _store(token_id, gone), time.time()
            for other, entry in tokens.items():
                if _store(other, entry) == store and not access.is_live(entry, now):
                    entry.pop("client", None)
            write_json(self.tokens_path, tokens)
        return True
