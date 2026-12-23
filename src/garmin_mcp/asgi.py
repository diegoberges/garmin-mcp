"""ASGI app for serverless hosts (Vercel) and any ASGI server.

FastMCP's HTTP app needs its lifespan to run (it starts the streamable-HTTP
session manager). Some serverless runtimes never send ASGI lifespan events, so
``LazyLifespan`` starts it on the first request when the host did not.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from .config import load_settings
from .server import build_server


class LazyLifespan:
    """Run the app's lifespan in a dedicated task if the host never sends lifespan events.

    The lifespan is entered *and exited* inside that one task, which anyio requires
    (entering it inside a request and exiting it elsewhere raises at shutdown).
    """

    def __init__(self, app: Any) -> None:
        self.app = app
        self._ready: asyncio.Event | None = None
        self._failed: BaseException | None = None
        self._task: asyncio.Task[None] | None = None
        self._host_managed = False

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            self._host_managed = True
            await self.app(scope, receive, send)
            return
        if not self._host_managed:
            await self._ensure_started()
        await self.app(scope, receive, send)

    async def _ensure_started(self) -> None:
        if self._ready is None:
            self._ready = asyncio.Event()
            self._task = asyncio.get_running_loop().create_task(self._run(), name="mcp-lifespan")
        await self._ready.wait()
        if self._failed is not None:
            raise RuntimeError("MCP app failed to start") from self._failed

    async def _run(self) -> None:
        assert self._ready is not None
        try:
            async with self.app.router.lifespan_context(self.app):
                self._ready.set()
                await asyncio.Event().wait()  # until the event loop shuts down
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # surface startup errors to the waiting request
            self._failed = exc
            self._ready.set()

    async def aclose(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


def create_app() -> LazyLifespan:
    settings = load_settings(require_auth_config=True)
    mcp = build_server(settings)
    # Stateless + JSON responses: every request is self-contained, which is what a
    # serverless function can guarantee.
    return LazyLifespan(mcp.http_app(path="/mcp", stateless_http=True, json_response=True))


def __getattr__(name: str) -> object:
    # `app` is built on first access (Vercel imports `garmin_mcp.asgi:app`), so that
    # importing this module in tests does not require production configuration.
    if name == "app":
        globals()["app"] = application = create_app()
        return application
    raise AttributeError(name)
