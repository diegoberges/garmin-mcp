"""MCP tools exposing the Garmin Connect Personal API (read-only)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import date
from functools import partial
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from .dates import chunk_range, parse_date, parse_range
from .garmin import GarminService
from .shaping import compact, merge_chunks

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}

# Max days per request for each range endpoint. Longer ranges are split into
# several requests. Values are conservative (Garmin does not document them).
CHUNK_DAYS = {
    "daily_summaries": 28,
    "sleep": 28,
    "body_battery": 28,
    "hrv": 28,
    "stress": 7,
    "steps": 7,
    "hydration": 7,
    "weight": 90,
    "vo2max": 90,
    "wellness_activities": 28,
}

StartDate = Annotated[
    str | None,
    Field(description="First day (YYYY-MM-DD, 'today', 'yesterday' or '-N' for N days ago). Default: 6 days before end_date."),
]
EndDate = Annotated[
    str | None,
    Field(description="Last day, inclusive (YYYY-MM-DD, 'today', 'yesterday' or '-N'). Default: today."),
]
OneDate = Annotated[
    str | None,
    Field(description="Day (YYYY-MM-DD, 'today', 'yesterday' or '-N'). Default: today."),
]
Raw = Annotated[
    bool,
    Field(description="Return the full Garmin response without downsampling long series."),
]

_SAFE_PATH = re.compile(r"^/[A-Za-z0-9_\-./]*$")
_BLOCKED_PREFIXES = ("/personalapitoken-service", "/download-service")


def register_tools(mcp: FastMCP, service: GarminService) -> None:
    async def run(op: Callable[[], Awaitable[Any]]) -> Any:
        return await op()

    def get(path: str, params: dict[str, Any] | None = None) -> Callable[[], Awaitable[Any]]:
        return partial(service.get, path, params)

    def ranged(
        kind: str,
        start: date,
        end: date,
        build: Callable[[str, str], tuple[str, dict[str, Any] | None]],
    ) -> Callable[[], Awaitable[Any]]:
        async def fetch() -> Any:
            results = []
            for s, e in chunk_range(start, end, CHUNK_DAYS[kind]):
                path, params = build(s.isoformat(), e.isoformat())
                results.append((s.isoformat(), e.isoformat(), await service.get(path, params)))
            return merge_chunks(results)

        return fetch

    def envelope(data: Any, raw: bool, **meta: Any) -> dict[str, Any]:
        return {**meta, "data": data if raw else compact(data)}

    # -- profile ----------------------------------------------------------
    @mcp.tool(annotations=READ_ONLY)
    async def get_profile() -> dict[str, Any]:
        """User profile settings (units, birthdate, gender, weight/height, etc.) and heart-rate zones."""
        settings = await run(get("/userprofile-service/userprofile/settings"))
        zones = await run(get("/biometric-service/heartRateZones/v2"))
        return {"profile": compact(settings), "heartRateZones": compact(zones)}

    # -- daily wellness ---------------------------------------------------
    @mcp.tool(annotations=READ_ONLY)
    async def get_daily_summary(start_date: StartDate = None, end_date: EndDate = None, raw: Raw = False) -> dict[str, Any]:
        """Daily summaries per day: steps, calories, distance, intensity minutes, floors,
        resting/min/max heart rate, stress, Body Battery, etc. Best starting point for 'how was my day/week'."""
        s, e = parse_range(start_date, end_date)
        data = await run(ranged("daily_summaries", s, e, lambda a, b: (
            "/usersummary-service/v2/dailysummaries", {"startDate": a, "endDate": b})))
        return envelope(data, raw, startDate=str(s), endDate=str(e))

    @mcp.tool(annotations=READ_ONLY)
    async def get_sleep(
        date: OneDate = None,
        start_date: StartDate = None,
        end_date: EndDate = None,
        raw: Raw = False,
    ) -> dict[str, Any]:
        """Sleep data. With `date` (or no arguments) returns the detailed night (stages, score,
        SpO2/respiration, HRV during sleep). With start_date/end_date returns per-night summaries."""
        if start_date or end_date:
            s, e = parse_range(start_date, end_date)
            data = await run(ranged("sleep", s, e, lambda a, b: (
                "/sleep-service/sleep/dailySleepSummariesByDate", {"startDate": a, "endDate": b})))
            return envelope(data, raw, startDate=str(s), endDate=str(e))
        d = parse_date(date, default=parse_date("today"))
        data = await run(get("/sleep-service/sleep/dailySleep", {"date": d.isoformat()}))
        return envelope(data, raw, date=str(d))

    @mcp.tool(annotations=READ_ONLY)
    async def get_heart_rate(date: OneDate = None, raw: Raw = False) -> dict[str, Any]:
        """Heart rate for one day: resting/min/max and the intraday series (downsampled unless raw=True)."""
        d = parse_date(date, default=parse_date("today"))
        data = await run(get("/wellness-service/wellness/dailyHeartRate", {"date": d.isoformat()}))
        return envelope(data, raw, date=str(d))

    @mcp.tool(annotations=READ_ONLY)
    async def get_hrv(
        date: OneDate = None,
        start_date: StartDate = None,
        end_date: EndDate = None,
        raw: Raw = False,
    ) -> dict[str, Any]:
        """Heart-rate variability. With `date`: that night's summary and readings.
        With start_date/end_date: daily HRV summaries (weekly average, baseline, status)."""
        if start_date or end_date:
            s, e = parse_range(start_date, end_date)
            data = await run(ranged("hrv", s, e, lambda a, b: (f"/hrv-service/hrv/daily/{a}/{b}", None)))
            return envelope(data, raw, startDate=str(s), endDate=str(e))
        d = parse_date(date, default=parse_date("today"))
        data = await run(get(f"/hrv-service/hrv/{d.isoformat()}"))
        return envelope(data, raw, date=str(d))

    @mcp.tool(annotations=READ_ONLY)
    async def get_body_battery(start_date: StartDate = None, end_date: EndDate = None, raw: Raw = False) -> dict[str, Any]:
        """Body Battery per day (charged/drained, highs/lows and intraday values)."""
        s, e = parse_range(start_date, end_date)
        data = await run(ranged("body_battery", s, e, lambda a, b: (
            "/wellness-service/wellness/bodyBattery/reports/daily", {"startDate": a, "endDate": b})))
        return envelope(data, raw, startDate=str(s), endDate=str(e))

    @mcp.tool(annotations=READ_ONLY)
    async def get_stress(start_date: StartDate = None, end_date: EndDate = None, raw: Raw = False) -> dict[str, Any]:
        """Daily stress statistics (average/max stress level)."""
        s, e = parse_range(start_date, end_date)
        data = await run(ranged("stress", s, e, lambda a, b: (f"/usersummary-service/stats/stress/daily/{a}/{b}", None)))
        return envelope(data, raw, startDate=str(s), endDate=str(e))

    @mcp.tool(annotations=READ_ONLY)
    async def get_steps(start_date: StartDate = None, end_date: EndDate = None, raw: Raw = False) -> dict[str, Any]:
        """Daily steps, step goal and distance."""
        s, e = parse_range(start_date, end_date)
        data = await run(ranged("steps", s, e, lambda a, b: (f"/usersummary-service/stats/steps/daily/{a}/{b}", None)))
        return envelope(data, raw, startDate=str(s), endDate=str(e))

    @mcp.tool(annotations=READ_ONLY)
    async def get_spo2(date: OneDate = None, raw: Raw = False) -> dict[str, Any]:
        """Pulse oximetry (SpO2) for one day."""
        d = parse_date(date, default=parse_date("today"))
        data = await run(get(f"/wellness-service/wellness/daily/spo2acclimation/{d.isoformat()}"))
        return envelope(data, raw, date=str(d))

    @mcp.tool(annotations=READ_ONLY)
    async def get_hydration(start_date: StartDate = None, end_date: EndDate = None, raw: Raw = False) -> dict[str, Any]:
        """Daily hydration (intake vs goal)."""
        s, e = parse_range(start_date, end_date)
        data = await run(ranged("hydration", s, e, lambda a, b: (f"/usersummary-service/stats/hydration/daily/{a}/{b}", None)))
        return envelope(data, raw, startDate=str(s), endDate=str(e))

    @mcp.tool(annotations=READ_ONLY)
    async def get_food_logs(date: OneDate = None, raw: Raw = False) -> dict[str, Any]:
        """Nutrition / food logs for one day."""
        d = parse_date(date, default=parse_date("today"))
        data = await run(get(f"/nutrition-service/food/logs/{d.isoformat()}"))
        return envelope(data, raw, date=str(d))

    # -- fitness metrics -------------------------------------------------------
    @mcp.tool(annotations=READ_ONLY)
    async def get_vo2max(
        start_date: StartDate = None,
        end_date: EndDate = None,
        sport: Annotated[str | None, Field(description="Optional sport filter, e.g. RUNNING or CYCLING.")] = None,
        raw: Raw = False,
    ) -> dict[str, Any]:
        """Daily VO2 max estimates. Default range: last 30 days."""
        s, e = parse_range(start_date, end_date, default_days=30)
        params = {"sport": sport} if sport else None
        data = await run(ranged("vo2max", s, e, lambda a, b: (f"/metrics-service/metrics/maxmet/daily/{a}/{b}", params)))
        return envelope(data, raw, startDate=str(s), endDate=str(e))

    @mcp.tool(annotations=READ_ONLY)
    async def get_fitness_age(date: OneDate = None) -> dict[str, Any]:
        """Fitness age and its contributing factors."""
        d = parse_date(date, default=parse_date("today"))
        data = await run(get(f"/fitnessage-service/fitnessage/v2/{d.isoformat()}"))
        return envelope(data, False, date=str(d))

    @mcp.tool(annotations=READ_ONLY)
    async def get_weight(start_date: StartDate = None, end_date: EndDate = None, raw: Raw = False) -> dict[str, Any]:
        """Weight / body composition measurements. Default range: last 30 days."""
        s, e = parse_range(start_date, end_date, default_days=30)
        data = await run(ranged("weight", s, e, lambda a, b: (
            f"/weight-service/weight/range/{a}/{b}", {"includeAll": "true"})))
        return envelope(data, raw, startDate=str(s), endDate=str(e))

    # -- activities ------------------------------------------------------------
    @mcp.tool(annotations=READ_ONLY)
    async def list_activities(
        start_date: Annotated[str | None, Field(description="Only activities on/after this day (YYYY-MM-DD).")] = None,
        end_date: Annotated[str | None, Field(description="Only activities on/before this day (YYYY-MM-DD).")] = None,
        activity_type: Annotated[str | None, Field(description="Parent type key, e.g. running, cycling, swimming (see get_activity_types).")] = None,
        activity_sub_type: Annotated[str | None, Field(description="Child type key, e.g. trail_running.")] = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """Search activities, most recent first. Returns summaries (id, name, type, start time,
        distance, duration, pace/speed, HR, calories, training effect...). Use get_activity for detail."""
        params: dict[str, Any] = {"start": offset, "limit": limit}
        if start_date:
            params["startDate"] = parse_date(start_date).isoformat()
        if end_date:
            params["endDate"] = parse_date(end_date).isoformat()
        if activity_type:
            params["activityType"] = activity_type
        if activity_sub_type:
            params["activitySubType"] = activity_sub_type
        data = await run(get("/activitylist-service/activities/search/activities", params))
        return {"offset": offset, "limit": limit, "activities": compact(data)}

    @mcp.tool(annotations=READ_ONLY)
    async def get_activity(
        activity_id: Annotated[int, Field(description="Activity id from list_activities.")],
        include_workouts: Annotated[bool, Field(description="Also fetch the structured workout linked to the activity.")] = False,
        raw: Raw = False,
    ) -> dict[str, Any]:
        """Full detail of one activity (summary metrics, laps/splits when available, device, location)."""
        data = await run(get(f"/activity-service/activity/{activity_id}"))
        result = envelope(data, raw, activityId=activity_id)
        if include_workouts:
            result["workouts"] = compact(await run(get(f"/activity-service/activity/{activity_id}/workouts")))
        return result

    @mcp.tool(annotations=READ_ONLY)
    async def get_activity_types() -> dict[str, Any]:
        """Catalog of activity type keys (parent types and their sub-types) for filtering list_activities."""
        data = await run(get("/activity-service/activity/activityTypes/simple"))
        return {"activityTypes": compact(data, max_list_items=None)}

    # -- escape hatch ----------------------------------------------------------
    @mcp.tool(annotations=READ_ONLY)
    async def garmin_api_get(
        path: Annotated[str, Field(description="Personal API path starting with '/', e.g. /wellnessactivity-service/activity/summary/range/2026-11-01/2026-11-07")],
        params: Annotated[dict[str, str] | None, Field(description="Query string parameters.")] = None,
        raw: Raw = False,
    ) -> dict[str, Any]:
        """Advanced: GET any read-only Garmin Personal API endpoint not covered by the other tools
        (see Garmin's Swagger docs). Only paths on the Personal API host are allowed."""
        if not _SAFE_PATH.match(path) or ".." in path or path.startswith(_BLOCKED_PREFIXES):
            raise ToolError("Invalid or disallowed path. It must start with '/' and be a Personal API data path.")
        data = await run(get(path, params))
        return envelope(data, raw, path=path)
