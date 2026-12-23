"""Built-in single-owner OAuth server.

Claude and ChatGPT connect through standard MCP OAuth (dynamic client
registration + authorization code with PKCE). Instead of delegating to GitHub,
the authorization step shows our own page where the owner:

- types OWNER_PASSWORD (set at deploy time), and
- optionally pastes the Garmin Personal API key, which is validated against
  Garmin and stored encrypted, so it can be rotated without redeploying, and
- optionally pastes a Garmin Connect session (`garmin-mcp login --remote`), which
  is what allows logging gym sessions.

Security properties:
- Clients may only redirect to allowed hosts (claude.ai, claude.com, chatgpt.com, localhost):
  a client registered by an attacker cannot receive the authorization code.
- Failed password attempts are rate limited per IP and globally.
- Codes and tokens are random, single-use (codes, refresh tokens) and stored
  under their SHA-256 hash, inside the encrypted store.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from key_value.aio.protocols import AsyncKeyValue
from mcp.server.auth.provider import (
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from fastmcp.server.auth.auth import AccessToken, ClientRegistrationOptions, OAuthProvider, RevocationOptions

from .connect import ConnectClient, Session
from .garmin import GarminError
from .store import GarminKeySource

_LOGGER = logging.getLogger(__name__)

SCOPE = "garmin"
PENDING_TTL = 10 * 60
CODE_TTL = 5 * 60
ACCESS_TTL = 60 * 60
REFRESH_TTL = 30 * 24 * 60 * 60
FAIL_WINDOW = 15 * 60
MAX_FAILS_PER_IP = 5
MAX_FAILS_GLOBAL = 20
MAX_GARMIN_KEY_LENGTH = 2048
MAX_SESSION_LENGTH = 16384

C_CLIENTS, C_PENDING, C_CODES, C_ACCESS, C_REFRESH, C_FAILS = (
    "oauth-clients",
    "oauth-pending",
    "oauth-codes",
    "oauth-access",
    "oauth-refresh",
    "login-failures",
)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class OwnerAuthProvider(OAuthProvider):
    def __init__(
        self,
        *,
        base_url: str,
        owner_password: str,
        store: AsyncKeyValue,
        key_source: GarminKeySource,
        validate_garmin_key: Callable[[str], Awaitable[Any]],
        connect: ConnectClient,
        allowed_redirect_hosts: tuple[str, ...],
        trust_forwarded_for: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(
            base_url=base_url,
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=True),
        )
        self._password_digest = hashlib.sha256(owner_password.encode()).digest()
        self._store = store
        self._keys = key_source
        self._validate_garmin_key = validate_garmin_key
        self._connect = connect
        self._allowed_hosts = {h.lower() for h in allowed_redirect_hosts}
        self._trust_forwarded_for = trust_forwarded_for
        self._clock = clock

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={str(self.base_url)!r})"

    # -- client registration ---------------------------------------------------
    def _redirect_allowed(self, uri: str) -> bool:
        parsed = urlparse(uri)
        host = (parsed.hostname or "").lower()
        if host not in self._allowed_hosts:
            return False
        local = host in ("localhost", "127.0.0.1")
        return parsed.scheme == "https" or (local and parsed.scheme == "http")

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = await self._store.get(client_id, collection=C_CLIENTS)
        return OAuthClientInformationFull.model_validate(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in (client_info.redirect_uris or [])]
        bad = [u for u in uris if not self._redirect_allowed(u)]
        if not uris or bad:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="Redirect URIs must be on: " + ", ".join(sorted(self._allowed_hosts)),
            )
        if client_info.client_id is None:
            raise RegistrationError(error="invalid_client_metadata", error_description="client_id missing")
        await self._store.put(
            client_info.client_id, client_info.model_dump(mode="json", exclude_none=True), collection=C_CLIENTS
        )

    # -- authorization: park the request and send the owner to /login -----------
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self._redirect_allowed(str(params.redirect_uri)):
            raise AuthorizeError(error="invalid_request", error_description="redirect_uri not allowed")
        txn = secrets.token_urlsafe(32)
        await self._store.put(
            _hash(txn),
            {"client_id": client.client_id, "client_name": client.client_name, "params": params.model_dump(mode="json")},
            collection=C_PENDING,
            ttl=PENDING_TTL,
        )
        return f"{str(self.base_url).rstrip('/')}/login?txn={txn}"

    def get_routes(self, mcp_path: str | None = None) -> list[Route]:
        routes = super().get_routes(mcp_path)
        routes.append(Route("/login", self._login, methods=["GET", "POST"]))
        return routes

    async def _login(self, request: Request) -> Response:
        if request.method == "GET":
            txn = request.query_params.get("txn", "")
            pending = await self._load_pending(txn)
            if pending is None:
                return _message_page("This login link expired. Go back to your AI app and connect again.", 400)
            return await self._form(txn, pending)

        form = await request.form()
        txn = str(form.get("txn", ""))
        pending = await self._load_pending(txn)
        if pending is None:
            return _message_page("This login link expired. Go back to your AI app and connect again.", 400)

        ip = self._client_ip(request)
        if await self._locked(ip):
            return await self._form(txn, pending, "Too many failed attempts. Wait 15 minutes.", 429)

        candidate = hashlib.sha256(str(form.get("password", "")).encode()).digest()
        if not hmac.compare_digest(candidate, self._password_digest):
            await self._record_failure(ip)
            _LOGGER.warning("Failed owner login attempt")
            return await self._form(txn, pending, "Wrong password.", 401)
        await self._clear_failures(ip)

        garmin_key = str(form.get("garmin_key", "")).strip()
        if len(garmin_key) > MAX_GARMIN_KEY_LENGTH:
            return await self._form(txn, pending, "That Garmin key is too long.", 400)
        if garmin_key:
            try:
                await self._validate_garmin_key(garmin_key)
            except GarminError:
                return await self._form(txn, pending, "Garmin rejected that key. Check it and try again.", 400)
            await self._keys.set(garmin_key)
            _LOGGER.info("Garmin Personal API key updated from the login page")
        elif not await self._keys.get():
            return await self._form(txn, pending, "Paste your Garmin Personal API key to finish.", 400)

        session = str(form.get("garmin_session", "")).strip()
        if len(session) > MAX_SESSION_LENGTH:
            return await self._form(txn, pending, "That Garmin session is too long.", 400)
        if session:
            try:
                await self._connect.set_session(Session.from_json(session))
            except GarminError as exc:
                return await self._form(txn, pending, f"The gym session login was not saved: {exc}", 400)
            _LOGGER.info("Garmin Connect session updated from the login page")

        await self._store.delete(_hash(txn), collection=C_PENDING)
        params = AuthorizationParams.model_validate(pending["params"])
        code = secrets.token_urlsafe(32)
        auth_code = AuthorizationCode(
            code=code,
            client_id=pending["client_id"],
            scopes=[SCOPE],
            expires_at=self._clock() + CODE_TTL,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self._resource(),
            subject="owner",
        )
        await self._store.put(_hash(code), auth_code.model_dump(mode="json"), collection=C_CODES, ttl=CODE_TTL)
        return RedirectResponse(
            construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
            status_code=303,
            headers=_SECURITY_HEADERS,
        )

    async def _load_pending(self, txn: str) -> dict[str, Any] | None:
        if not txn or len(txn) > 128:
            return None
        return await self._store.get(_hash(txn), collection=C_PENDING)

    async def _form(self, txn: str, pending: dict[str, Any], error: str = "", status: int = 200) -> Response:
        params = pending["params"]
        redirect = urlparse(params["redirect_uri"])
        has_key = bool(await self._keys.get())
        key_hint = (
            "A key is already configured. Leave this empty to keep it, or paste a new one to replace it."
            if has_key
            else "Required the first time. Create it at connect.garmin.com → Settings → Personal API Key."
        )
        session_hint = (
            "Gym logging is already set up. Leave this empty to keep it."
            if await self._connect.configured()
            else "Only needed to log gym sessions. Get it with: garmin-mcp login --remote"
        )
        e = html.escape
        body = f"""
