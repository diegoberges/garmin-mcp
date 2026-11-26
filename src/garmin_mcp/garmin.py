"""Minimal async client for Garmin's official Personal API (no Garmin SDK).

The API has two operations we need:
- ``POST /personalapitoken-service/.../token`` with ``Authorization: ApiKey <key>``
  returns a JWT access token (plain text) valid for 24 h. There is no refresh token.
- ``GET <data path>`` with ``Authorization: Bearer <jwt>`` returns JSON.

Secret handling:
- The API key is only ever sent to ``BASE_URL`` (hard-coded, HTTPS, redirects off).
- The access token lives in memory and, when Redis is configured, encrypted in
  Redis so serverless instances share it instead of re-exchanging the key.
- Neither value is logged or returned by any tool.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from fastmcp.exceptions import ToolError

from .secretbox import SecretBox

_LOGGER = logging.getLogger(__name__)
# httpx logs every request URL at INFO; keep it quiet so nothing request-related leaks into logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
REFRESH_WINDOW_SECONDS = 60 * 60  # renew 1 h before expiry
FALLBACK_LIFETIME_SECONDS = 23 * 60 * 60  # if the JWT has no readable exp
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class GarminError(ToolError):
    """A user-facing error talking to Garmin (shown to the model as a tool error)."""


@dataclass(frozen=True)
class AccessToken:
    value: str = field(repr=False)
    expires_at: float

    def fresh(self, now: float) -> bool:
        return self.expires_at - now > REFRESH_WINDOW_SECONDS


class TokenCache(Protocol):
    async def load(self) -> AccessToken | None: ...
    async def save(self, token: AccessToken) -> None: ...
    async def clear(self) -> None: ...


class MemoryTokenCache:
    def __init__(self) -> None:
        self._token: AccessToken | None = None

    async def load(self) -> AccessToken | None:
        return self._token

    async def save(self, token: AccessToken) -> None:
        self._token = token

    async def clear(self) -> None:
        self._token = None


class RedisTokenCache:
    """Encrypted shared cache. The Redis key name is an HMAC of the API key, so a
    rotated key never reuses an old token and the name reveals nothing."""

    def __init__(self, redis_client: Any, box: SecretBox, api_key: str) -> None:
        self._redis = redis_client
        self._box = box
        self._key = f"garmin-mcp:access-token:{box.fingerprint(api_key)}"

    async def load(self) -> AccessToken | None:
        try:
            raw = await self._redis.get(self._key)
        except Exception as exc:  # Redis down: fall back to exchanging the key
            _LOGGER.warning("Token cache read failed: %s", type(exc).__name__)
            return None
        if not raw:
            return None
        data = self._box.decrypt_json(raw)
        if not data:
            return None
        return AccessToken(value=data["value"], expires_at=float(data["expires_at"]))

    async def save(self, token: AccessToken) -> None:
        ttl = int(token.expires_at - time.time())
        if ttl <= 0:
            return
        blob = self._box.encrypt_json({"value": token.value, "expires_at": token.expires_at})
        try:
            await self._redis.set(self._key, blob, ex=ttl)
        except Exception as exc:
            _LOGGER.warning("Token cache write failed: %s", type(exc).__name__)

    async def clear(self) -> None:
        try:
            await self._redis.delete(self._key)
        except Exception as exc:
            _LOGGER.warning("Token cache delete failed: %s", type(exc).__name__)


class TwoLevelTokenCache:
    """Per-instance memory in front of a shared cache."""

    def __init__(self, shared: TokenCache) -> None:
        self._memory = MemoryTokenCache()
        self._shared = shared

    async def load(self) -> AccessToken | None:
        return await self._memory.load() or await self._shared.load()

    async def save(self, token: AccessToken) -> None:
        await self._memory.save(token)
        await self._shared.save(token)

    async def clear(self) -> None:
        await self._memory.clear()
        await self._shared.clear()


def jwt_expiry(token: str, now: float) -> float:
    """Read ``exp`` without verifying the signature (Garmin verifies it, we only schedule renewal)."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return now + FALLBACK_LIFETIME_SECONDS


