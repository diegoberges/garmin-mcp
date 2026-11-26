"""Configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


@dataclass(frozen=True)
class Settings:
    garmin_api_key: str = field(repr=False)
    # Public URL of the deployment (e.g. https://garmin-mcp.vercel.app). When set,
    # the MCP endpoint is protected with GitHub OAuth.
    public_base_url: str | None = None
    github_client_id: str | None = None
    github_client_secret: str | None = field(default=None, repr=False)
    allowed_github_users: frozenset[str] = frozenset()
    # Secret used to sign FastMCP-issued tokens and encrypt OAuth state at rest.
    jwt_signing_key: str | None = field(default=None, repr=False)
    redis_url: str | None = field(default=None, repr=False)

    @property
    def remote_auth_enabled(self) -> bool:
        return self.public_base_url is not None


def load_settings(*, require_auth_config: bool = False) -> Settings:
    """Build settings from the environment.

    ``require_auth_config`` is used by the HTTP entrypoints: a publicly reachable
    server must never run without OAuth in front of the Garmin data.
    """
    api_key = _env("GARMIN_PERSONAL_API_KEY")
    if api_key is None:
        raise ConfigError(
            "GARMIN_PERSONAL_API_KEY is not set. Create a key at "
            "https://connect.garmin.com/app/settings/personalApiToken"
        )

    allowed = frozenset(
        u.strip().lower()
        for u in (_env("ALLOWED_GITHUB_USERS") or "").split(",")
        if u.strip()
    )
    settings = Settings(
        garmin_api_key=api_key,
        public_base_url=(_env("BASE_URL") or "").rstrip("/") or None,
        github_client_id=_env("GITHUB_CLIENT_ID"),
        github_client_secret=_env("GITHUB_CLIENT_SECRET"),
        allowed_github_users=allowed,
        jwt_signing_key=_env("JWT_SIGNING_KEY"),
        redis_url=_env("REDIS_URL") or _env("KV_URL"),
    )

    if require_auth_config or settings.remote_auth_enabled:
        missing = [
            name
            for name, value in (
                ("BASE_URL", settings.public_base_url),
                ("GITHUB_CLIENT_ID", settings.github_client_id),
                ("GITHUB_CLIENT_SECRET", settings.github_client_secret),
                ("JWT_SIGNING_KEY", settings.jwt_signing_key),
                ("ALLOWED_GITHUB_USERS", settings.allowed_github_users or None),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                "Remote (HTTP) mode requires these environment variables: " + ", ".join(missing)
            )
        if len(settings.jwt_signing_key or "") < 32:
            raise ConfigError("JWT_SIGNING_KEY must be at least 32 characters (use `openssl rand -hex 32`).")
        if _env("VERCEL") and not settings.redis_url:
            raise ConfigError(
                "On Vercel, REDIS_URL (or KV_URL) is required: serverless instances share "
                "no memory or disk, so OAuth state must live in Redis."
            )
    return settings
