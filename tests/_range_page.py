"""The paged range read's contract over an in-memory mapping, for test
doubles (``DbPropertyProtocol.get_range_page`` and its attribute twin)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def range_page(
    rows: Mapping[str, Any],
    lower: str,
    upper: str,
    *,
    limit: int,
    reverse: bool = False,
    exclusive_start: str | None = None,
) -> tuple[list[tuple[str, Any]], str | None]:
    if limit < 1 or lower > upper:
        return [], None
    if exclusive_start is not None and not lower <= exclusive_start <= upper:
        return [], None
    names = sorted((n for n in rows if lower <= n <= upper), reverse=reverse)
    if exclusive_start is not None:
        names = [
            n
            for n in names
            if (n < exclusive_start if reverse else n > exclusive_start)
        ]
    return [(n, rows[n]) for n in names[:limit]], None
