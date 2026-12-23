"""End-to-end tests of the remote app: owner login, OAuth flow and the protected MCP endpoint."""

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from key_value.aio.stores.memory import MemoryStore

from garmin_mcp.asgi import LazyLifespan
from garmin_mcp.config import ConfigError, load_settings
from garmin_mcp.connect import Session
from garmin_mcp.garmin import TOKEN_PATH
from garmin_mcp.owner_auth import MAX_FAILS_PER_IP
from garmin_mcp.server import build_server

from .conftest import fake_jwt, token_calls

BASE_URL = "https://garmin.example.com"
PASSWORD = "correct horse battery"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
CHATGPT_REDIRECT = "https://chatgpt.com/connector/oauth/abc123"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def remote_env(monkeypatch):
    monkeypatch.setenv("BASE_URL", BASE_URL)
    monkeypatch.setenv("OWNER_PASSWORD", PASSWORD)
    monkeypatch.setenv("JWT_SIGNING_KEY", "x" * 32)
    monkeypatch.delenv("GARMIN_PERSONAL_API_KEY")  # the key comes from the login page


@pytest.fixture
async def client(remote_env):
    mcp = build_server(load_settings(require_auth_config=True), store=MemoryStore())
    app = LazyLifespan(mcp.http_app(path="/mcp", stateless_http=True, json_response=True))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as c:
        yield c
    await app.aclose()


# -- configuration -------------------------------------------------------------
def test_remote_mode_requires_owner_settings():
    with pytest.raises(ConfigError, match="BASE_URL.*OWNER_PASSWORD.*JWT_SIGNING_KEY"):
        load_settings(require_auth_config=True)


@pytest.mark.parametrize(
    "name, value, match",
    [
        ("OWNER_PASSWORD", "short", "OWNER_PASSWORD"),
        ("JWT_SIGNING_KEY", "short", "32"),
        ("BASE_URL", "http://example.com", "https"),
    ],
)
def test_weak_settings_rejected(remote_env, monkeypatch, name, value, match):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=match):
        load_settings(require_auth_config=True)


def test_vercel_requires_redis(remote_env, monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    with pytest.raises(ConfigError, match="REDIS_URL"):
        load_settings(require_auth_config=True)


def test_garmin_key_optional_in_remote_mode(remote_env):
    assert load_settings(require_auth_config=True).garmin_api_key is None


# -- helpers -------------------------------------------------------------------
def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


async def register(client, redirect=REDIRECT, name="Claude"):
    return await client.post(
        "/register",
        json={
            "redirect_uris": [redirect],
            "client_name": name,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )


async def start_login(client, name="Claude", redirect=REDIRECT):
    reg = await register(client, redirect, name)
    assert reg.status_code == 201, reg.text
    client_id = reg.json()["client_id"]
    verifier, challenge = pkce()
    resp = await client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "st4te",
        },
    )
    assert resp.status_code in (302, 307), resp.text
    login_url = resp.headers["location"]
    assert login_url.startswith(f"{BASE_URL}/login?txn=")
    txn = parse_qs(urlparse(login_url).query)["txn"][0]
    return client_id, verifier, txn


async def submit(client, txn, password=PASSWORD, garmin_key=""):
    return await client.post("/login", data={"txn": txn, "password": password, "garmin_key": garmin_key})


async def exchange(client, client_id, verifier, code, redirect=REDIRECT):
    return await client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "code_verifier": verifier,
            "redirect_uri": redirect,
        },
    )


async def refresh(client, client_id, token):
    return await client.post(
        "/token", data={"grant_type": "refresh_token", "refresh_token": token, "client_id": client_id}
    )


def assert_grant_refused(resp):
    assert resp.status_code in (400, 401) and resp.json()["error"] == "invalid_grant", resp.text


async def list_tools(client, token):
    return await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
    )


