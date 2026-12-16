"""My own store: spots I drop, notes on them, and a log of small actions.

Everything here is mine. Nothing in this file reads or writes insta_map's store.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import clock, config

SCHEMA = """
CREATE TABLE IF NOT EXISTS spots (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL DEFAULT '',
    note      TEXT NOT NULL DEFAULT '',
    lat       REAL NOT NULL,
    lon       REAL NOT NULL,
    kind      TEXT NOT NULL DEFAULT 'spot',
    created   TEXT NOT NULL,
    visited   TEXT
);
CREATE INDEX IF NOT EXISTS spots_geo ON spots(lat, lon);

CREATE TABLE IF NOT EXISTS people_notes (
    person    TEXT PRIMARY KEY,
    note      TEXT NOT NULL DEFAULT '',
    status    TEXT NOT NULL DEFAULT 'seen',
    updated   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spots_pushed (
    id        TEXT PRIMARY KEY,
    name      TEXT NOT NULL DEFAULT '',
    note      TEXT NOT NULL DEFAULT '',
    lat       REAL NOT NULL,
    lon       REAL NOT NULL,
    created   TEXT NOT NULL DEFAULT '',
    visited   TEXT,
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS walks_pushed (
    id        TEXT PRIMARY KEY,
    day       TEXT NOT NULL,
    points    TEXT NOT NULL,
    distance_m REAL NOT NULL DEFAULT 0,
    started_at INTEGER NOT NULL DEFAULT 0,
    ended_at   INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    deleted   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS walks (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    seen_key  TEXT UNIQUE NOT NULL,
    lat       REAL NOT NULL,
    lon       REAL NOT NULL,
    ts        TEXT NOT NULL,
    source    TEXT NOT NULL DEFAULT 'zero_loc'
);
CREATE INDEX IF NOT EXISTS walks_geo ON walks(lat, lon);

CREATE TABLE IF NOT EXISTS place_reviews (
    id         TEXT PRIMARY KEY,
    place_key  TEXT NOT NULL,
    author     TEXT NOT NULL,
    rating     INTEGER NOT NULL,
    text       TEXT NOT NULL DEFAULT '',
    tags       TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS place_reviews_key ON place_reviews(place_key, created_at);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    # several request threads share this file: WAL lets a reader and a writer
    # work at once instead of one failing with "database is locked"
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=10000")
    return con


def _now() -> str:
    return clock.now_iso()


@dataclass(frozen=True)
class PushedWalk:
    """One walk the phone sent, already parsed: the phone's JSON never leaves here."""

    id: str
    day: str
    points: tuple[tuple[float, float], ...]
    distance_m: float = 0.0


def decode_points(raw: str | None) -> tuple[tuple[float, float], ...]:
    """Phone walks are JSON: [[lat, lon], ...] or [{"lat": .., "lon": ..}, ...].

    Anything that is not a coordinate is dropped, so one malformed walk cannot
    blank the fog for every other walk.
    """
    try:
        data = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return ()
    if not isinstance(data, list):
        return ()
    points: list[tuple[float, float]] = []
    for item in data:
        try:
            if isinstance(item, dict):
                lat, lon = float(item["lat"]), float(item["lon"])
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                lat, lon = float(item[0]), float(item[1])
            else:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            points.append((lat, lon))
    return tuple(points)


def add_spot(
    con: sqlite3.Connection,
    lat: float,
    lon: float,
    name: str = "",
    note: str = "",
    kind: str = "spot",
) -> dict:
    cur = con.execute(
        "INSERT INTO spots (name, note, lat, lon, kind, created) VALUES (?,?,?,?,?,?)",
        (name, note, float(lat), float(lon), kind, _now()),
    )
    con.commit()
    return spot(con, cur.lastrowid)


def spot(con: sqlite3.Connection, spot_id: int) -> dict:
    row = con.execute("SELECT * FROM spots WHERE id=?", (spot_id,)).fetchone()
    if row is None:
        raise KeyError(spot_id)
    return dict(row)


def spots(con: sqlite3.Connection) -> list[dict]:
    rows = con.execute("SELECT * FROM spots ORDER BY created DESC").fetchall()
    return [dict(r) for r in rows]


def delete_spot(con: sqlite3.Connection, spot_id: int) -> bool:
    cur = con.execute("DELETE FROM spots WHERE id=?", (spot_id,))
    con.commit()
    return cur.rowcount > 0


def mark_visited(con: sqlite3.Connection, spot_id: int) -> dict:
    con.execute("UPDATE spots SET visited=? WHERE id=?", (_now(), spot_id))
    con.commit()
    return spot(con, spot_id)


def delete_any_spot(con: sqlite3.Connection, ref: str) -> bool:
    """Delete a desk spot (removed) or a phone spot (kept as a tombstone).

    The two tables have different id types; the caller gives us the id as it
    appeared in the URL and we choose the table by its shape.
    """
    text = str(ref).strip()
    if not text:
        return False
    if text.isdigit():
        return delete_spot(con, int(text))
    cur = con.execute(
        "UPDATE spots_pushed SET deleted=1, updated_at=? WHERE id=? AND deleted=0",
        (int(time.time()), text),
    )
    con.commit()
    return cur.rowcount > 0


def mark_any_visited(con: sqlite3.Connection, ref: str) -> dict | None:
    """Stamp visited on either kind of spot, or None when the id is unknown."""
    text = str(ref).strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return mark_visited(con, int(text))
        except KeyError:
            return None
    con.execute(
        "UPDATE spots_pushed SET visited=?, updated_at=? WHERE id=? AND deleted=0",
        (_now(), int(time.time()), text),
    )
    con.commit()
    row = con.execute(
        "SELECT id, name, note, lat, lon, created, visited FROM spots_pushed"
        " WHERE id=? AND deleted=0",
        (text,),
    ).fetchone()
    return dict(row, source="phone") if row else None


def set_person_note(
    con: sqlite3.Connection, person: str, note: str, status: str
) -> dict:
    con.execute(
        "INSERT INTO people_notes (person, note, status, updated) VALUES (?,?,?,?)"
        " ON CONFLICT(person) DO UPDATE SET note=excluded.note,"
        " status=excluded.status, updated=excluded.updated",
        (person, note, status, _now()),
    )
    con.commit()
    return person_note(con, person)


def person_note(con: sqlite3.Connection, person: str) -> dict:
    row = con.execute("SELECT * FROM people_notes WHERE person=?", (person,)).fetchone()
    return (
        dict(row)
        if row
        else {"person": person, "note": "", "status": "seen", "updated": ""}
    )


def person_notes(con: sqlite3.Connection) -> dict[str, dict]:
    rows = con.execute("SELECT * FROM people_notes").fetchall()
    return {r["person"]: dict(r) for r in rows}


def add_walk_point(
    con: sqlite3.Connection, lat: float, lon: float, ts: str, source: str = "zero_loc"
) -> bool:
    """One point. The key collapses repeat reads of the same record."""
    key = f"{source}:{lat:.6f}:{lon:.6f}:{ts}"
    cur = con.execute(
        "INSERT OR IGNORE INTO walks (seen_key, lat, lon, ts, source) VALUES (?,?,?,?,?)",
        (key, float(lat), float(lon), ts, source),
    )
    return cur.rowcount > 0


def upsert_pushed_spot(con: sqlite3.Connection, row: dict) -> None:
    """A spot the phone made. Its ids are text, so it lives in its own table."""
    raw_lat, raw_lon = row["lat"], row["lon"]
    if isinstance(raw_lat, bool) or isinstance(raw_lon, bool):
        raise ValueError("coordinates must be numeric")
    lat, lon = float(raw_lat), float(raw_lon)
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("coordinates out of range")
    con.execute(
        "INSERT INTO spots_pushed (id, name, note, lat, lon, created, visited, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET name=excluded.name, note=excluded.note,"
        " lat=excluded.lat, lon=excluded.lon, visited=excluded.visited,"
        " updated_at=excluded.updated_at, deleted=0",
        (
            str(row["id"]),
            str(row.get("name") or ""),
            str(row.get("note") or ""),
            lat,
            lon,
            str(row.get("created") or _now()),
            row.get("visited"),
            int(row.get("updated_at", 0)),
        ),
    )


def delete_pushed_spot(con: sqlite3.Connection, spot_id: str) -> None:
    con.execute("DELETE FROM spots_pushed WHERE id=?", (str(spot_id),))


def all_spots(con: sqlite3.Connection) -> list[dict]:
    """Both kinds, newest first: the ones I made at the desk and the ones on the phone."""
    rows = [
        dict(r, source="pc")
        for r in con.execute(
            "SELECT id, name, note, lat, lon, created, visited FROM spots ORDER BY created DESC"
        ).fetchall()
    ]
    rows += [
        dict(r, source="phone")
        for r in con.execute(
            "SELECT id, name, note, lat, lon, created, visited FROM spots_pushed"
            " WHERE deleted = 0 ORDER BY created DESC"
        ).fetchall()
    ]
    return rows


def upsert_pushed_walk(con: sqlite3.Connection, row: dict) -> None:
    raw_dist = row.get("distance_m", 0)
    if isinstance(raw_dist, bool):
        raise ValueError("distance_m must be numeric")
    dist = float(raw_dist)
    if not math.isfinite(dist) or dist < 0:
        raise ValueError("invalid distance_m")
    points = row.get("points", "")
    if not isinstance(points, str):
        # the phone may send the list itself; the column holds JSON text
        points = json.dumps(points)
    con.execute(
        "INSERT INTO walks_pushed (id, day, points, distance_m, started_at, ended_at,"
        " updated_at, deleted) VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET points=excluded.points,"
        " distance_m=excluded.distance_m, updated_at=excluded.updated_at,"
        " deleted=excluded.deleted",
        (
            row["id"],
            row.get("day", ""),
            points,
            dist,
            int(row.get("started_at", 0)),
            int(row.get("ended_at", 0)),
            int(row.get("updated_at", 0)),
            1 if row.get("deleted") else 0,
        ),
    )


def pushed_walks(con: sqlite3.Connection, limit: int = 200_000) -> list[PushedWalk]:
    """Walks the phone sent, decoded. Soft-deleted walks stay gone."""
    rows = con.execute(
        "SELECT id, day, points, distance_m FROM walks_pushed"
        " WHERE deleted=0 ORDER BY started_at"
    ).fetchall()
    out: list[PushedWalk] = []
    seen = 0
    for r in rows:
        points = decode_points(r["points"])
        if not points:
            continue
        out.append(
            PushedWalk(
                str(r["id"]), r["day"] or "", points, float(r["distance_m"] or 0.0)
            )
        )
        seen += len(points)
        if seen >= limit:
            break
    return out


def walk_point_count(con: sqlite3.Connection) -> int:
    """How many walk points exist, without materialising any of them.

    Pushed walks keep their points as a JSON array, so the database can count
    the array members itself; the old path built 200k dicts to call len().
    """
    row = con.execute(
        "SELECT (SELECT COUNT(*) FROM walks) + COALESCE(("
        "  SELECT SUM(json_array_length(points)) FROM walks_pushed"
        "  WHERE deleted = 0 AND json_valid(points)), 0)"
    ).fetchone()
    return int(row[0] or 0)


def own_walk_points(con: sqlite3.Connection, limit: int = 200_000) -> list[dict]:
    rows = con.execute(
        "SELECT lat, lon, ts FROM walks ORDER BY ts LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


def walk_points(con: sqlite3.Connection, limit: int = 200_000) -> list[dict]:
    """Both walks: imported feet and the walks the phone pushed."""
    out = own_walk_points(con, limit)
    for walk in pushed_walks(con, limit):
        out.extend({"lat": lat, "lon": lon, "ts": walk.day} for lat, lon in walk.points)
    return out[:limit]
