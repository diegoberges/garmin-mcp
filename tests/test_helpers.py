from datetime import date, timedelta

import pytest

from garmin_mcp import dates
from garmin_mcp.garmin import GarminError
from garmin_mcp.shaping import compact, merge_chunks


def test_parse_relative_dates():
    today = dates.today()
    assert dates.parse_date("today") == today
    assert dates.parse_date("ayer") == today - timedelta(days=1)
    assert dates.parse_date("-3") == today - timedelta(days=3)
    assert dates.parse_date("2026-11-01") == date(2026, 11, 1)
    with pytest.raises(GarminError):
        dates.parse_date("01/11/2026")


def test_parse_range_defaults_and_validation():
    s, e = dates.parse_range(None, "2026-11-10")
    assert (s, e) == (date(2026, 11, 4), date(2026, 11, 10))
    with pytest.raises(GarminError):
        dates.parse_range("2026-11-10", "2026-11-01")
    with pytest.raises(GarminError):
        dates.parse_range("2024-01-01", "2026-01-01")


def test_chunk_range_is_inclusive_and_contiguous():
    chunks = list(dates.chunk_range(date(2026, 11, 1), date(2026, 11, 10), 7))
    assert chunks == [
        (date(2026, 11, 1), date(2026, 11, 7)),
        (date(2026, 11, 8), date(2026, 11, 10)),
    ]


def test_compact_drops_empty_and_downsamples():
    data = {"a": None, "b": [], "c": {"d": None}, "e": 1, "series": list(range(1000))}
    out = compact(data, max_list_items=100)
    assert out["e"] == 1 and "a" not in out and "b" not in out and "c" not in out
    assert out["series"]["downsampled_from"] == 1000
    assert len(out["series"]["items"]) == 100
    assert out["series"]["items"][0] == 0 and out["series"]["items"][-1] == 999


def test_merge_chunks():
    assert merge_chunks([("a", "b", [1]), ("c", "d", [2, 3])]) == [1, 2, 3]
    assert merge_chunks([("a", "b", {"x": 1})]) == {"x": 1}
    merged = merge_chunks([("a", "b", {"x": 1}), ("c", "d", {"x": 2})])
    assert merged[1] == {"startDate": "c", "endDate": "d", "data": {"x": 2}}