# -- the full flow ---------------------------------------------------------------
@pytest.mark.parametrize("redirect", [REDIRECT, CHATGPT_REDIRECT])
async def test_full_flow_login_key_token_refresh(client, mocked, redirect):
    unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=MCP_HEADERS)
    assert unauth.status_code == 401
    assert "resource_metadata" in unauth.headers.get("www-authenticate", "")

    client_id, verifier, txn = await start_login(client, redirect=redirect)

    page = await client.get("/login", params={"txn": txn})
    assert page.status_code == 200 and urlparse(redirect).hostname in page.text and "(required)" in page.text
    csp = page.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and f"https://{urlparse(redirect).hostname}" in csp

    assert (await submit(client, txn, password="wrong password!")).status_code == 401
    # No key stored and none submitted: the login cannot finish.
    assert (await submit(client, txn)).status_code == 400

    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    done = await submit(client, txn, garmin_key="the-garmin-key")
    assert done.status_code == 303
    target = urlparse(done.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == redirect
    query = parse_qs(target.query)
    assert query["state"] == ["st4te"]
    code = query["code"][0]
    assert token_calls(mocked)[0].request.headers["Authorization"] == "ApiKey the-garmin-key"

    assert (await submit(client, txn)).status_code == 400  # the login link is single-use

    assert_grant_refused(await exchange(client, client_id, "w" * 50, code, redirect))  # PKCE enforced
    tokens = (await exchange(client, client_id, verifier, code, redirect)).json()
    assert tokens["token_type"].lower() == "bearer"
    assert_grant_refused(await exchange(client, client_id, verifier, code, redirect))  # code is single-use

    ok = await list_tools(client, tokens["access_token"])
    assert ok.status_code == 200 and "get_daily_summary" in ok.text

    # Refresh rotates both tokens; the old ones stop working.
    refreshed = await refresh(client, client_id, tokens["refresh_token"])
    assert refreshed.status_code == 200, refreshed.text
    new = refreshed.json()
    assert (await list_tools(client, new["access_token"])).status_code == 200
    assert (await list_tools(client, tokens["access_token"])).status_code == 401
    assert_grant_refused(await refresh(client, client_id, tokens["refresh_token"]))


async def test_second_login_keeps_existing_key(client, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    _, _, txn = await start_login(client)
    assert (await submit(client, txn, garmin_key="the-garmin-key")).status_code == 303

    _, _, txn2 = await start_login(client)
    page = await client.get("/login", params={"txn": txn2})
    assert "already configured" in page.text
    assert (await submit(client, txn2)).status_code == 303
    assert len(token_calls(mocked)) == 1  # the stored key was kept, not re-validated


async def test_rejected_garmin_key_is_not_stored(client, mocked):
    mocked.post(TOKEN_PATH).respond(401)
    _, _, txn = await start_login(client)
    resp = await submit(client, txn, garmin_key="bad-key")
    assert resp.status_code == 400 and "rejected" in resp.text
    assert (await submit(client, txn)).status_code == 400  # still no key stored


async def test_password_attempts_are_rate_limited(client):
    _, _, txn = await start_login(client)
    for _ in range(MAX_FAILS_PER_IP):
        assert (await submit(client, txn, password="nope nope nope")).status_code == 401
    assert (await submit(client, txn)).status_code == 429  # even the right password, while locked


@pytest.mark.parametrize(
    "redirect", ["https://evil.example.com/cb", "http://claude.ai/cb", "https://claude.ai.evil.com/cb",
                 "https://chatgpt.com.evil.com/cb"]
)
async def test_untrusted_redirects_cannot_register(client, redirect):
    resp = await register(client, redirect)
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_redirect_uri"


async def test_unknown_login_link(client):
    resp = await client.get("/login", params={"txn": "nope"})
    assert resp.status_code == 400 and "expired" in resp.text


async def test_client_name_is_escaped(client):
    _, _, txn = await start_login(client, name="<script>alert(1)</script>")
    page = await client.get("/login", params={"txn": txn})
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]


async def test_gym_session_is_checked_and_stored_from_the_login_page(client, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    profile = mocked.get("https://connectapi.garmin.com/userprofile-service/socialProfile")
    session = Session(fake_jwt(), "refresh", "CLIENT").to_json()

    async def login(txn, text):
        return await client.post(
            "/login", data={"txn": txn, "password": PASSWORD, "garmin_key": "k", "garmin_session": text}
        )

    _, _, txn = await start_login(client)
    assert (await login(txn, "not json")).status_code == 400
    profile.respond(403)
    assert (await login(txn, session)).status_code == 400
    profile.respond(json={})
    assert (await login(txn, session)).status_code == 303

    _, _, txn2 = await start_login(client)
    page = await client.get("/login", params={"txn": txn2})
    assert "Gym logging is already set up" in page.text and "refresh" not in page.text
