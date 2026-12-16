"""Read-only view of the Instagram store the map borrows.

insta_map writes the SQLite file; this module only ever opens it read-only and
parses rows into dataclasses at the boundary. The story_radar files live in
stories.py, but are re-exported here so callers have one import.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import clock, config
from .filecache import load_json, stamp
from .stories import (
    Story,
    cluster_alerts,
    dossier,
    ledger,
    now_ts,
    taste_map,
    thumb_url,
    vault_excerpt,
    watchlist,
)

__all__ = [
    "PLACED_SOURCES",
    "Edge",
    "Item",
    "Person",
    "Story",
    "cluster_alerts",
    "dossier",
    "edges",
    "items",
    "ledger",
    "load_json",
    "now_ts",
    "people",
    "stamp",
    "taste_map",
    "thumb_url",
    "vault_excerpt",
    "watchlist",
    "zones",
]

#: item sources that mean "they were physically here", for the radar
PLACED_SOURCES = ("post", "tagged", "highlight", "story")


@dataclass(frozen=True)
class Item:
    item_id: str
    person: str
    source: str
    posted_at: str
    ts: float | None
    lat: float | None
    lon: float | None
    place: str
    confidence: float
    thumbnail: str
    caption: str


@dataclass(frozen=True)
class Person:
    username: str
    full_name: str
    is_watchlist: bool
    follower_count: int | None
    profile_pic: str


@dataclass(frozen=True)
class Edge:
    a: str
    b: str
    kind: str
    confidence: float
    confirmed: bool
    item_count: int


_ITEMS_CACHE: dict[str, tuple[tuple[int, ...], list[Item]]] = {}
_PEOPLE_CACHE: dict[str, tuple[tuple[int, ...], dict[str, Person]]] = {}
_EDGES_CACHE: dict[str, tuple[tuple[int, ...], list[Edge]]] = {}


def _store_stamp(path: Path) -> tuple[int, ...] | None:
    """Main file plus its -wal: in WAL mode a write may not touch the main file."""
    main = stamp(path)
    if main is None:
        return None
    wal = stamp(Path(f"{path}-wal")) or (0, 0)
    return (main[0], main[1], wal[0], wal[1])


def _connect(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return None
    con.row_factory = sqlite3.Row
    return con


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _num(value: object, default: float | None = 0.0) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    return default


def items(path: Path | None = None) -> list[Item]:
    """Every collected media row, placed or not, parsed once per store change."""
    store = Path(path or config.INSTA_STORE)
    current = _store_stamp(store)
    if current is None:
        return []
    key = str(store)
    hit = _ITEMS_CACHE.get(key)
    if hit and hit[0] == current:
        return hit[1]
    con = _connect(store)
    if con is None:
        return []
    try:
        cols = _columns(con, "items")
        source = "source" if "source" in cols else "'post' AS source"
        rows = con.execute(
            "SELECT item_id, person, posted_at, lat, lon, place, confidence,"
            f" thumbnail, caption, {source} FROM items"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out = []
    for row in rows:
        out.append(
            Item(
                item_id=str(row["item_id"]),
                person=str(row["person"] or ""),
                source=str(row["source"] or "post"),
                posted_at=str(row["posted_at"] or ""),
                ts=clock.epoch(row["posted_at"]),
                lat=_num(row["lat"], None) if row["lat"] is not None else None,
                lon=_num(row["lon"], None) if row["lon"] is not None else None,
                place=str(row["place"] or ""),
                confidence=float(row["confidence"] or 0.0),
                thumbnail=str(row["thumbnail"] or ""),
                caption=str(row["caption"] or ""),
            )
        )
    _ITEMS_CACHE[key] = (current, out)
    return out


def people(path: Path | None = None) -> dict[str, Person]:
    """Who is who, including the watchlist flag the app never invents itself."""
    store = Path(path or config.INSTA_STORE)
    current = _store_stamp(store)
    if current is None:
        return {}
    key = str(store)
    hit = _PEOPLE_CACHE.get(key)
    if hit and hit[0] == current:
        return hit[1]
    con = _connect(store)
    if con is None:
        return {}
    try:
        rows = con.execute(
            "SELECT username, full_name, is_watchlist, follower_count, profile_pic"
            " FROM people"
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        con.close()
    out = {
        str(row["username"]): Person(
            username=str(row["username"]),
            full_name=str(row["full_name"] or ""),
            is_watchlist=bool(row["is_watchlist"]),
            follower_count=(
                int(row["follower_count"])
                if row["follower_count"] is not None
                else None
            ),
            profile_pic=str(row["profile_pic"] or ""),
        )
        for row in rows
    }
    _PEOPLE_CACHE[key] = (current, out)
    return out


def edges(path: Path | None = None) -> list[Edge]:
    """The tag/coframe/follow graph, with each edge's evidence weight."""
    store = Path(path or config.INSTA_STORE)
    current = _store_stamp(store)
    if current is None:
        return []
    key = str(store)
    hit = _EDGES_CACHE.get(key)
    if hit and hit[0] == current:
        return hit[1]
    con = _connect(store)
    if con is None:
        return []
    try:
        rows = con.execute(
            "SELECT a, b, kind, confidence, confirmed, items FROM edges"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out = []
    for row in rows:
        try:
            evidence = json.loads(row["items"] or "[]")
        except ValueError:
            evidence = []
        out.append(
            Edge(
                a=str(row["a"]),
                b=str(row["b"]),
                kind=str(row["kind"] or ""),
                confidence=float(row["confidence"] or 0.0),
                confirmed=bool(row["confirmed"]),
                item_count=len(evidence) if isinstance(evidence, list) else 0,
            )
        )
    _EDGES_CACHE[key] = (current, out)
    return out


def zones(path: Path | None = None) -> list[dict]:
    """Saved zones the collector drew, in the shape the phone's WireZone wants."""
    store = Path(path or config.INSTA_STORE)
    con = _connect(store)
    if con is None:
        return []
    try:
        rows = con.execute(
            "SELECT zone_id, name, lat, lon, radius_m, created_at FROM zones"
            " WHERE retired = 0"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out = []
    for row in rows:
        created = clock.epoch(row["created_at"]) or 0
        out.append(
            {
                "id": str(row["zone_id"]),
                "name": str(row["name"] or ""),
                "lat": float(row["lat"]),
                "lon": float(row["lon"]),
                "radius_m": float(row["radius_m"] or 0.0),
                "enabled": True,
                "updated_at": int(created),
                "deleted": False,
            }
        )
    return out
