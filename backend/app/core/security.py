"""Cryptographic helpers. Formats are byte-compatible with the data written by the previous Node version."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import get_settings

# ---------------- Random tokens and hashing ----------------


def random_token(nbytes: int = 32) -> str:
    """URL-safe random token (base64url, no padding), like Node's randomBytes().toString('base64url')."""
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def safe_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# ---------------- Token encryption at rest (AES-256-GCM) ----------------
# Format: v1:<iv b64>:<tag b64>:<ciphertext b64>


def encrypt(plaintext: str) -> str:
    iv = os.urandom(12)
    sealed = AESGCM(get_settings().encryption_key_bytes).encrypt(iv, plaintext.encode(), None)
    ciphertext, tag = sealed[:-16], sealed[-16:]
    return ":".join(["v1", *(base64.b64encode(p).decode() for p in (iv, tag, ciphertext))])


def decrypt(payload: str) -> str:
    version, iv, tag, ciphertext = payload.split(":")
    if version != "v1":
        raise ValueError("Unrecognized ciphertext format")
    data = base64.b64decode(ciphertext) + base64.b64decode(tag)
    return AESGCM(get_settings().encryption_key_bytes).decrypt(base64.b64decode(iv), data, None).decode()


# ---------------- Passwords (scrypt) ----------------
# Format: scrypt$N$r$p$<salt b64>$<key b64>

_SCRYPT = {"n": 16384, "r": 8, "p": 1}
_KEY_LEN = 64


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    key = hashlib.scrypt(password.encode(), salt=salt, dklen=_KEY_LEN, maxmem=64 * 1024 * 1024, **_SCRYPT)
    params = f"{_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}"
    return f"scrypt${params}${base64.b64encode(salt).decode()}${base64.b64encode(key).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, n, r, p, salt_b64, key_b64 = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    expected = base64.b64decode(key_b64)
    actual = hashlib.scrypt(
        password.encode(),
        salt=base64.b64decode(salt_b64),
        n=int(n),
        r=int(r),
        p=int(p),
        dklen=len(expected),
        maxmem=64 * 1024 * 1024,
    )
    return hmac.compare_digest(actual, expected)
