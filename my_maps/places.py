"""Spatial lookups over the local OSM search index: distance, bbox, naming.

The query side lives in places_search, re-exported here for one public door.
"""

from __future__ import annotations

import math
import os
import sqlite3
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from .offline import offline_places
from .routing import route, router_ready

if TYPE_CHECKING:
    from .places_search import fts_match, normalize_postcode, postcode_search, search

__all__ = [
    "bbox_places",
    "distance_m",
    "ensure_lat_lon_index",
    "fts_match",
    "kinds_for",
    "nearest_by_kind",
    "normalize_postcode",
    "offline_places",
    "postcode_search",
    "reverse_geocode",
    "route",
    "router_ready",
    "search",
]

from .config import HOME

SEARCH_DB = Path(os.environ.get("MYMAPS_SEARCH_DB", HOME / "search.db"))

#: what a friendly search chip means in the index's own vocabulary
KIND_CHIPS = {
    "coffee": ("cafe", "coffee shop"),
    "food": ("restaurant", "fast food", "fast_food", "pub", "bar", "bakery"),
    "tube": ("station", "subway entrance", "subway_entrance", "halt"),
    "station": ("station", "subway entrance", "subway_entrance", "halt"),
    "park": ("park", "garden"),
    "gym": ("fitness centre", "fitness_centre", "sports centre", "sports_centre"),
    "shop": ("supermarket", "convenience", "mall", "shopping centre"),
}

LAT_DEG_M = 111_320.0  #: a degree of latitude; longitude shrinks with cos(lat)
BBOX_RADII_M = (1_000.0, 3_000.0, 8_000.0, 25_000.0)
REVERSE_NEAR_M = 120.0
REVERSE_AREA_M = 2_500.0
STREET_KINDS = frozenset(
    {"street", "road", "residential", "footway", "pedestrian", "path", "address"}
)
AREA_REVERSE_KINDS = (
    "area",
    "town",
    "borough",
    "suburb",
    "neighbourhood",
    "village",
    "city",
)
_INDEX_STATE: dict[str, bool] = {}
_INDEX_LOCK = threading.Lock()


