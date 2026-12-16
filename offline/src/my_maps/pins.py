"""Read placed pins out of a local SQLite fixture store, read-only.

The pin store is opened with `mode=ro`; failures become an empty list instead of
crashing the map. This edition ships only a synthetic fictional pin store.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from pathlib import Path

from . import clock, config

#: caption length that survives a popup
CAPTION_CHARS = 220


def _store(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.PIN_STORE
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _iso_to_ts(posted: str | None) -> float | None:
    return clock.epoch(posted)


def pins(
    days: float | None = None, sure_only: bool = False, limit: int = 5000,
    path: Path | None = None, *, now: float | None = None,
) -> list[dict]:
    """Every placed pin, newest first.

    `days` cuts by posted_at; `sure_only` drops guesses below CONF_SURE. Both are
    display choices, not deletions. Rows with no coordinate never become pins.
    """
    now = time.time() if now is None else now
    cutoff = now - days * 86400 if days else None
    try:
        con = _store(path)
        cols = {row[1] for row in con.execute("PRAGMA table_info(items)")}
        source = ", source" if "source" in cols else ""
        query = (
            "SELECT item_id, person, posted_at, lat, lon, place, confidence, how,"
            f" caption, thumbnail, tagged{source} FROM items"
            " WHERE lat IS NOT NULL AND lon IS NOT NULL"
            " ORDER BY posted_at DESC"
        )
        rows = con.execute(query).fetchall()
        con.close()
    except (sqlite3.Error, OSError):
        return []
    out = []
    for r in rows:
        if len(out) >= max(1, int(limit)):
            break
        ts = _iso_to_ts(r["posted_at"])
        if cutoff is not None and (ts is None or ts < cutoff):
            continue
        age = None
        if ts is not None:
            age = max(0.0, (now - ts) / 86400.0)
        conf = float(r["confidence"] or 0.0)
        if not (math.isfinite(conf) and math.isfinite(float(r["lat"])) and math.isfinite(float(r["lon"]))):
            continue
        if sure_only and conf < config.CONF_SURE:
            continue
        out.append(
            {
                "id": r["item_id"],
                "person": r["person"],
                "lat": float(r["lat"]),
                "lon": float(r["lon"]),
                "place": r["place"] or "",
                "caption": (r["caption"] or "")[:CAPTION_CHARS],
                "posted_at": r["posted_at"] or "",
                "age_days": round(age, 1) if age is not None else None,
                "fresh": age is not None and age <= config.FRESH_DAYS,
                "confidence": round(conf, 2),
                "sure": conf >= config.CONF_SURE,
                "source": (r["source"] or "post") if "source" in cols else "post",
                "how": r["how"] or "",
                "tagged": _json_list(r["tagged"]),
            }
        )
    return out


def _json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return [str(x) for x in val] if isinstance(val, list) else []
    except ValueError:
        return []


def heat(pin_list: list[dict], cell_m: float = 250.0) -> list[dict]:
    """Pins counted into fixed-size metre cells for the heatmap view."""
    if not pin_list:
        return []
    lat0 = pin_list[0]["lat"]
    dlat = cell_m / 111_320.0
    dlon = cell_m / (111_320.0 * max(0.2, math.cos(math.radians(lat0))))
    cells: dict[tuple[int, int], dict] = {}
    for p in pin_list:
        key = (round(p["lat"] / dlat), round(p["lon"] / dlon))
        c = cells.setdefault(
            key, {"lat": 0.0, "lon": 0.0, "count": 0, "fresh": 0, "stale": 0, "people": set()}
        )
        c["lat"] += p["lat"]
        c["lon"] += p["lon"]
        c["count"] += 1
        c["fresh" if p["fresh"] else "stale"] += 1
        c["people"].add(p["person"])
    return [
        {
            "lat": round(c["lat"] / c["count"], 5),
            "lon": round(c["lon"] / c["count"], 5),
            "count": c["count"],
            "fresh": c["fresh"],
            "stale": c["stale"],
            "people": len(c["people"]),
        }
        for c in cells.values()
    ]


def people(pin_list: list[dict]) -> list[dict]:
    """Roll pins up to one row per fictional person, newest activity first."""
    rows: dict[str, dict] = {}
    for p in pin_list:
        r = rows.setdefault(
            p["person"],
            {"person": p["person"], "pins": 0, "fresh": 0, "last": "", "places": set()},
        )
        r["pins"] += 1
        if p["fresh"]:
            r["fresh"] += 1
        r["last"] = max(r["last"], p["posted_at"])
        if p["place"]:
            r["places"].add(p["place"])
    out = []
    for r in rows.values():
        r["places"] = sorted(r["places"])
        out.append(r)
    out.sort(key=lambda r: r["last"], reverse=True)
    return out
