"""ASGI app for serverless hosts (Vercel) and any ASGI server.

FastMCP's HTTP app needs its lifespan to run (it starts the streamable-HTTP
session manager). Some serverless runtimes never send ASGI lifespan events, so
``LazyLifespan`` starts it on the first request when the host did not.
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from typing import Any

from .config import load_settings
from .server import build_server


class LazyLifespan:
    def __init__(self, app: Any) -> None:
        self.app = app
        self._started = False
        self._lock = asyncio.Lock()
        self._stack: AsyncExitStack | None = None

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            async def tracking_send(message: dict) -> None:
                if message.get("type") == "lifespan.startup.complete":
                    self._started = True
                await send(message)

            await self.app(scope, receive, tracking_send)
            return
        if not self._started:
            async with self._lock:
                if not self._started:
                    self._stack = AsyncExitStack()
                    await self._stack.enter_async_context(self.app.router.lifespan_context(self.app))
                    self._started = True
        await self.app(scope, receive, send)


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
