"""Pairing codes, tokens and TLS certificates."""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from cryptography.x509.oid import NameOID

from . import RunthereError

# No I, O, 0 or 1, so a code can be read aloud or retyped without mistakes.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
TOKEN_PREFIX = "rt_"


def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def pairing_proof(role: str, code: str, fingerprint: str, nonce: str) -> str:
    """Prove knowledge of the code for one specific TLS certificate.

    Binding the proof to the certificate means a machine-in-the-middle, which has
    to present its own certificate, cannot relay it. scrypt makes guessing the
    code from a captured proof impractical within the code's lifetime.
    """
    salt = f"runthere-{role}|{fingerprint}|{nonce}".encode()
    # hashlib.scrypt is missing from Pythons built against LibreSSL (macOS system Python).
    return Scrypt(salt=salt, length=32, n=2**14, r=8, p=1).derive(normalize_code(code).encode()).hex()


def client_identity(secret: str, fingerprint: str) -> str:
    """What a client tells one worker, so that it is known again when it pairs again.

    Bound to the worker's certificate: what one worker (or somebody posing as it
    during pairing) is told is of no use with any other.
    """
    message = f"runthere-client|{fingerprint}".encode()
    return hmac.new(bytes.fromhex(secret), message, hashlib.sha256).hexdigest()


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def fingerprint_of(der_certificate: bytes) -> str:
    return hashlib.sha256(der_certificate).hexdigest()


def encode_token(host: str, port: int, fingerprint: str, secret: str) -> str:
    payload = json.dumps({"h": host, "p": port, "f": fingerprint, "s": secret})
    return TOKEN_PREFIX + base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode_token(token: str) -> dict:
    token = token.strip()
    if not token.startswith(TOKEN_PREFIX):
        raise RunthereError(f"not a runthere token (it should start with {TOKEN_PREFIX}); "
                            "`runthere new-token` on the worker makes one", "auth")
    body = token[len(TOKEN_PREFIX):]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return {
            "host": str(data["h"]),
            "port": int(data["p"]),
            "fingerprint": str(data["f"]),
            "secret": str(data["s"]),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise RunthereError("the token is damaged; copy it again in full", "auth") from exc


def _write_private(path: Path, data: bytes) -> None:
    """Write `data` to a file only its owner can read, all at once."""
    temporary = path.with_name(path.name + ".part")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def ensure_certificate(directory: Path) -> tuple[Path, Path, str]:
    """Create the worker's self-signed certificate once and return its fingerprint."""
    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"

    if not (cert_path.exists() and key_path.exists()):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "runthere-worker")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .sign(key, hashes.SHA256())
        )
        # Each file is written whole under another name and then moved into place, the
        # certificate last: a crash leaves no half-written file that stops every later start.
        _write_private(key_path, key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        _write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))

    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except ValueError:
        raise RunthereError(f"{cert_path} is damaged. If you delete it and key.pem, `runthere "
                            "serve` makes a new identity, and every client must pair again") \
            from None
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except ValueError:
        raise RunthereError(f"{key_path} is damaged. If you delete it and cert.pem, `runthere "
                            "serve` makes a new identity, and every client must pair again") \
            from None
    shown = serialization.PublicFormat.SubjectPublicKeyInfo
    if (cert.public_key().public_bytes(serialization.Encoding.DER, shown)
            != key.public_key().public_bytes(serialization.Encoding.DER, shown)):
        raise RunthereError(f"{cert_path} and {key_path} do not belong together. Delete both and "
                            "`runthere serve` makes a new identity; every client must pair again")
    der = cert.public_bytes(serialization.Encoding.DER)
    return cert_path, key_path, fingerprint_of(der)
