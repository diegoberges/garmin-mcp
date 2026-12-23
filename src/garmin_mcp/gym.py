"""MCP tools to log gym sessions in Garmin Connect (through the unofficial API)."""

from __future__ import annotations

import json
from datetime import time
from functools import cache
from importlib.resources import files
from typing import Annotated, Any, NamedTuple

from fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field

from .config import user_timezone
from .connect import ConnectClient, UnknownOutcomeError
from .dates import parse_date
from .garmin import GarminError

ACTIVITY_PATH = "/activity-service/activity"
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True}
WRITES = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}


class Exercise(NamedTuple):
    category: str
    key: str
    name: str
    muscles: list[str]
    equipment: list[str]

    @property
    def wire_name(self) -> str | None:
        """Garmin Connect sends no name for the generic exercise of a category."""
        return self.key if self.key not in ("", self.category) else None


class GymSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reps: Annotated[int | None, Field(ge=1, le=1000, description="Repetitions. Omit for timed exercises.")] = None
    weight_kg: Annotated[float | None, Field(ge=0, le=1000, description="Load in kg. Omit for bodyweight.")] = None
    duration_seconds: Annotated[float | None, Field(gt=0, le=7200, description="Time under work.")] = None
    rest_seconds: Annotated[float | None, Field(gt=0, le=7200, description="Rest after this set.")] = None


