import json
import stat
import time

import httpx
import pytest
import respx
from fastmcp import Client
from fastmcp.exceptions import ToolError
from key_value.aio.stores.memory import MemoryStore

from garmin_mcp import gym
from garmin_mcp.config import load_settings, session_file
from garmin_mcp.connect import (
    API_URL,
    PROFILE_PATH,
    TOKEN_URL,
    ConnectClient,
    FileSessionStore,
    KeyValueSessionStore,
    Session,
)
from garmin_mcp.garmin import GarminError
from garmin_mcp.server import build_server

from .conftest import fake_jwt

ACTIVITY = "/activity-service/activity"
SETS = f"{ACTIVITY}/42/exerciseSets"
EXERCISES = [
    {"exercise": "Barbell Bench Press", "sets": [{"reps": 8, "weight_kg": 62.5, "rest_seconds": 90}, {"reps": 6}]},
    {"exercise": "plank", "sets": [{"duration_seconds": 45}]},
]
WIRE = [
    {
        "setType": "ACTIVE",
        "exercises": [{"category": "BENCH_PRESS", "name": "BARBELL_BENCH_PRESS", "probability": 100}],
        "repetitionCount": 8, "weight": 62500, "duration": None,
    },
    {"setType": "REST", "exercises": [], "repetitionCount": None, "weight": -1, "duration": 90},
    {
        "setType": "ACTIVE",
        "exercises": [{"category": "BENCH_PRESS", "name": "BARBELL_BENCH_PRESS", "probability": 100}],
        "repetitionCount": 6, "weight": -1, "duration": None,
    },
    {
        "setType": "ACTIVE",
        "exercises": [{"category": "PLANK", "name": None, "probability": 100}],
        "repetitionCount": None, "weight": -1, "duration": 45,
    },
]
SESSION_ARGS = {"exercises": EXERCISES, "date": "2026-12-22", "start_time": "18:30", "duration_minutes": 60}


def session(access=None, refresh="r1"):
    return Session(access or fake_jwt(), refresh, "CLIENT")


@pytest.fixture
def garmin():
    with respx.mock(base_url=API_URL, assert_all_called=False) as router:
        yield router


@pytest.fixture
async def client(garmin):
    await FileSessionStore(session_file()).save(session())
    async with Client(build_server(load_settings())) as c:
        yield c


def body(call):
    return json.loads(call.request.content)


# -- tools -----------------------------------------------------------------------
async def test_logs_a_new_session(client, garmin):
    create = garmin.post(ACTIVITY).respond(json={"activityId": 42})
    put = garmin.put(SETS).respond(204)
    garmin.get(SETS).respond(json={"exerciseSets": WIRE})

    result = (await client.call_tool("log_gym_session", SESSION_ARGS)).data

    sent = body(create.calls[0])
    assert sent["activityTypeDTO"] == {"typeKey": "strength_training"}
    assert sent["accessControlRuleDTO"]["typeKey"] == "private"
    assert sent["timeZoneUnitDTO"] == {"unitKey": "Europe/Madrid"}
    assert sent["summaryDTO"] == {"startTimeLocal": "2026-12-22T18:30:00.000", "distance": 0, "duration": 3600}
    assert body(put.calls[0]) == {"activityId": 42, "exerciseSets": WIRE}
    assert result["savedSets"] == [
        {"exercise": "Barbell Bench Press", "reps": 8, "weight_kg": 62.5},
        {"exercise": "Barbell Bench Press", "reps": 6},
        {"exercise": "Plank", "duration_seconds": 45},
    ]


async def test_invalid_input_never_reaches_garmin(client, garmin):
    for exercises, match in (
        ([{"exercise": "Bench Pres Barbell", "sets": [{"reps": 5}]}], "Barbell Bench Press"),
        ([{"exercise": "Plank", "sets": [{"weight_kg": 10}]}], "reps or duration"),
    ):
        with pytest.raises(ToolError, match=match):
            await client.call_tool("log_gym_session", {**SESSION_ARGS, "exercises": exercises})
    with pytest.raises(ToolError, match="HH:MM"):
        await client.call_tool("log_gym_session", {**SESSION_ARGS, "start_time": "tarde"})
    assert garmin.calls.call_count == 0


async def test_unconfirmed_creation_warns_about_duplicates(client, garmin):
    create = garmin.post(ACTIVITY).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ToolError, match="before retrying"):
        await client.call_tool("log_gym_session", SESSION_ARGS)
    assert create.call_count == 1


