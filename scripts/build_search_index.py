"""Build the place index the map searches against.

One pass over an OSM extract, keeping only what a person types into a search box:
named places, named venues, named areas (ways and relations, not just nodes),
and street addresses. Opening hours and postcodes are kept in their own columns
so the phone never has to parse prose out of a search result.

The result is a small SQLite FTS5 file the server answers from, so search never
touches the network. It is written to a temp file and swapped in atomically.

    python3 scripts/build_search_index.py London.osm.pbf
    python3 scripts/build_search_index.py            # find one in the current directory
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

import osmium

#: what a venue is, in words a person would recognise
KIND_WORDS = {
    "restaurant": "restaurant", "cafe": "cafe", "pub": "pub", "bar": "bar",
    "fast_food": "takeaway", "supermarket": "supermarket", "convenience": "shop",
    "bakery": "bakery", "pharmacy": "pharmacy", "hospital": "hospital",
    "clinic": "clinic", "doctors": "doctors", "dentist": "dentist",
    "school": "school", "college": "college", "university": "university",
    "library": "library", "bank": "bank", "atm": "cash machine",
    "fuel": "petrol station", "parking": "car park", "bus_station": "bus station",
    "railway": "station", "train_station": "station", "place_of_worship": "place of worship",
    "gym": "gym", "cinema": "cinema", "theatre": "theatre", "museum": "museum",
    "hotel": "hotel", "hostel": "hostel", "post_office": "post office",
    "police": "police", "fire_station": "fire station", "marketplace": "market",
    "park": "park", "playground": "playground", "sports_centre": "sports centre",
    "swimming_pool": "pool", "hairdresser": "hairdresser", "laundry": "laundry",
    "hardware": "hardware shop", "butcher": "butcher", "greengrocer": "greengrocer",
    "clothes": "clothes shop", "electronics": "electronics", "furniture": "furniture shop",
}

PLACE_WORDS = {
    "city": "city", "town": "town", "village": "village", "suburb": "area",
    "neighbourhood": "area", "quarter": "area", "locality": "area",
    "hamlet": "village", "borough": "borough",
}

#: the tag keys that make a named thing a searchable venue
VENUE_KEYS = ("amenity", "shop", "tourism", "leisure", "office", "healthcare", "railway")

#: named railway junk that is not a place a person searches for
RAILWAY_SKIP = {
    "signal", "switch", "crossing", "level_crossing", "platform", "buffer_stop",
    "milestone", "razed", "abandoned", "disused", "construction", "proposed",
    "tram_level_crossing", "derail", "site",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS places (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL,
    kind     TEXT NOT NULL,
    lat      REAL NOT NULL,
    lon      REAL NOT NULL,
    detail   TEXT NOT NULL DEFAULT '',
    hours    TEXT NOT NULL DEFAULT '',
    postcode TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS places_kind ON places(kind);
CREATE VIRTUAL TABLE IF NOT EXISTS places_fts USING fts5(
    name, detail, content='places', content_rowid='id'
);
"""

#: candidate roots for an extract, cheapest first; never walk the whole of /data
DISCOVERY_ROOTS = (".",)
MIN_PBF_BYTES = 1_000_000  # a git-lfs pointer is ~200 bytes


def describe(tags) -> tuple[str, str, str, str] | None:
    """(name, kind, detail, postcode) for a tagged thing, or None if unnamed."""
    name = tags.get("name")
    if not name:
        return None
    postcode = tags.get("addr:postcode", "")
    street = " ".join(
        part for part in (tags.get("addr:housenumber"), tags.get("addr:street")) if part
    )
    place = tags.get("place")
    if place in PLACE_WORDS:
        return name, PLACE_WORDS[place], tags.get("is_in", "") or street, postcode
    for key in VENUE_KEYS:
        value = tags.get(key)
        if not value or (key == "railway" and value in RAILWAY_SKIP):
            continue
        word = KIND_WORDS.get(value, value.replace("_", " "))
        return name, word, street, postcode
    if tags.get("addr:housenumber") and tags.get("addr:street"):
        return f"{tags['addr:housenumber']} {tags['addr:street']}", "address", "", postcode
    return None


