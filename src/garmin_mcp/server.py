"""Build the FastMCP server (local stdio, or remote HTTP behind the owner login)."""

from __future__ import annotations

import os

from fastmcp import FastMCP
from key_value.aio.protocols import AsyncKeyValue

from .config import Settings, session_file
from .connect import ConnectClient, FileSessionStore, KeyValueSessionStore
from .garmin import GarminService, MemoryTokenCache, StoreTokenCache, TokenCache, TwoLevelTokenCache
from .gym import register_gym_tools
from .owner_auth import OwnerAuthProvider
from .store import GarminKeySource, build_store
from .tools import register_tools

INSTRUCTIONS = """\
Access to the user's own Garmin Connect data. Reading uses Garmin's official Personal API.
Gym sessions can also be logged: search_exercises, then log_gym_session, or set_gym_sets if the
watch already recorded the activity. Never invent reps, weights, dates or times.
Dates are YYYY-MM-DD in the user's local calendar; 'today', 'yesterday' and '-N' (N days ago) also work.
Start with get_daily_summary for general questions about a day or week, get_sleep / get_hrv /
get_body_battery for recovery, and list_activities -> get_activity for workouts.
Long intraday series are downsampled unless raw=true.
"""


def build_server(
    settings: Settings,
    *,
    service: GarminService | None = None,
    store: AsyncKeyValue | None = None,
) -> FastMCP:
    remote = settings.remote_auth_enabled
    if remote and store is None:
        store = build_store(settings)

    key_source = GarminKeySource(store if remote else None, settings.garmin_api_key)
    if service is None:
        cache: TokenCache = (
            TwoLevelTokenCache(StoreTokenCache(store)) if remote and store is not None else MemoryTokenCache()
        )
        service = GarminService(key_source, cache=cache)

    connect = ConnectClient(
        KeyValueSessionStore(store) if remote and store is not None else FileSessionStore(session_file())
    )

    auth = None
    if remote:
        assert store is not None and settings.public_base_url and settings.owner_password
        auth = OwnerAuthProvider(
            base_url=settings.public_base_url,
            owner_password=settings.owner_password,
            store=store,
            key_source=key_source,
            validate_garmin_key=service.exchange_key,
            connect=connect,
            allowed_redirect_hosts=settings.allowed_redirect_hosts,
            # Vercel's edge overwrites X-Forwarded-For, so it is trustworthy there only.
            trust_forwarded_for=bool(os.environ.get("VERCEL")),
        )

    mcp = FastMCP(name="Garmin Connect", instructions=INSTRUCTIONS, auth=auth)
    register_tools(mcp, service)
    register_gym_tools(mcp, connect)
    return mcp
