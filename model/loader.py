"""Read and write booking export files."""

from __future__ import annotations

import json
from pathlib import Path

from .entities import BookingRecord


def load_bookings(path: str | Path) -> list[BookingRecord]:
    """Parse an export file (a JSON array of booking records)."""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, list):
        raise ValueError("Expected a JSON array of booking records")
    return [BookingRecord.from_dict(item) for item in raw]


def dump_bookings(records: list[BookingRecord], path: str | Path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump([r.to_dict() for r in records], f, indent=2, ensure_ascii=False)
        f.write("\n")
