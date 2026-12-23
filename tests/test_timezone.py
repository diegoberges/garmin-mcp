from datetime import UTC, date, datetime

import pytest

from garmin_mcp import dates
from garmin_mcp.config import ConfigError, load_settings


@pytest.fixture
def late_evening_utc(monkeypatch):
    """23:30 UTC on Dec 22 is already Dec 23 in Madrid."""

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 22, 23, 30, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(dates, "datetime", FrozenDatetime)


def test_today_defaults_to_madrid(late_evening_utc):
    assert dates.parse_date("hoy") == date(2026, 12, 23)
    assert dates.parse_date("ayer") == date(2026, 12, 22)


def test_timezone_is_configurable(late_evening_utc, monkeypatch):
    monkeypatch.setenv("TIMEZONE", "America/New_York")
    assert dates.parse_date("today") == date(2026, 12, 22)


@pytest.mark.parametrize("name", ["Nowhere/City", "../etc/passwd"])
def test_invalid_timezone_fails_at_startup(monkeypatch, name):
    monkeypatch.setenv("TIMEZONE", name)
    with pytest.raises(ConfigError, match="TIMEZONE"):
        load_settings()
