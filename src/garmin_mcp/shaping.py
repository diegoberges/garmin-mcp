"""Make Garmin responses smaller so they fit comfortably in Claude's context."""

from __future__ import annotations

from typing import Any

DEFAULT_MAX_LIST_ITEMS = 120


def compact(value: Any, *, max_list_items: int | None = DEFAULT_MAX_LIST_ITEMS) -> Any:
    """Drop null/empty fields recursively and evenly downsample very long lists.

    Downsampled lists become ``{"downsampled_from": N, "items": [...]}`` so the model
    knows the data was reduced (pass ``raw=True`` to tools to get everything).
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            shrunk = compact(item, max_list_items=max_list_items)
            if shrunk is None or shrunk == {} or shrunk == []:
                continue
            out[key] = shrunk
        return out
    if isinstance(value, list):
        items = [compact(v, max_list_items=max_list_items) for v in value]
        if max_list_items is not None and len(items) > max_list_items:
            step = len(items) / max_list_items
            sampled = [items[int(i * step)] for i in range(max_list_items)]
            if sampled[-1] is not items[-1]:
                sampled[-1] = items[-1]
            return {"downsampled_from": len(items), "items": sampled}
        return items
    return value


def merge_chunks(results: list[tuple[str, str, Any]]) -> Any:
    """Merge results from several date-range requests into one value."""
    if len(results) == 1:
        return results[0][2]
    payloads = [r[2] for r in results]
    if all(isinstance(p, list) or p is None for p in payloads):
        merged: list[Any] = []
        for p in payloads:
            merged.extend(p or [])
        return merged
    return [{"startDate": s, "endDate": e, "data": p} for s, e, p in results]
