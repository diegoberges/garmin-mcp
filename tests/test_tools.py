import json
from urllib.parse import parse_qs, urlparse

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from garmin_mcp.config import load_settings
from garmin_mcp.server import build_server

from garmin_mcp.garmin import TOKEN_PATH

from .conftest import data_calls, fake_jwt


@pytest.fixture
def mcp(service):
    return build_server(load_settings(), service=service)


async def test_only_the_gym_logging_tools_can_write(mcp):
    async with Client(mcp) as client:
        tools = await client.list_tools()
    names = {t.name for t in tools}
    assert {"get_daily_summary", "get_sleep", "list_activities", "get_activity", "garmin_api_get"} <= names
    writers = {t.name for t in tools if not (t.annotations and t.annotations.read_only_hint)}
    assert writers == {"log_gym_session", "set_gym_sets"}


async def test_steps_long_range_is_chunked_and_merged(mcp, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get("/usersummary-service/stats/steps/daily/2026-11-01/2026-11-07").respond(json=[{"d": 1}])
    mocked.get("/usersummary-service/stats/steps/daily/2026-11-08/2026-11-10").respond(json=[{"d": 2}])
    async with Client(mcp) as client:
        result = await client.call_tool("get_steps", {"start_date": "2026-11-01", "end_date": "2026-11-10"})
    assert result.data["data"] == [{"d": 1}, {"d": 2}]
    assert len(data_calls(mocked)) == 2


async def test_list_activities_maps_params(mcp, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get("/activitylist-service/activities/search/activities").respond(json=[{"activityId": 1}])
    async with Client(mcp) as client:
        result = await client.call_tool(
            "list_activities", {"activity_type": "running", "limit": 5, "start_date": "2026-11-01"}
        )
    assert result.data["activities"] == [{"activityId": 1}]
    query = parse_qs(urlparse(data_calls(mocked)[0]).query)
    assert query == {"start": ["0"], "limit": ["5"], "activityType": ["running"], "startDate": ["2026-11-01"]}


async def test_sleep_single_day_vs_range(mcp, mocked):
    mocked.post(TOKEN_PATH).respond(text=fake_jwt())
    mocked.get("/sleep-service/sleep/dailySleep").respond(json={"score": 80})
    mocked.get("/sleep-service/sleep/dailySleepSummariesByDate").respond(json=[])
    async with Client(mcp) as client:
        day = await client.call_tool("get_sleep", {"date": "2026-11-20"})
        await client.call_tool("get_sleep", {"start_date": "2026-11-01", "end_date": "2026-11-07"})
    assert day.data["data"] == {"score": 80}
    urls = data_calls(mocked)
    assert "date=2026-11-20" in urls[0]
    assert "dailySleepSummariesByDate" in urls[1]


async def test_garmin_errors_surface_as_tool_errors(mcp, mocked):
    mocked.post(TOKEN_PATH).respond(401)
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="Personal API key"):
            await client.call_tool("get_profile", {})


@pytest.mark.parametrize(
    "path",
    [
        "/personalapitoken-service/personal-api/personal-api-key/token",
        "/download-service/files/activity/1",
        "https://evil.example.com/x",
        "/a/../personalapitoken-service",
    ],
)
async def test_escape_hatch_blocks_unsafe_paths(mcp, mocked, path):
    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="disallowed"):
            await client.call_tool("garmin_api_get", {"path": path})
    assert mocked.calls.call_count == 0
