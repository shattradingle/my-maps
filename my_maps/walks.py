"""My own footsteps: GPS points from the phone, and what they cover.

Two layers come out of this: the walk lines (where I went) and the coverage grid
(everywhere I have not been is dimmed — fog of war). The source is zero_loc's
phone history, which is empty until that app is running on the phone; a GPX file
works too, so the layer is not blocked on it.
"""

from __future__ import annotations

import math
import sqlite3
import time
from pathlib import Path
from xml.etree import ElementTree

from . import clock, config, db


def import_zero_loc(con: sqlite3.Connection, path: Path | None = None) -> int:
    """Pull points out of zero_loc's store. Returns how many were new."""
    path = path or config.LOC_STORE
    if not path.exists():
        return 0
    try:
        src = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        rows = src.execute(
            "SELECT ts_ms, lat, lon FROM points ORDER BY ts_ms"
        ).fetchall()
        src.close()
    except sqlite3.Error:
        return 0
    added = 0
    for ts_ms, lat, lon in rows:
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts_ms / 1000))
        if db.add_walk_point(con, lat, lon, ts, "zero_loc"):
            added += 1
    con.commit()
    return added


def import_gpx(con: sqlite3.Connection, path: Path) -> int:
    """Track points from any GPX export (Google Takeout, OsmAnd, a watch)."""
    try:
        root = ElementTree.parse(path).getroot()
    except (ElementTree.ParseError, OSError):
        return 0
    added = 0
    for el in root.iter():
        if not el.tag.endswith("trkpt") and not el.tag.endswith("wpt"):
            continue
        lat, lon = el.get("lat"), el.get("lon")
        if lat is None or lon is None:
            continue
        ts = ""
        for child in el:
            if child.tag.endswith("time") and child.text:
                ts = child.text.strip()
        if not ts:
            ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if db.add_walk_point(con, float(lat), float(lon), ts, "gpx"):
            added += 1
    con.commit()
    return added


def coverage(points: list[dict], cell_m: float = 120.0) -> list[dict]:
    """Every cell I have actually walked, so the map can grey out the rest."""
    if not points:
        return []
    lat0 = points[0]["lat"]
    dlat = cell_m / 111_320.0
    dlon = cell_m / (111_320.0 * max(0.2, math.cos(math.radians(lat0))))
    cells: dict[tuple[int, int], dict] = {}
    for p in points:
        key = (round(p["lat"] / dlat), round(p["lon"] / dlon))
        c = cells.setdefault(key, {"lat": 0.0, "lon": 0.0, "n": 0})
        c["lat"] += p["lat"]
        c["lon"] += p["lon"]
        c["n"] += 1
    return [
        {"lat": round(c["lat"] / c["n"], 5), "lon": round(c["lon"] / c["n"], 5),
         "n": c["n"]}
        for c in cells.values()
    ]


def thin(points: list[dict], max_points: int = 8000) -> list[dict]:
    """Keep the phone's payload small: same shape of line, fewer vertices."""
    if len(points) <= max_points:
        return points
    step = math.ceil(len(points) / max_points)
    return points[::step]


#: a walk breaks into a new segment at these limits, so a train ride does not
#: draw a straight line through every street between two stations
GAP_S = 600.0
STEP_M = 400.0


def _distance_m(a: dict, b: dict) -> float:
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat = p2 - p1
    dlon = math.radians(b["lon"] - a["lon"])
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    return 2 * 6_371_000.0 * math.asin(math.sqrt(h))


def segments(points: list[dict]) -> list[list[dict]]:
    """Cut imported points wherever time or distance jumps."""
    out: list[list[dict]] = []
    current: list[dict] = []
    previous: dict | None = None
    for point in points:
        ts = clock.epoch(point.get("ts"))
        broke = previous is not None and (
            (ts is not None and previous.get("ts") is not None
             and abs(ts - previous["ts"]) > GAP_S)
            or _distance_m(previous, point) > STEP_M
        )
        if broke and current:
            out.append(current)
            current = []
        current.append(point)
        previous = {"lat": point["lat"], "lon": point["lon"], "ts": ts}
    if current:
        out.append(current)
    return out


def geojson(points: list[dict], pushed: list[db.PushedWalk] | None = None) -> dict:
    """A LineString per continuous stretch, plus one per walk the phone pushed."""
    features = []
    for segment in segments(points):
        if len(segment) < 2:
            continue
        features.append({
            "type": "Feature",
            "geometry": {"type": "LineString",
                         "coordinates": [[p["lon"], p["lat"]] for p in segment]},
            "properties": {"kind": "walk"},
        })
    for walk in pushed or []:
        if len(walk.points) < 2:
            continue
        features.append({
            "type": "Feature",
            "geometry": {"type": "LineString",
                         "coordinates": [[lon, lat] for lat, lon in walk.points]},
            "properties": {"kind": "phone", "id": walk.id, "day": walk.day},
        })
    return {"type": "FeatureCollection", "features": features}
