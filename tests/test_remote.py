"""The HTTP app must refuse unauthenticated access and expose OAuth discovery."""

import httpx
import pytest

from garmin_mcp.asgi import create_app
from garmin_mcp.config import ConfigError, load_settings


@pytest.fixture
def remote_env(monkeypatch, tmp_path):
    monkeypatch.setenv("BASE_URL", "https://garmin.example.com")
    monkeypatch.setenv("GITHUB_CLIENT_ID", "id")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "secret")
    monkeypatch.setenv("ALLOWED_GITHUB_USERS", "SomeUser")
    monkeypatch.setenv("JWT_SIGNING_KEY", "x" * 32)
    # Keep FastMCP's default encrypted file store out of the real home dir.
    import fastmcp

    monkeypatch.setattr(fastmcp.settings, "home", tmp_path)


def test_remote_mode_requires_auth_settings():
    with pytest.raises(ConfigError, match="BASE_URL"):
        load_settings(require_auth_config=True)


def test_vercel_requires_redis(remote_env, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(ConfigError, match="REDIS_URL"):
        load_settings(require_auth_config=True)


def test_short_signing_key_rejected(remote_env, monkeypatch):
    monkeypatch.setenv("JWT_SIGNING_KEY", "short")
    with pytest.raises(ConfigError, match="32"):
        load_settings(require_auth_config=True)


def test_allowlist_is_normalised(remote_env):
    assert load_settings(require_auth_config=True).allowed_github_users == frozenset({"someuser"})


async def test_mcp_endpoint_rejects_missing_token_and_advertises_oauth(remote_env):
    app = create_app()  # no lifespan events sent: exercises LazyLifespan
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://garmin.example.com") as client:
        resp = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert resp.status_code == 401
        assert "resource_metadata" in resp.headers.get("www-authenticate", "")

        meta = await client.get("/.well-known/oauth-authorization-server")
        assert meta.status_code == 200
        assert meta.json()["authorization_endpoint"].startswith("https://garmin.example.com")


class _Token:
    def __init__(self, login):
        self.claims = {"login": login}


@pytest.mark.parametrize("login, allowed", [("SomeUser", True), ("someuser", True), ("intruder", False), (None, False)])
async def test_allowlist_middleware(monkeypatch, login, allowed):
    from fastmcp.exceptions import AuthorizationError

    from garmin_mcp import server

    monkeypatch.setattr(server, "get_access_token", lambda: _Token(login) if login else None)
    mw = server.GitHubAllowlistMiddleware(frozenset({"someuser"}))

    async def call_next(ctx):
        return "ok"

    if allowed:
        assert await mw.on_request(None, call_next) == "ok"
    else:
        with pytest.raises(AuthorizationError):
            await mw.on_request(None, call_next)
