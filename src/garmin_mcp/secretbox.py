"""Encryption for secrets stored outside the process (Redis)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class SecretBox:
    """Fernet (AES-128-CBC + HMAC-SHA256) with a key derived from JWT_SIGNING_KEY.

    Rotating JWT_SIGNING_KEY makes stored values unreadable; callers treat that as
    a cache miss, which is safe because everything stored can be re-created.
    """

    def __init__(self, master_secret: str, *, purpose: str = "garmin-mcp:token-cache:v1") -> None:
        if len(master_secret) < 32:
            raise ValueError("JWT_SIGNING_KEY must be at least 32 characters")
        hkdf = HKDF(algorithm=hashes.SHA256(), length=64, salt=None, info=purpose.encode())
        material = hkdf.derive(master_secret.encode())
        self._fernet = Fernet(base64.urlsafe_b64encode(material[:32]))
        self._mac_key = material[32:]

    def __repr__(self) -> str:
        return "SecretBox(<redacted>)"

    def fingerprint(self, value: str) -> str:
        """Stable, non-reversible identifier (keyed, so it can't be brute-forced offline)."""
        return hmac.new(self._mac_key, value.encode(), hashlib.sha256).hexdigest()[:24]

    def encrypt_json(self, data: dict[str, Any]) -> bytes:
        return self._fernet.encrypt(json.dumps(data).encode())

    def decrypt_json(self, blob: bytes | str) -> dict[str, Any] | None:
        try:
            raw = blob.encode() if isinstance(blob, str) else blob
            return json.loads(self._fernet.decrypt(raw))
        except (InvalidToken, ValueError):
            return None
