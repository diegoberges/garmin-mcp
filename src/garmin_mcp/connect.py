"""Client for Garmin Connect's unofficial API, used only to log gym sessions.

The official Personal API is read-only, so writing goes through the private API of
the Garmin Connect app. It needs a session obtained by logging in once with the
Garmin account (``garmin-mcp login``, run locally); the password is never stored.

A session is an access token (about a day) plus a refresh token (30 days, replaced on
every refresh). Each server needs its own session: sharing one between two servers
makes them invalidate each other's refresh token.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx
from key_value.aio.protocols import AsyncKeyValue

from .garmin import TIMEOUT, GarminError, jwt_expiry

_LOGGER = logging.getLogger(__name__)

API_URL = "https://connectapi.garmin.com"
TOKEN_URL = "https://diauth.garmin.com/di-oauth2-service/oauth/token"
PROFILE_PATH = "/userprofile-service/socialProfile"
REFRESH_WINDOW_SECONDS = 60 * 60
APP_HEADERS = {
    "User-Agent": "GCM-Android-5.23",
    "X-Garmin-User-Agent": (
        "com.garmin.android.apps.connectmobile/5.23; ; Google/sdk_gphone64_arm64/google; Android/33; Dalvik/2.1.0"
    ),
    "X-Garmin-Client-Platform": "Android",
    "Accept": "application/json",
}
LOGIN_HINT = "Run `garmin-mcp login` again (see the README, 'Grabar sesiones de gimnasio')."


class UnknownOutcomeError(GarminError):
    """The request may or may not have reached Garmin."""


@dataclass(frozen=True)
class Session:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    client_id: str

    @classmethod
    def from_json(cls, text: str) -> Session:
        try:
            data = json.loads(text)
            values = [data[name] for name in ("access_token", "refresh_token", "client_id")]
        except (ValueError, KeyError, TypeError) as exc:
            raise GarminError("That is not a valid Garmin session.") from exc
        if not all(isinstance(v, str) and v for v in values):
            raise GarminError("That is not a valid Garmin session.")
        return cls(*values)

    def to_json(self) -> str:
        return json.dumps(asdict(self))


class SessionStore(Protocol):
    async def load(self) -> Session | None: ...
    async def save(self, session: Session) -> None: ...


class FileSessionStore:
    """Local mode: a file only the user can read."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def load(self) -> Session | None:
        try:
            return Session.from_json(self._path.read_text())
        except FileNotFoundError:
            return None

    async def save(self, session: Session) -> None:
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # mkstemp creates the file as 0600; replacing is atomic.
        fd, tmp = tempfile.mkstemp(dir=self._path.parent)
        try:
            with os.fdopen(fd, "w") as file:
                file.write(session.to_json())
            os.replace(tmp, self._path)
        except BaseException:
            os.unlink(tmp)
            raise


class KeyValueSessionStore:
    """Remote mode: the encrypted key-value store."""

    COLLECTION = "garmin-connect-session"

    def __init__(self, store: AsyncKeyValue) -> None:
        self._store = store

    async def load(self) -> Session | None:
        data = await self._store.get("current", collection=self.COLLECTION)
        return Session(**data) if data else None

    async def save(self, session: Session) -> None:
        await self._store.put("current", asdict(session), collection=self.COLLECTION)


class ConnectClient:
    def __init__(
        self,
        sessions: SessionStore,
        *,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._sessions = sessions
        self._http = http
        self._clock = clock
        self._lock = asyncio.Lock()

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
        return self._http

    async def configured(self) -> bool:
        return await self._sessions.load() is not None

    async def set_session(self, session: Session) -> None:
        """Check a new session against Garmin and store it."""
        resp = await self._send("GET", PROFILE_PATH, session, None)
        if not resp.is_success:
            raise GarminError(f"Garmin rejected the session (HTTP {resp.status_code}).")
        await self._sessions.save(session)

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        session = await self._session()
        resp = await self._send(method, path, session, body)
        if resp.status_code == 401:
            session = await self._session(rejected=session)
            resp = await self._send(method, path, session, body)
        if not resp.is_success:
            raise GarminError(_describe_error(resp))
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError as exc:
            raise UnknownOutcomeError(f"Garmin Connect returned a non-JSON response for {path}.") from exc

    async def _send(self, method: str, path: str, session: Session, body: Any) -> httpx.Response:
        try:
            return await self._client().request(
                method,
                API_URL + path,
                json=body,
                headers={**APP_HEADERS, "Authorization": f"Bearer {session.access_token}"},
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise GarminError(f"Could not reach Garmin Connect ({type(exc).__name__}).") from exc
        except httpx.HTTPError as exc:
            raise UnknownOutcomeError(f"The connection to Garmin Connect failed ({type(exc).__name__}).") from exc

    async def _session(self, rejected: Session | None = None) -> Session:
        async with self._lock:
            session = await self._sessions.load()
            if session is None:
                raise GarminError(f"Logging gym sessions needs a Garmin login. {LOGIN_HINT}")
            now = self._clock()
            expiring = jwt_expiry(session.access_token, now) - now < REFRESH_WINDOW_SECONDS
            # If the stored session is not the rejected one, someone already refreshed it.
            if not expiring and (rejected is None or session != rejected):
                return session
            return await self._refresh(session)

    async def _refresh(self, session: Session) -> Session:
        basic = base64.b64encode(f"{session.client_id}:".encode()).decode()
        try:
            resp = await self._client().post(
                TOKEN_URL,
                headers={**APP_HEADERS, "Authorization": f"Basic {basic}"},
                data={
                    "grant_type": "refresh_token",
                    "client_id": session.client_id,
                    "refresh_token": session.refresh_token,
                },
            )
        except httpx.HTTPError as exc:
            raise GarminError(f"Could not renew the Garmin session ({type(exc).__name__}).") from exc
        if not resp.is_success:
            # Another serverless instance may have used this refresh token first.
            current = await self._sessions.load()
            if current is not None and current != session:
                return current
            if resp.status_code in (400, 401):
                raise GarminError(f"The Garmin session has expired. {LOGIN_HINT}")
            raise GarminError(f"Could not renew the Garmin session (HTTP {resp.status_code}). Try again later.")
        try:
            data = resp.json()
            renewed = Session(data["access_token"], data.get("refresh_token") or session.refresh_token, session.client_id)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise GarminError("Garmin returned an unexpected response when renewing the session.") from exc
        await self._sessions.save(renewed)
        _LOGGER.info("Renewed the Garmin Connect session")
        return renewed


def _describe_error(resp: httpx.Response) -> str:
    if resp.status_code == 401:
        return f"Garmin rejected the session. {LOGIN_HINT}"
    if resp.status_code == 403:
        return "Garmin Connect refused the request (HTTP 403). It may be blocking this server."
    if resp.status_code == 412:
        return "Garmin needs your upload consent first: accept it in Garmin Connect (HTTP 412)."
    if resp.status_code == 429:
        return "Garmin rate limit reached (HTTP 429). Wait before trying again."
    try:
        detail = str(resp.json().get("message") or "")[:300]
    except (ValueError, AttributeError):
        detail = ""
    return f"Garmin Connect error: HTTP {resp.status_code}. {detail}".strip()
