"""Fictional map data: Alderwick, a made-up town used only for this demo.

All people, place names, coordinates and walk points are invented.
"""
from __future__ import annotations

import random
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import config, db

PEOPLE = ("alder", "birch", "cedar", "dune")
PLACES = (
    ("Alderwick Green", 0.030, 0.030),
    ("Bracken Hill", 0.055, 0.025),
    ("Foglight Park", 0.025, 0.060),
    ("Copper Quay", 0.065, 0.068),
    ("Larkspur Market", 0.045, 0.047),
)
WALK_START = (0.020, 0.020)
WALK_STEP = 0.002


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_pin_store(path: Path, *, now: float | None = None) -> Path:
    """Create the fictional pin store with fresh, stale, guess and unplaced rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    now = time.time() if now is None else now
    base = datetime.fromtimestamp(now, tz=UTC)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE items (
            item_id TEXT PRIMARY KEY,
            person TEXT,
            posted_at TEXT,
            lat REAL,
            lon REAL,
            place TEXT,
            confidence REAL,
            how TEXT,
            caption TEXT,
            thumbnail TEXT,
            tagged TEXT,
            source TEXT
        );
        """
    )
    rows = [
        ("p1", "alder", _iso(base - timedelta(days=2)), 0.030, 0.030, "Alderwick Green",
         0.92, "sign", "fictional bench with a good view", "", '["friend"]', "post"),
        ("p2", "birch", _iso(base - timedelta(days=5)), 0.055, 0.025, "Bracken Hill",
         0.71, "ocr", "invented hilltop marker", "", "[]", "post"),
        ("p3", "cedar", _iso(base - timedelta(days=12)), 0.025, 0.060, "Foglight Park",
         0.34, "guess", "fictional low-confidence guess", "", "[]", "post"),
        ("p4", "alder", _iso(base - timedelta(days=90)), 0.045, 0.047, "Larkspur Market",
         0.88, "tag", "old fictional market photo", "", "[]", "post"),
        ("p5", "dune", _iso(base - timedelta(days=1)), None, None, "",
         0.90, "sign", "no coordinate: must never become a pin", "", "[]", "post"),
    ]
    con.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


def ensure_demo_data(home: Path | None = None, *, now: float | None = None) -> Path:
    """Seed idempotently into `home` and return the data directory."""
    home = Path(home) if home else config.HOME
    home.mkdir(parents=True, exist_ok=True)
    config.HOME = home
    config.DB_PATH = home / "mymaps.db"
    config.PIN_STORE = home / "pins.db"
    config.FOG_PATH = home / "fog.png"
    make_pin_store(config.PIN_STORE, now=now)
    con = db.connect(config.DB_PATH)
    now = time.time() if now is None else now
    # deterministic fictional spots and a short walk
    if not db.spots(con):
        db.add_spot(con, 0.031, 0.031, "Alderwick bench", "fictional shade, quiet")
        db.add_spot(con, 0.060, 0.069, "Copper Quay rail", "fictional ferry view")
    if not db.walk_points(con):
        rng = random.Random(7)
        lat, lon = WALK_START
        t0 = datetime.fromtimestamp(now - 3600, tz=UTC)
        for i in range(60):
            lat += WALK_STEP * (0.6 + 0.4 * rng.random())
            lon += WALK_STEP * (0.5 + 0.5 * rng.random())
            ts = _iso(t0 + timedelta(seconds=i * 15))
            db.add_walk_point(con, round(lat, 5), round(lon, 5), ts, "demo_seed")
    con.commit()
    con.close()
    return home


def bbox_for_pins(pin_list: list[dict], points: list[dict]) -> tuple[float, float, float, float]:
    """Visible bounds around fictional data, falling back to the town box."""
    coords = [(p["lat"], p["lon"]) for p in pin_list] + [
        (p["lat"], p["lon"]) for p in points
    ]
    if not coords:
        return config.BBOX
    lats = [c[0] for c in coords]
    lons = [c[1] for c in coords]
    pad = 0.015
    west = max(-180.0, min(lons) - pad)
    east = min(180.0, max(lons) + pad)
    south = max(-85.0, min(lats) - pad)
    north = min(85.0, max(lats) + pad)
    return (round(west, 4), round(south, 4), round(east, 4), round(north, 4))
