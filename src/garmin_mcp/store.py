"""Persistent state: OAuth clients/tokens, the Garmin key and the Garmin access token.

Production uses Redis with every value encrypted (Fernet, key derived from
JWT_SIGNING_KEY). Local runs use an in-memory store.
"""

from __future__ import annotations

import hashlib
import logging

from key_value.aio.protocols import AsyncKeyValue
from key_value.aio.stores.memory import MemoryStore

from .config import Settings

_LOGGER = logging.getLogger(__name__)

GARMIN_KEY_COLLECTION = "garmin-key"


def build_store(settings: Settings) -> AsyncKeyValue:
    if not settings.redis_url:
        return MemoryStore()
    from key_value.aio.stores.redis import RedisStore
    from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

    assert settings.jwt_signing_key  # enforced by load_settings in remote mode
    return FernetEncryptionWrapper(
        RedisStore(url=settings.redis_url, default_collection="garmin-mcp"),
        source_material=settings.jwt_signing_key,
        salt="garmin-mcp-state-v1",
        # After rotating JWT_SIGNING_KEY old entries read as missing: sessions end and
        # Claude reconnects, instead of every request failing.
        raise_on_decryption_error=False,
    )


def fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()[:16]


class GarminKeySource:
    """Where the Personal API key comes from.

    The key entered on the login page (stored encrypted) wins over the
    GARMIN_PERSONAL_API_KEY environment variable, so it can be rotated from the
    browser without redeploying.
    """

    def __init__(self, store: AsyncKeyValue | None, env_key: str | None) -> None:
        self._store = store
        self._env_key = env_key

    async def get(self) -> str | None:
        if self._store is not None:
            try:
                data = await self._store.get("current", collection=GARMIN_KEY_COLLECTION)
            except Exception as exc:
                _LOGGER.warning("Could not read the stored Garmin key: %s", type(exc).__name__)
                data = None
            if data and data.get("key"):
                return str(data["key"])
        return self._env_key

    async def has_stored_key(self) -> bool:
        return self._store is not None and bool(
            await self._store.get("current", collection=GARMIN_KEY_COLLECTION)
        )

    async def set(self, key: str) -> None:
        if self._store is None:
            raise RuntimeError("No store configured for the Garmin key")
        await self._store.put("current", {"key": key}, collection=GARMIN_KEY_COLLECTION)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(<redacted>)"

