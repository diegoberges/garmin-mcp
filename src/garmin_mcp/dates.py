"""Date parsing and range chunking helpers."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta

from .config import user_timezone
from .garmin import GarminError

MAX_TOTAL_RANGE_DAYS = 366

_RELATIVE = {
    "today": 0,
    "hoy": 0,
    "yesterday": 1,
    "ayer": 1,
}


def today() -> date:
    return datetime.now(user_timezone()).date()


def parse_date(value: str | None, *, default: date | None = None) -> date:
    """Parse ``YYYY-MM-DD``, ``today``/``hoy``, ``yesterday``/``ayer`` or ``-N`` (N days ago)."""
    if value is None or not str(value).strip():
        if default is None:
            raise GarminError("A date is required (YYYY-MM-DD).")
        return default
    text = str(value).strip().lower()
    if text in _RELATIVE:
        return today() - timedelta(days=_RELATIVE[text])
    if text.startswith("-") and text[1:].isdigit():
        return today() - timedelta(days=int(text[1:]))
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise GarminError(f"Invalid date {value!r}: use YYYY-MM-DD, 'today' or 'yesterday'.") from exc


def parse_range(
    start: str | None,
    end: str | None,
    *,
    default_days: int = 7,
    max_days: int = MAX_TOTAL_RANGE_DAYS,
) -> tuple[date, date]:
    """Inclusive date range. Defaults to the last ``default_days`` days ending today."""
    end_d = parse_date(end, default=today())
    start_d = parse_date(start, default=end_d - timedelta(days=default_days - 1))
    if start_d > end_d:
        raise GarminError(f"start_date ({start_d}) is after end_date ({end_d}).")
    if (end_d - start_d).days + 1 > max_days:
        raise GarminError(f"Date range too long: maximum {max_days} days per request.")
    return start_d, end_d


def chunk_range(start: date, end: date, max_days: int) -> Iterator[tuple[date, date]]:
    """Split an inclusive range into consecutive inclusive chunks of at most ``max_days``."""
    cursor = start
    while cursor <= end:
        chunk_end = min(cursor + timedelta(days=max_days - 1), end)
        yield cursor, chunk_end
        cursor = chunk_end + timedelta(days=1)
