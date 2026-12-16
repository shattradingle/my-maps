"""The cold-start map: stations and named areas, compact enough for a phone.

Built from the same search index. Kept apart from places.py so search stays
about queries, not about packaging a few thousand pins.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .config import HOME

SEARCH_DB = Path(os.environ.get("MYMAPS_SEARCH_DB", HOME / "search.db"))

#: kinds that make up the offline map's useful pins
OFFLINE_KINDS = (
    "station", "subway entrance", "subway_entrance", "halt", "tram stop",
    "bus station", "airport", "city", "town", "borough", "village", "suburb",
    "area", "neighbourhood", "park", "garden", "common", "heath",
)

#: stations first, then settlements, then green space: a cold-start map needs pins
OFFLINE_ORDER = (
    "CASE WHEN kind IN ('station','subway entrance','subway_entrance','halt') THEN 0"
    " WHEN kind IN ('tram stop','bus station') THEN 1"
    " WHEN kind = 'airport' THEN 2"
    " WHEN kind IN ('city','town','borough') THEN 3"
    " WHEN kind IN ('village','area','neighbourhood','suburb') THEN 4 ELSE 5 END"
)


def offline_places(limit: int = 2500, db: Path | None = None) -> list[dict]:
    """A compact cub of stations and named areas for the phone's cold start."""
    target = Path(db or SEARCH_DB)
    if not target.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return []
    con.row_factory = sqlite3.Row
    marks = ",".join("?" for _ in OFFLINE_KINDS)
    try:
        rows = con.execute(
            f"SELECT name, kind, lat, lon FROM places WHERE kind IN ({marks})"
            f" ORDER BY {OFFLINE_ORDER} LIMIT ?",
            (*OFFLINE_KINDS, max(1, min(20_000, limit))),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    return [
        {"name": r["name"], "kind": r["kind"], "lat": r["lat"], "lon": r["lon"]}
        for r in rows
    ]