class Collector(osmium.SimpleHandler):
    def __init__(self, con: sqlite3.Connection, batch: int = 5000):
        super().__init__()
        self.con = con
        self.rows: list[tuple] = []
        self.batch = batch
        self.count = 0

    def _add(self, tags, lat: float, lon: float) -> None:
        described = describe(tags)
        if described is None or not lat or not lon:
            return
        name, kind, detail, postcode = described
        self.rows.append((
            name[:120], kind[:60], lat, lon, detail[:160],
            str(tags.get("opening_hours", ""))[:120], str(postcode)[:16],
        ))
        self.count += 1
        if len(self.rows) >= self.batch:
            self.flush()

    def flush(self) -> None:
        if not self.rows:
            return
        self.con.executemany(
            "INSERT INTO places (name, kind, lat, lon, detail, hours, postcode)"
            " VALUES (?,?,?,?,?,?,?)",
            self.rows,
        )
        self.con.commit()
        self.rows.clear()

    def node(self, n) -> None:
        location = n.location
        if location.valid():
            self._add(n.tags, location.lat, location.lon)

    def area(self, a) -> None:
        point = area_centroid(a)
        if point is not None:
            self._add(a.tags, point[0], point[1])


def _valid(location) -> bool:
    try:
        return bool(location.valid())
    except (RuntimeError, ValueError):
        return False


def _node_point(node) -> tuple[float, float] | None:
    try:
        location = node.location
    except (RuntimeError, ValueError):
        return None
    return (location.lat, location.lon) if _valid(location) else None


def area_centroid(area) -> tuple[float, float] | None:
    """Middle of an area's outer rings. Areas carry no coordinate of their own."""
    points = []
    try:
        for ring in area.outer_rings():
            for node in ring:
                point = _node_point(node)
                if point is not None:
                    points.append(point)
    except (RuntimeError, ValueError, TypeError):
        return None
    if not points:
        return None
    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def _candidates(root: str, max_depth: int):
    """london*.osm.pbf under a root, case-insensitively, without walking forever."""
    base = Path(root)
    if not base.is_dir():
        return
    for current, dirs, files in os.walk(base):
        depth = len(Path(current).relative_to(base).parts)
        if depth >= max_depth:
            dirs[:] = []
        for name in files:
            lowered = name.lower()
            if lowered.startswith("london") and lowered.endswith(".osm.pbf"):
                yield Path(current) / name


def find_pbf(roots: tuple[str, ...] = DISCOVERY_ROOTS) -> Path | None:
    """The biggest real london*.osm.pbf under /data, or None. Pointers skipped."""
    found: list[Path] = []
    for root in roots:
        found += list(_candidates(root, 4))
    if not found:
        found += list(_candidates("/data", 3))
    real = []
    for path in found:
        try:
            if path.stat().st_size >= MIN_PBF_BYTES:
                real.append(path)
        except OSError:
            continue
    if not real:
        return None
    return max(real, key=lambda p: p.stat().st_size)


def build(pbf: str, db_path: str) -> dict:
    """Index into a temp file, then swap it in. A reader never sees a half build."""
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    started = time.time()
    try:
        collector = Collector(con)
        collector.apply_file(pbf, locations=True)
        collector.flush()
        con.executescript(
            "INSERT INTO places_fts(rowid, name, detail) SELECT id, name, detail FROM places;"
        )
        con.commit()
        rows = con.execute("SELECT COUNT(*) FROM places").fetchone()[0]
    finally:
        con.close()
    os.replace(tmp, target)
    return {
        "places": rows,
        "seconds": round(time.time() - started, 1),
        "db": str(target),
        "size_mb": round(os.path.getsize(target) / 1e6, 1),
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pbf", nargs="?")
    ap.add_argument("--out", default=str(Path(os.environ.get("MYMAPS_HOME", Path.home() / ".local/share/my-maps")) / "search.db"))
    args = ap.parse_args(argv)
    pbf = args.pbf
    if not pbf:
        found = find_pbf()
        if found is None:
            print("no london*.osm.pbf under /data", file=sys.stderr)
            return 1
        pbf = str(found)
    print(f"indexing {pbf} -> {args.out}", flush=True)
    print(build(pbf, args.out), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