def kinds_for(kind: str | None) -> tuple[str, ...] | None:
    """The index kinds behind a chip, or None when the chip is unknown."""
    if not kind:
        return None
    return KIND_CHIPS.get(kind.strip().lower())


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Metres between two points, good enough for a map at walking scale."""
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = p2 - p1
    dlon = math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(max(0.0, min(1.0, h))))


def _connect(path: Path | None) -> sqlite3.Connection | None:
    target = Path(path or SEARCH_DB)
    if not target.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{target}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error:
        return None
    con.row_factory = sqlite3.Row
    return con


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _field(row, name: str):
    """An optional column: an older index simply has no value for it."""
    try:
        return row[name]
    except (IndexError, KeyError, TypeError):
        return None


def _shape(rows, near: tuple[float, float] | None, limit: int) -> list[dict]:
    out = []
    for r in rows:
        dist = None
        if near:
            dist = round(distance_m(near[0], near[1], r["lat"], r["lon"]))
        out.append(
            {
                "name": r["name"],
                "kind": r["kind"],
                "lat": r["lat"],
                "lon": r["lon"],
                "detail": r["detail"],
                "hours": _field(r, "hours") or "",
                "postcode": _field(r, "postcode") or "",
                "distance_m": dist,
            }
        )
    if near:
        out.sort(key=lambda item: (item["distance_m"] is None, item["distance_m"] or 0))
    return out[: max(1, min(200, limit))]


def _extra_columns(con: sqlite3.Connection, alias: str = "") -> str:
    """Select-list suffix for the optional columns a newer index carries."""
    cols = _columns(con, "places")
    prefix = f"{alias}." if alias else ""
    return "".join(
        f", {prefix}{name}" for name in ("hours", "postcode") if name in cols
    )


def _kind_clause(kinds: tuple[str, ...] | None) -> tuple[str, tuple]:
    if not kinds:
        return "", ()
    marks = ",".join("?" for _ in kinds)
    return f" AND kind IN ({marks})", tuple(kinds)


def _bbox(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    """south, west, north, east around a point; longitude guard at the poles."""
    dlat = radius_m / LAT_DEG_M
    dlon = radius_m / (LAT_DEG_M * max(0.15, math.cos(math.radians(lat))))
    return lat - dlat, lon - dlon, lat + dlat, lon + dlon


def ensure_lat_lon_index(con=None) -> bool:
    """Create the spatial index if writable; a read-only archive just says no."""
    if isinstance(con, sqlite3.Connection):
        try:
            con.execute("CREATE INDEX IF NOT EXISTS places_lat_lon ON places(lat, lon)")
            con.commit()
            return True
        except sqlite3.Error:
            return False
    target = Path(con or SEARCH_DB)
    key = str(target)
    with _INDEX_LOCK:
        if key in _INDEX_STATE:
            return _INDEX_STATE[key]
    created = False
    if target.exists():
        try:
            raw = sqlite3.connect(target, timeout=5)
            try:
                raw.execute(
                    "CREATE INDEX IF NOT EXISTS places_lat_lon ON places(lat, lon)"
                )
                raw.commit()
                created = True
            finally:
                raw.close()
        except sqlite3.Error:
            created = False
    with _INDEX_LOCK:
        _INDEX_STATE[key] = created
    return created


def nearest_by_kind(
    kinds: tuple[str, ...],
    near: tuple[float, float],
    limit: int,
    db: Path | None = None,
) -> list[dict]:
    """No search words, just 'coffee near me': every match, closest first."""
    if not kinds:
        return []
    con = _connect(db)
    if con is None:
        return []
    ensure_lat_lon_index(db)
    clause, params = _kind_clause(kinds)
    extra = _extra_columns(con)
    rows: list = []
    try:
        for radius in BBOX_RADII_M:
            south, west, north, east = _bbox(near[0], near[1], radius)
            rows = con.execute(
                f"SELECT name, kind, lat, lon, detail{extra} FROM places"
                f" WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?{clause}"
                " LIMIT ?",
                (south, north, west, east, *params, max(1, limit) * 40),
            ).fetchall()
            if len(rows) >= max(1, min(200, limit)):
                break
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    return _shape(rows, near, limit)


def _nearby_rows(
    con, lat: float, lon: float, radius_m: float, extra: str, kinds=None
) -> list:
    south, west, north, east = _bbox(lat, lon, radius_m)
    clause, params = _kind_clause(tuple(kinds) if kinds else None)
    return con.execute(
        f"SELECT name, kind, lat, lon, detail{extra} FROM places"
        " WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? AND name <> ''"
        f"{clause}",
        (south, north, west, east, *params),
    ).fetchall()


def _closest(rows, lat: float, lon: float):
    """The nearest row by real distance, with that distance."""
    best, best_m = None, math.inf
    for row in rows:
        metres = distance_m(lat, lon, row["lat"], row["lon"])
        if metres < best_m:
            best, best_m = row, metres
    return (best, best_m) if best is not None else (None, math.inf)


def reverse_geocode(lat: float, lon: float, db: Path | None = None) -> dict:
    """Name the ground under a dropped pin: street, area, postcode."""
    empty = {
        "label": None,
        "street": "",
        "area": "",
        "postcode": "",
        "kind": "",
        "lat": lat,
        "lon": lon,
        "distance_m": None,
    }
    con = _connect(db)
    if con is None:
        return empty
    ensure_lat_lon_index(db)
    try:
        best, best_m = _closest(
            _nearby_rows(con, lat, lon, REVERSE_NEAR_M * 2, _extra_columns(con)),
            lat,
            lon,
        )
        area_rows = _nearby_rows(con, lat, lon, REVERSE_AREA_M, "", AREA_REVERSE_KINDS)
    except sqlite3.Error:
        return empty
    finally:
        con.close()
    nearest_named = best if best is not None and best_m <= REVERSE_NEAR_M else None
    area_best, area_m = _closest(area_rows, lat, lon)
    area = (
        area_best["name"] if area_best is not None and area_m <= REVERSE_AREA_M else ""
    )
    street = ""
    if nearest_named is not None and str(nearest_named["kind"] or "") in STREET_KINDS:
        street = str(nearest_named["name"] or "")
    if street:
        label = f"at {street}"[:80]
    elif nearest_named is not None:
        label = f"near {nearest_named['name']}"[:80]
    else:
        label = f"in {area}"[:80] if area else None
    return {
        "label": label,
        "street": street,
        "area": area,
        "postcode": (
            str(_field(nearest_named, "postcode") or "") if nearest_named else ""
        ),
        "kind": str(nearest_named["kind"] or "") if nearest_named else "",
        "lat": lat,
        "lon": lon,
        "distance_m": round(best_m) if nearest_named is not None else None,
    }


def bbox_places(
    south: float,
    west: float,
    north: float,
    east: float,
    kind: str = "",
    limit: int = 60,
    db: Path | None = None,
) -> list[dict]:
    """Every place inside a screen's bounds, closest to the middle first."""
    for label, value in (
        ("south", south),
        ("west", west),
        ("north", north),
        ("east", east),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{label} must be a number")
        if not math.isfinite(float(value)):
            raise ValueError(f"{label} must be finite")
    if south > north or west > east:
        raise ValueError("bbox must be south,west,north,east")
    limit = max(1, min(200, limit))
    kinds = kinds_for(kind) or ((kind.strip().lower(),) if kind.strip() else None)
    clauses = ["lat BETWEEN ? AND ?", "lon BETWEEN ? AND ?"]
    params: list = [south, north, west, east]
    if kinds:
        clauses.append(f"kind IN ({','.join('?' for _ in kinds)})")
        params.extend(kinds)
    con = _connect(db)
    if con is None:
        return []
    try:
        extra = _extra_columns(con)
        rows = con.execute(
            f"SELECT name, kind, lat, lon, detail{extra} FROM places"
            f" WHERE {' AND '.join(clauses)} LIMIT ?",
            (*params, limit * 8),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    centre = ((south + north) / 2, (west + east) / 2)
    return _shape(rows, centre, limit)


_SEARCH_EXPORTS = frozenset({"fts_match", "normalize_postcode", "postcode_search", "search"})


def __getattr__(name: str):
    if name in _SEARCH_EXPORTS:
        from . import places_search

        return getattr(places_search, name)
    raise AttributeError(name)