<h1>Garmin MCP</h1>
<p><b>{e(pending.get("client_name") or "An MCP client")}</b> wants to read your Garmin data and log gym
sessions, and will return to <b>{e(redirect.hostname or "")}</b>.</p>
{f'<p class="err" role="alert">{e(error)}</p>' if error else ""}
<form method="post" action="/login" autocomplete="off">
  <input type="hidden" name="txn" value="{e(txn)}">
  <label>Owner password
    <input type="password" name="password" required autofocus autocomplete="current-password"></label>
  <label>Garmin Personal API key{"" if has_key else " (required)"}
    <input type="password" name="garmin_key" {"" if has_key else "required"} autocomplete="off"
      spellcheck="false" maxlength="{MAX_GARMIN_KEY_LENGTH}"></label>
  <small>{e(key_hint)}</small>
  <label>Garmin Connect session (optional)
    <input type="password" name="garmin_session" autocomplete="off" spellcheck="false"
      maxlength="{MAX_SESSION_LENGTH}"></label>
  <small>{e(session_hint)}</small>
  <button type="submit">Allow</button>
</form>"""
        origin = f"{redirect.scheme}://{redirect.netloc}"
        return _page(body, status, form_action=f"'self' {origin}")

    # -- rate limiting ---------------------------------------------------------
    def _client_ip(self, request: Request) -> str:
        if self._trust_forwarded_for:  # Vercel sets this header itself
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    async def _count(self, key: str) -> int:
        data = await self._store.get(key, collection=C_FAILS)
        return int(data["n"]) if data else 0

    async def _locked(self, ip: str) -> bool:
        return (
            await self._count(f"ip:{_hash(ip)}") >= MAX_FAILS_PER_IP
            or await self._count("global") >= MAX_FAILS_GLOBAL
        )

    async def _record_failure(self, ip: str) -> None:
        for key in (f"ip:{_hash(ip)}", "global"):
            await self._store.put(key, {"n": await self._count(key) + 1}, collection=C_FAILS, ttl=FAIL_WINDOW)

    async def _clear_failures(self, ip: str) -> None:
        await self._store.delete(f"ip:{_hash(ip)}", collection=C_FAILS)

    # -- codes and tokens ------------------------------------------------------
    def _resource(self) -> str | None:
        return str(self._resource_url) if self._resource_url else None

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        data = await self._store.get(_hash(authorization_code), collection=C_CODES)
        if not data or data.get("client_id") != client.client_id:
            return None
        code = AuthorizationCode.model_validate(data)
        return code if code.expires_at > self._clock() else None

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if not await self._store.delete(_hash(authorization_code.code), collection=C_CODES):
            raise TokenError(error="invalid_grant", error_description="Authorization code already used")
        return await self._issue(client.client_id or "", authorization_code.scopes)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        data = await self._store.get(_hash(refresh_token), collection=C_REFRESH)
        if not data or data.get("client_id") != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=data["expires_at"],
            resource=data.get("resource"),
            subject="owner",
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        if not set(scopes) <= set(refresh_token.scopes):
            raise TokenError(error="invalid_scope", error_description="Scope exceeds the original grant")
        data = await self._store.get(_hash(refresh_token.token), collection=C_REFRESH)
        # Rotation: each refresh token works once.
        if not data or not await self._store.delete(_hash(refresh_token.token), collection=C_REFRESH):
            raise TokenError(error="invalid_grant", error_description="Refresh token already used")
        await self._store.delete(data["access_hash"], collection=C_ACCESS)
        return await self._issue(refresh_token.client_id, scopes or refresh_token.scopes)

    async def _issue(self, client_id: str, scopes: list[str]) -> OAuthToken:
        now = int(self._clock())
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        common = {"client_id": client_id, "scopes": scopes, "resource": self._resource()}
        await self._store.put(
            _hash(access),
            {**common, "expires_at": now + ACCESS_TTL, "refresh_hash": _hash(refresh)},
            collection=C_ACCESS,
            ttl=ACCESS_TTL,
        )
        await self._store.put(
            _hash(refresh),
            {**common, "expires_at": now + REFRESH_TTL, "access_hash": _hash(access)},
            collection=C_REFRESH,
            ttl=REFRESH_TTL,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    async def load_access_token(self, token: str) -> AccessToken | None:  # type: ignore[override]
        data = await self._store.get(_hash(token), collection=C_ACCESS)
        if not data or data["expires_at"] < self._clock():
            return None
        return AccessToken(
            token=token,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=data["expires_at"],
            resource=data.get("resource"),
            subject="owner",
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:  # type: ignore[override]
        if isinstance(token, RefreshToken):
            data = await self._store.get(_hash(token.token), collection=C_REFRESH)
            await self._store.delete(_hash(token.token), collection=C_REFRESH)
            if data:
                await self._store.delete(data["access_hash"], collection=C_ACCESS)
        else:
            data = await self._store.get(_hash(token.token), collection=C_ACCESS)
            await self._store.delete(_hash(token.token), collection=C_ACCESS)
            if data:
                await self._store.delete(data["refresh_hash"], collection=C_REFRESH)


# -- HTML ---------------------------------------------------------------------
_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}

_STYLE = """
:root { color-scheme: light dark; --bg:#f6f7f9; --card:#fff; --fg:#16181d; --muted:#5d6470; --accent:#0b6bcb; --err:#b42318; }
@media (prefers-color-scheme: dark) { :root { --bg:#101215; --card:#1a1d22; --fg:#e9ecf1; --muted:#a3abb8; --accent:#5aa7ff; --err:#ff8a80; } }
* { box-sizing: border-box; }
body { margin:0; min-height:100vh; display:grid; place-items:center; padding:16px; background:var(--bg); color:var(--fg);
       font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { width:100%; max-width:420px; background:var(--card); border-radius:14px; padding:24px; box-shadow:0 1px 3px rgb(0 0 0/.12); }
h1 { font-size:1.3rem; margin:0 0 8px; }
p { margin:0 0 16px; color:var(--muted); } p b { color:var(--fg); }
form { display:grid; gap:14px; }
label { display:grid; gap:6px; font-weight:600; font-size:.95rem; }
input { font:inherit; padding:10px 12px; border-radius:8px; border:1px solid color-mix(in srgb, var(--fg) 25%, transparent);
        background:transparent; color:inherit; width:100%; }
small { color:var(--muted); margin-top:-6px; }
button { font:inherit; font-weight:600; padding:11px; border:0; border-radius:8px; background:var(--accent); color:#fff; cursor:pointer; }
.err { color:var(--err); font-weight:600; }
"""


def _page(body: str, status: int, *, form_action: str = "'none'") -> HTMLResponse:
    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
        f"frame-ancestors 'none'; form-action {form_action}"
    )
    doc = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>Garmin MCP login</title><style>{_STYLE}</style></head><body><main>{body}</main></body></html>"
    )
    return HTMLResponse(doc, status_code=status, headers={**_SECURITY_HEADERS, "Content-Security-Policy": csp})


def _message_page(message: str, status: int) -> HTMLResponse:
    return _page(f"<h1>Garmin MCP</h1><p>{html.escape(message)}</p>", status)
