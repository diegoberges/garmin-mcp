"""Build the FastMCP server (local stdio or remote HTTP with GitHub OAuth)."""

from __future__ import annotations

import logging
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import AuthorizationError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext

from .config import Settings
from .garmin import GarminService, MemoryTokenCache, RedisTokenCache, TwoLevelTokenCache
from .secretbox import SecretBox
from .tools import register_tools

_LOGGER = logging.getLogger(__name__)

INSTRUCTIONS = """\
Read-only access to the user's own Garmin Connect data through Garmin's official Personal API.
Dates are YYYY-MM-DD in the user's local calendar; 'today', 'yesterday' and '-N' (N days ago) also work.
Start with get_daily_summary for general questions about a day or week, get_sleep / get_hrv /
get_body_battery for recovery, and list_activities -> get_activity for workouts.
Long intraday series are downsampled unless raw=true.
"""


class GitHubAllowlistMiddleware(Middleware):
    """Reject any MCP request whose GitHub login is not on the allowlist.

    GitHub OAuth proves *who* the caller is; this decides *whether* they may read
    this Garmin account. Without it, any GitHub user could connect.
    """

    def __init__(self, allowed_logins: frozenset[str]) -> None:
        self._allowed = allowed_logins

    async def on_request(self, context: MiddlewareContext[Any], call_next: Any) -> Any:
        token = get_access_token()
        login = str((token.claims or {}).get("login") or "").lower() if token else ""
        if not login or login not in self._allowed:
            _LOGGER.warning("Rejected MCP request from GitHub user %r", login or None)
            raise AuthorizationError("This GitHub account is not allowed to use this server.")
        return await call_next(context)


def build_auth(settings: Settings) -> Any:
    from fastmcp.server.auth.providers.github import GitHubProvider

    client_storage = None
    if settings.redis_url:
        from key_value.aio.stores.redis import RedisStore
        from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

        client_storage = FernetEncryptionWrapper(
            RedisStore(url=settings.redis_url, default_collection="garmin-mcp-oauth"),
            source_material=settings.jwt_signing_key,
            salt="garmin-mcp-oauth-storage",
        )

    return GitHubProvider(
        client_id=settings.github_client_id,
        client_secret=settings.github_client_secret,
        base_url=settings.public_base_url,
        # Only identity is needed; the default "user" scope would also allow profile writes.
        required_scopes=["read:user"],
        jwt_signing_key=settings.jwt_signing_key,
        client_storage=client_storage,
        cache_ttl_seconds=300,
    )


def build_token_cache(settings: Settings) -> MemoryTokenCache | TwoLevelTokenCache:
    if not (settings.redis_url and settings.jwt_signing_key):
        return MemoryTokenCache()
    import redis.asyncio as redis

    client = redis.Redis.from_url(settings.redis_url, socket_timeout=5)
    box = SecretBox(settings.jwt_signing_key)
    return TwoLevelTokenCache(RedisTokenCache(client, box, settings.garmin_api_key))


def build_server(settings: Settings, *, service: GarminService | None = None) -> FastMCP:
    if service is None:
        service = GarminService(settings.garmin_api_key, cache=build_token_cache(settings))
    auth = build_auth(settings) if settings.remote_auth_enabled else None
    middleware = (
        [GitHubAllowlistMiddleware(settings.allowed_github_users)] if settings.remote_auth_enabled else []
    )
    mcp = FastMCP(name="Garmin Connect", instructions=INSTRUCTIONS, auth=auth, middleware=middleware)
    register_tools(mcp, service)
    return mcp