class GarminService:
    def __init__(
        self,
        api_key: str,
        *,
        cache: TokenCache | None = None,
        http: httpx.AsyncClient | None = None,
        clock: Any = time.time,
    ) -> None:
        self._api_key = api_key
        self._cache = cache or MemoryTokenCache()
        self._http = http
        self._clock = clock
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:  # never show the key
        return f"{type(self).__name__}(base_url={BASE_URL!r})"

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=BASE_URL, timeout=TIMEOUT, follow_redirects=False
            )
        return self._http

    async def _token(self, *, force_refresh: bool = False) -> str:
        async with self._lock:
            if not force_refresh:
                cached = await self._cache.load()
                if cached and cached.fresh(self._clock()):
                    return cached.value
            token = await self._exchange_key()
            await self._cache.save(token)
            return token.value

    async def _exchange_key(self) -> AccessToken:
        try:
            resp = await self._client().post(
                TOKEN_PATH, headers={"Authorization": f"ApiKey {self._api_key}", "Accept": "*/*"}
            )
        except httpx.HTTPError as exc:
            raise GarminError(f"Could not reach Garmin to obtain a token ({type(exc).__name__}).") from exc
        if resp.status_code in (400, 401, 403):
            raise GarminError(
                f"Garmin rejected the Personal API key (HTTP {resp.status_code}). It may be expired or "
                "deleted: create a new one at https://connect.garmin.com/app/settings/personalApiToken "
                "and update GARMIN_PERSONAL_API_KEY."
            )
        if resp.status_code == 429:
            raise GarminError("Garmin rate limit reached while obtaining a token. Wait and try again.")
        if not resp.is_success:
            raise GarminError(f"Could not obtain a Garmin access token (HTTP {resp.status_code}).")
        value = resp.text.strip()
        if value.count(".") != 2:
            raise GarminError("Garmin's token endpoint returned an unexpected response.")
        _LOGGER.info("Obtained a new Garmin access token")
        return AccessToken(value=value, expires_at=jwt_expiry(value, self._clock()))

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if not path.startswith("/") or path.startswith(TOKEN_PATH):
            raise GarminError("Invalid API path.")
        for attempt in (0, 1):
            token = await self._token(force_refresh=attempt == 1)
            try:
                resp = await self._client().get(
                    path,
                    params=params,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                )
            except httpx.HTTPError as exc:
                raise GarminError(f"Network error calling Garmin ({path}): {type(exc).__name__}") from exc
            if resp.status_code == 401 and attempt == 0:
                _LOGGER.info("Garmin returned 401; renewing the access token and retrying once")
                await self._cache.clear()
                continue
            if not resp.is_success:
                raise GarminError(_describe_http_error(resp.status_code, resp.text, path))
            if not resp.content:
                return None
            try:
                return resp.json()
            except ValueError as exc:
                raise GarminError(f"Garmin returned a non-JSON response for {path}.") from exc
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()


def _describe_http_error(status: int, body: str, path: str) -> str:
    detail = (body or "").strip()[:300]
    if status == 401:
        return "Garmin rejected the access token even after renewing it. The Personal API key may have been revoked."
    if status == 403:
        return f"Garmin denied access to {path} (HTTP 403). This data may not be available via the Personal API."
    if status == 404:
        return f"Not found: {path} (HTTP 404). Check the id/date, or the endpoint may not exist."
    if status == 400:
        return (
            f"Garmin rejected the request to {path} (HTTP 400). The date range may be too long "
            f"for this endpoint or a parameter is invalid. {detail}"
        ).strip()
    if status == 429:
        return "Garmin rate limit reached (HTTP 429). Wait a bit before trying again."
    return f"Garmin error on {path}: HTTP {status}. {detail}".strip()