class GymExercise(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exercise: Annotated[str, Field(description="Exact exercise name as returned by search_exercises.")]
    sets: Annotated[list[GymSet], Field(min_length=1, max_length=50)]


@cache
def catalog() -> dict[str, Exercise]:
    rows = json.loads(files(__package__).joinpath("exercises.json").read_text())
    return {_normalize(row[2]): Exercise(*row) for row in rows}


def _normalize(text: str) -> str:
    return " ".join(text.lower().replace("-", " ").split())


def find_exercises(query: str, limit: int = 15) -> list[Exercise]:
    """Exercises matching every word of the query, or as many as possible; shortest names first."""
    words = _normalize(query).split()
    scored = []
    for name, exercise in catalog().items():
        score = sum(word in name for word in words)
        if score:
            scored.append((-score, len(name), name, exercise))
    best = min((s[0] for s in scored), default=0)
    return [s[3] for s in sorted(scored, key=lambda s: s[:3]) if s[0] == best][:limit]


def build_sets(exercises: list[GymExercise]) -> list[dict[str, Any]]:
    """Garmin's format: grams (-1 = no load) and each rest as its own set."""
    out: list[dict[str, Any]] = []
    for item in exercises:
        match = catalog().get(_normalize(item.exercise))
        if match is None:
            similar = ", ".join(e.name for e in find_exercises(item.exercise, 5)) or "none"
            raise GarminError(f"Unknown exercise {item.exercise!r}. Similar: {similar}. Use search_exercises.")
        for s in item.sets:
            if s.reps is None and s.duration_seconds is None:
                raise GarminError(f"Each set of {match.name} needs reps or duration_seconds.")
            out.append({
                "setType": "ACTIVE",
                "exercises": [{"category": match.category, "name": match.wire_name, "probability": 100}],
                "repetitionCount": s.reps,
                "weight": -1 if s.weight_kg is None else round(s.weight_kg * 1000),
                "duration": s.duration_seconds,
            })
            if s.rest_seconds:
                out.append({
                    "setType": "REST",
                    "exercises": [],
                    "repetitionCount": None,
                    "weight": -1,
                    "duration": s.rest_seconds,
                })
    return out


def readable_sets(payload: Any) -> list[dict[str, Any]]:
    names = {(e.category, e.wire_name): e.name for e in catalog().values()}
    out = []
    for s in (payload or {}).get("exerciseSets") or []:
        if s.get("setType") != "ACTIVE":
            continue
        # The watch may offer several guesses; the first is the one Garmin shows.
        guess = (s.get("exercises") or [{}])[0]
        category, name = guess.get("category"), guess.get("name") or None
        if name == category:
            name = None
        weight = s.get("weight")
        row = {
            "exercise": names.get((category, name)) or name or category,
            "reps": s.get("repetitionCount"),
            "weight_kg": weight / 1000 if weight is not None and weight > 0 else None,
            "duration_seconds": s.get("duration"),
        }
        out.append({k: v for k, v in row.items() if v is not None})
    return out


def _parse_time(value: str) -> time:
    try:
        return time.fromisoformat(value).replace(second=0, microsecond=0, tzinfo=None)
    except ValueError as exc:
        raise GarminError(f"Invalid start_time {value!r}: use HH:MM (24 h).") from exc


def register_gym_tools(mcp: FastMCP, connect: ConnectClient) -> None:
    async def read_sets(activity_id: int) -> list[dict[str, Any]]:
        return readable_sets(await connect.request("GET", f"{ACTIVITY_PATH}/{activity_id}/exerciseSets"))

    async def write_sets(activity_id: int, sets: list[dict[str, Any]]) -> dict[str, Any]:
        await connect.request(
            "PUT", f"{ACTIVITY_PATH}/{activity_id}/exerciseSets", {"activityId": activity_id, "exerciseSets": sets}
        )
        return {
            "activityId": activity_id,
            "url": f"https://connect.garmin.com/app/activity/{activity_id}",
            "savedSets": await read_sets(activity_id),
        }

    @mcp.tool(annotations=READ_ONLY)
    async def search_exercises(
        query: Annotated[str, Field(min_length=2, description="Words of the ENGLISH name, e.g. 'barbell bench press'.")],
    ) -> list[dict[str, Any]]:
        """Find the exact Garmin names of gym exercises. Translate the user's words to English first."""
        return [
            {"exercise": e.name, "muscles": e.muscles, "equipment": e.equipment} for e in find_exercises(query)
        ]

    @mcp.tool(annotations=READ_ONLY)
    async def get_gym_sets(
        activity_id: Annotated[int, Field(gt=0, description="Strength activity id from list_activities.")],
    ) -> dict[str, Any]:
        """Exercises, reps and weights of a strength activity. Useful to compare with earlier sessions."""
        return {"activityId": activity_id, "sets": await read_sets(activity_id)}

    @mcp.tool(annotations=WRITES)
    async def log_gym_session(
        exercises: Annotated[
            list[GymExercise],
            Field(min_length=1, max_length=60, description="In the order performed; repeat an exercise for supersets."),
        ],
        date: Annotated[str, Field(description="Day (YYYY-MM-DD, 'today', 'yesterday' or '-N').")],
        start_time: Annotated[str, Field(description="Local start time, HH:MM (24 h).")],
        duration_minutes: Annotated[int, Field(ge=1, le=600)],
        name: Annotated[str, Field(min_length=1, max_length=100, description="Title of the activity.")] = "Gimnasio",
    ) -> dict[str, Any]:
        """Create a new strength activity in Garmin Connect with its sets.

        First check with list_activities (activity_type fitness_equipment) whether the watch already
        recorded that session; if so use set_gym_sets, or it will be duplicated.
        Ask the user for any missing date, time, duration, reps or weight: never invent them."""
        sets = build_sets(exercises)
        start = f"{parse_date(date).isoformat()}T{_parse_time(start_time).isoformat()}.000"
        try:
            created = await connect.request("POST", ACTIVITY_PATH, {
                "activityTypeDTO": {"typeKey": "strength_training"},
                "accessControlRuleDTO": {"typeId": 2, "typeKey": "private"},
                "timeZoneUnitDTO": {"unitKey": user_timezone().key},
                "activityName": name,
                "metadataDTO": {"autoCalcCalories": True},
                "summaryDTO": {"startTimeLocal": start, "distance": 0, "duration": duration_minutes * 60},
            })
            activity_id = int(created["activityId"])
        except (UnknownOutcomeError, KeyError, TypeError, ValueError) as exc:
            raise GarminError(
                "Garmin did not confirm whether the activity was created. Check list_activities before retrying, "
                "to avoid a duplicate."
            ) from exc
        try:
            return await write_sets(activity_id, sets)
        except GarminError as exc:
            raise GarminError(
                f"Activity {activity_id} was created, but its sets could not be confirmed: {exc} "
                f"Do not create it again; retry with set_gym_sets and activity_id={activity_id}."
            ) from exc

    @mcp.tool(annotations=WRITES)
    async def set_gym_sets(
        activity_id: Annotated[int, Field(gt=0, description="Existing strength activity id from list_activities.")],
        exercises: Annotated[list[GymExercise], Field(min_length=1, max_length=60, description="In the order performed.")],
        replace_existing: Annotated[
            bool, Field(description="Overwrite the sets already recorded. Only after the user agrees.")
        ] = False,
    ) -> dict[str, Any]:
        """Add exercises, reps and weights to an existing strength activity, such as one recorded by the watch.

        It replaces all of its sets, including the timing recorded by the watch, so it refuses to do so
        unless replace_existing is true."""
        sets = build_sets(exercises)
        existing = await read_sets(activity_id)
        if existing and not replace_existing:
            raise GarminError(
                f"Activity {activity_id} already has {len(existing)} sets: {json.dumps(existing[:10])}. "
                "Ask the user before overwriting them with replace_existing=true."
            )
        return await write_sets(activity_id, sets)