async def test_failed_sets_report_the_created_activity(client, garmin):
    garmin.post(ACTIVITY).respond(json={"activityId": 42})
    garmin.put(SETS).respond(400, json={"message": "Invalid Category"})
    with pytest.raises(ToolError, match="Do not create it again.*activity_id=42"):
        await client.call_tool("log_gym_session", SESSION_ARGS)


async def test_existing_sets_are_not_overwritten_without_permission(client, garmin):
    garmin.get(SETS).respond(json={"exerciseSets": WIRE})
    put = garmin.put(SETS).respond(204)
    args = {"activity_id": 42, "exercises": EXERCISES}
    with pytest.raises(ToolError, match="already has 3 sets"):
        await client.call_tool("set_gym_sets", args)
    assert put.call_count == 0
    await client.call_tool("set_gym_sets", {**args, "replace_existing": True})
    assert put.call_count == 1


async def test_without_login_the_error_says_how_to_fix_it(garmin):
    async with Client(build_server(load_settings())) as c:
        with pytest.raises(ToolError, match="garmin-mcp login"):
            await c.call_tool("get_gym_sets", {"activity_id": 42})


async def test_exercise_search(client):
    found = (await client.call_tool("search_exercises", {"query": "barbell bench press"})).structured_content["result"]
    assert found[0]["exercise"] == "Barbell Bench Press"
    assert gym.find_exercises("zzzz") == []


# -- session ---------------------------------------------------------------------
async def test_expiring_session_is_renewed_and_the_new_refresh_token_saved(garmin):
    store = KeyValueSessionStore(MemoryStore())
    await store.save(session(fake_jwt(time.time() + 60)))
    new = fake_jwt()
    token = garmin.post(TOKEN_URL).respond(json={"access_token": new, "refresh_token": "r2"})
    garmin.get("/x").respond(json={})
    client = ConnectClient(store)
    await client.request("GET", "/x")
    await client.request("GET", "/x")
    assert token.call_count == 1 and b"refresh_token=r1" in token.calls[0].request.content
    assert await store.load() == Session(new, "r2", "CLIENT")


async def test_401_renews_and_retries_once(garmin):
    store = KeyValueSessionStore(MemoryStore())
    await store.save(session())
    garmin.post(TOKEN_URL).respond(json={"access_token": fake_jwt(time.time() + 90000), "refresh_token": "r2"})
    garmin.get("/x").mock(side_effect=[httpx.Response(401), httpx.Response(200, json={"ok": 1})])
    assert await ConnectClient(store).request("GET", "/x") == {"ok": 1}


async def test_refresh_race_uses_the_session_saved_by_the_other_instance(garmin):
    store = KeyValueSessionStore(MemoryStore())
    await store.save(session(fake_jwt(time.time() + 60)))
    winner = session(refresh="r2")

    async def lose(request):
        await store.save(winner)
        return httpx.Response(400)

    garmin.post(TOKEN_URL).mock(side_effect=lose)
    data = garmin.get("/x").respond(json={})
    await ConnectClient(store).request("GET", "/x")
    assert data.calls[0].request.headers["Authorization"] == f"Bearer {winner.access_token}"


async def test_expired_session_asks_for_login(garmin):
    store = KeyValueSessionStore(MemoryStore())
    await store.save(session(fake_jwt(time.time() - 10)))
    garmin.post(TOKEN_URL).respond(400)
    with pytest.raises(GarminError, match="expired.*login"):
        await ConnectClient(store).request("GET", "/x")


async def test_rejected_session_is_not_stored(garmin):
    store = KeyValueSessionStore(MemoryStore())
    garmin.get(PROFILE_PATH).respond(401)
    with pytest.raises(GarminError, match="rejected"):
        await ConnectClient(store).set_session(session())
    assert await store.load() is None


async def test_session_file_is_private_and_secrets_are_not_printed():
    path = session_file()
    await FileSessionStore(path).save(session("a.b.c"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "a.b.c" not in repr(session("a.b.c")) and "r1" not in repr(session())


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"access_token": 1, "refresh_token": "b", "client_id": "c"}'])
def test_malformed_session_is_rejected(text):
    with pytest.raises(GarminError, match="valid Garmin session"):
        Session.from_json(text)
