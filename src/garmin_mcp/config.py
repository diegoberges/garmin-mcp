"""Configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Europe/Madrid"
MIN_OWNER_PASSWORD = 12
MIN_SIGNING_KEY = 32
DEFAULT_REDIRECT_HOSTS = ("claude.ai", "claude.com", "chatgpt.com", "localhost", "127.0.0.1")


def session_file() -> Path:
    """Where `garmin-mcp login` leaves the Garmin Connect session in local mode."""
    return Path.home() / ".config" / "garmin-mcp" / "session.json"


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or invalid."""


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def user_timezone() -> ZoneInfo:
    """Zone that defines "today"; the host clock is not usable (Vercel runs in UTC)."""
    name = _env("TIMEZONE") or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(name)
    except (OSError, ValueError, KeyError) as exc:
        raise ConfigError(f"TIMEZONE is not a valid IANA time zone: {name!r}") from exc


@dataclass(frozen=True)
class Settings:
    # Optional in remote mode: the key can be entered on the login page instead.
    garmin_api_key: str | None = field(default=None, repr=False)
    # Public URL of the deployment (e.g. https://garmin-mcp.vercel.app). When set,
    # the MCP endpoint is protected by the built-in owner login.
    public_base_url: str | None = None
    owner_password: str | None = field(default=None, repr=False)
    # Secret used to encrypt everything stored in Redis.
    jwt_signing_key: str | None = field(default=None, repr=False)
    redis_url: str | None = field(default=None, repr=False)
    # Hosts an OAuth client may redirect back to (stops a fake client from receiving the login code).
    allowed_redirect_hosts: tuple[str, ...] = DEFAULT_REDIRECT_HOSTS

    @property
    def remote_auth_enabled(self) -> bool:
        return self.public_base_url is not None


def load_settings(*, require_auth_config: bool = False) -> Settings:
    """Build settings from the environment.

    ``require_auth_config`` is used by the HTTP entrypoints: a publicly reachable
    server must never run without the login in front of the Garmin data.
    """
    user_timezone()  # fail at startup if TIMEZONE is invalid
    hosts = tuple(
        h.strip().lower() for h in (_env("ALLOWED_REDIRECT_HOSTS") or "").split(",") if h.strip()
    )
    settings = Settings(
        garmin_api_key=_env("GARMIN_PERSONAL_API_KEY"),
        public_base_url=(_env("BASE_URL") or "").rstrip("/") or None,
        owner_password=_env("OWNER_PASSWORD"),
        jwt_signing_key=_env("JWT_SIGNING_KEY"),
        redis_url=_env("REDIS_URL") or _env("KV_URL"),
        allowed_redirect_hosts=hosts or DEFAULT_REDIRECT_HOSTS,
    )

    remote = require_auth_config or settings.remote_auth_enabled
    if not remote:
        if settings.garmin_api_key is None:
            raise ConfigError(
                "GARMIN_PERSONAL_API_KEY is not set. Create a key at "
                "https://connect.garmin.com/app/settings/personalApiToken"
            )
        return settings

    missing = [
        name
        for name, value in (
            ("BASE_URL", settings.public_base_url),
            ("OWNER_PASSWORD", settings.owner_password),
            ("JWT_SIGNING_KEY", settings.jwt_signing_key),
        )
        if not value
    ]
    if missing:
        raise ConfigError("Remote (HTTP) mode requires these environment variables: " + ", ".join(missing))
    if len(settings.owner_password or "") < MIN_OWNER_PASSWORD:
        raise ConfigError(f"OWNER_PASSWORD must be at least {MIN_OWNER_PASSWORD} characters.")
    if len(settings.jwt_signing_key or "") < MIN_SIGNING_KEY:
        raise ConfigError(
            f"JWT_SIGNING_KEY must be at least {MIN_SIGNING_KEY} characters (use `openssl rand -hex 32`)."
        )
    if not (settings.public_base_url or "").startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ConfigError("BASE_URL must use https:// (http is only allowed for localhost).")
    if _env("VERCEL") and not settings.redis_url:
        raise ConfigError(
            "On Vercel, REDIS_URL (or KV_URL) is required: serverless instances share "
            "no memory or disk, so login sessions and the Garmin key must live in Redis."
        )
    return settings
