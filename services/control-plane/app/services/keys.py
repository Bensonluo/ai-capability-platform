"""API key lifecycle: generate, hash, encrypt for gateway resync, verify."""

import hashlib
import secrets
from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken

KEY_PREFIX = "cap"
PREFIX_DISPLAY_LEN = 8


@dataclass(frozen=True, slots=True)
class GeneratedKey:
    plaintext: str
    key_hash: str
    key_prefix: str
    key_encrypted: bytes | None


class KeyCipher:
    """Fernet wrapper; when no secret is configured, encryption is disabled (None)."""

    def __init__(self, secret: str = "") -> None:
        self._fernet: Fernet | None = Fernet(secret.encode()) if secret else None

    def encrypt(self, plaintext: str) -> bytes | None:
        if self._fernet is None:
            return None
        return self._fernet.encrypt(plaintext.encode())

    def decrypt(self, token: bytes) -> str | None:
        if self._fernet is None:
            return None
        try:
            return self._fernet.decrypt(bytes(token)).decode()
        except (InvalidToken, ValueError, TypeError):
            # malformed token or wrong key → treat as unreadable
            return None


def hash_key(plaintext: str) -> str:
    """SHA-256 hex digest. Keys carry 256-bit entropy so a fast hash is appropriate."""
    return hashlib.sha256(plaintext.encode()).hexdigest()


def generate_api_key(cipher: KeyCipher | None = None) -> GeneratedKey:
    """Generate `cap_<43 chars urlsafe>` (256-bit secret). Plaintext leaves the system
    only once, at creation time."""
    secret = secrets.token_urlsafe(32)  # 43 chars, 256-bit
    plaintext = f"{KEY_PREFIX}_{secret}"
    encrypted = cipher.encrypt(plaintext) if cipher else None
    return GeneratedKey(
        plaintext=plaintext,
        key_hash=hash_key(plaintext),
        key_prefix=plaintext[:PREFIX_DISPLAY_LEN],
        key_encrypted=encrypted,
    )
