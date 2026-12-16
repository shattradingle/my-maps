"""Friend-room shapes, migrations and boundary parsing. Pure, no requests."""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import config
from .friends_motion import clean_motion
from .friends_schema import MIGRATED_COLUMNS, SCHEMA

#: ~90m cells at London latitude. Walking unlocks a cell plus its four neighbours
#: so a clean corridor does not look like a dashed line.
FOG_LON_SCALE, FOG_LAT_SCALE = 800, 1200
FOG_MAX_ACCURACY_M = 100.0
FOG_WALK_SPEED = 8.0
DEVICE_MAX = 128
FOG_STILL_SPEED = 0.8
FOG_STEP_M = 35.0
DWELL_RESET_M = 120.0
#: indoors GPS jitter bounces 30-60m, so two people in one pub must still pair
LINKUP_M = 110.0
#: a 14-minute-old dot is history, not a person standing next to you
LINKUP_SYNC_S = 300
#: past this the meetup is over even if both dots still sit on the map
LINKUP_SEPARATED_M = 200.0
LINKUP_FRESH_S = 900
LINKUP_WINDOW_S = 1200
#: two weeks of breadcrumbs makes a per-day timeline possible; the fog keeps
#: the long shape anyway, so this is still a bounded table
PING_RETENTION_S = 14 * 24 * 3600

COLORS = ("#38BDF8", "#F472B6", "#A3E635", "#FBBF24", "#C084FC", "#FB7185")
COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_TRUE_WORDS = frozenset({"true", "1", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "0", "no", "off", ""})
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
NAME_MAX, EMOJI_MAX, STATUS_MAX, NOTE_MAX, TEXT_MAX = 32, 16, 80, 240, 120


class BadInvite(Exception):
    """The invite code does not match any room."""


@dataclass(frozen=True)
class Room:
    id: str
    name: str
    invite_code_hash: str
    invite_code_hint: str
    created_at: int


@dataclass(frozen=True)
class Member:
    id: str
    room_id: str
    name: str
    emoji: str
    color: str
    lat: float | None = None
    lon: float | None = None
    accuracy_m: float | None = None
    speed_mps: float | None = None
    heading: float | None = None
    battery_pct: int | None = None
    charging: int | None = None
    battery_updated_at: int | None = None
    motion: str | None = None
    place_name: str | None = None
    arrived_at: int | None = None
    status_text: str | None = None
    ghost_mode: int = 0
    updated_at: int | None = None
    device_id: str | None = None
    left_at: int | None = None

    def as_dict(self, hide: bool = False) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "emoji": self.emoji,
            "color": self.color,
            "ghost_mode": bool(self.ghost_mode),
            "status_text": self.status_text,
            "battery_pct": self.battery_pct,
            "battery_updated_at": self.battery_updated_at,
            "charging": self.charging,
            "motion": self.motion,
            "updated_at": self.updated_at,
            "arrived_at": self.arrived_at,
            "place_name": self.place_name,
            "lat": self.lat,
            "lon": self.lon,
            "accuracy_m": self.accuracy_m,
            "speed_mps": self.speed_mps,
            "heading": self.heading,
        }
        if hide:
            # a ghost keeps its dot on the map but never its position or habits
            hidden = (
                "lat", "lon", "accuracy_m", "speed_mps", "heading",
                "place_name", "arrived_at", "motion", "battery_pct",
                "battery_updated_at", "charging", "updated_at",
            )  # fmt: skip
            for key in hidden:
                data[key] = None
        return data


@dataclass(frozen=True)
class Bump:
    id: str
    room_id: str
    from_id: str
    to_id: str
    emoji: str
    text: str
    lat: float | None
    lon: float | None
    created_at: int


@dataclass(frozen=True)
class PingInput:
    """One location fix, already parsed and bounded at the HTTP boundary."""

    lat: float
    lon: float
    accuracy_m: float | None = None
    speed_mps: float | None = None
    heading: float | None = None
    battery_pct: int | None = None
    charging: bool | None = None
    motion: str | None = None
    status_text: str | None = None
    ghost_mode: bool | None = None
    place_name: str | None = None

    @classmethod
    def from_body(cls, body: dict) -> PingInput:
        """Never let a raw request dict reach the store."""
        if not isinstance(body, dict):
            raise TypeError("body must be a json object")
        lat, lon = clean_point(body.get("lat"), body.get("lon"))
        charging, ghost = body.get("charging"), body.get("ghost_mode")
        return cls(
            lat=lat,
            lon=lon,
            accuracy_m=ranged(body.get("accuracy_m"), "accuracy_m", 0, 1_000_000),
            speed_mps=ranged(body.get("speed_mps"), "speed_mps", 0, 1_000),
            heading=ranged(body.get("heading"), "heading", 0, 360),
            battery_pct=ranged(
                body.get("battery_pct"), "battery_pct", 0, 100, integer=True
            ),
            charging=None if charging is None else clean_bool(charging, "charging"),
            motion=clean_motion(body.get("motion")) or None,
            status_text=trim(body.get("status_text"), STATUS_MAX) or None,
            ghost_mode=None if ghost is None else clean_bool(ghost, "ghost_mode"),
            place_name=trim(body.get("place_name"), 80) or None,
        )


def db_path() -> Path:
    return Path(os.environ.get("MYMAPS_FRIENDS_DB") or config.HOME / "friends.db")


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    target = Path(path) if path else db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(target, timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.executescript(SCHEMA)
    _migrate(con)
    con.commit()
    return con


def _migrate(con: sqlite3.Connection) -> None:
    """Old friend DBs predate these columns; every add must be idempotent.

    Indexes on a migrated column live here, after its ALTER TABLE: SCHEMA runs
    first, so a CREATE INDEX there would abort every open of a pre-v4 file.
    """
    linkup_cols = {row["name"] for row in con.execute("PRAGMA table_info(linkups)")}
    if "active" not in linkup_cols:
        con.execute("ALTER TABLE linkups ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
    member_cols = {row["name"] for row in con.execute("PRAGMA table_info(members)")}
    for column, ddl in (("device_id", "TEXT"), ("left_at", "INTEGER")):
        if column not in member_cols:
            con.execute(f"ALTER TABLE members ADD COLUMN {column} {ddl}")
    for column in MIGRATED_COLUMNS["members"]:
        if column not in member_cols:
            con.execute(f"ALTER TABLE members ADD COLUMN {column} INTEGER")
    ping_cols = {row["name"] for row in con.execute("PRAGMA table_info(pings)")}
    for column in MIGRATED_COLUMNS["pings"]:
        if column not in ping_cols:
            con.execute(f"ALTER TABLE pings ADD COLUMN {column} TEXT")
    con.execute(
        "CREATE INDEX IF NOT EXISTS members_device ON members(room_id, device_id)"
    )
    con.execute(
        "CREATE INDEX IF NOT EXISTS pings_room_member_ts"
        " ON pings(room_id, member_id, ts)"
    )
    con.execute(
        "CREATE INDEX IF NOT EXISTS fog_cells_room_first_seen"
        " ON fog_cells(room_id, first_seen)"
    )


def digest(value: str) -> str:
    """Only the hash is stored; a raw invite code or token never lands in a file."""
    return hashlib.sha256(value.encode()).hexdigest()


def finite(value, label: str) -> float:
    # bool is an int subclass, so `true` would silently become 1.0 without this
    if isinstance(value, bool):
        raise TypeError(f"{label} must be a number, not a boolean")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def clean_bool(value, label: str = "value") -> bool:
    """Accept only real booleans, 0/1 and the words clients actually send."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value) != 0.0
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
    raise ValueError(f"{label} must be true or false")


def clean_device(value) -> str | None:
    """A stable per-install id; blank or absurd values are simply not stored."""
    device = str(value or "").strip()[:DEVICE_MAX]
    return device or None


def clean_color(value) -> str:
    """A six-digit hex colour, because anything else renders as a black dot."""
    colour = str(value or "").strip().upper()
    if not COLOR_RE.match(colour):
        raise ValueError("color must look like #RRGGBB")
    return colour


def ranged(value, label: str, low: float, high: float, *, integer: bool = False):
    """A number that must sit inside a sane band, or None when it was omitted."""
    if value is None:
        return None
    number = finite(value, label)
    if not low <= number <= high:
        raise ValueError(f"{label} must be within {low:g}..{high:g}")
    return int(number) if integer else number


def clean_point(lat, lon) -> tuple[float, float]:
    la, lo = finite(lat, "lat"), finite(lon, "lon")
    if not -90.0 <= la <= 90.0:
        raise ValueError("lat must be within -90..90")
    if not -180.0 <= lo <= 180.0:
        raise ValueError("lon must be within -180..180")
    return la, lo


def text(value, limit: int, label: str) -> str:
    cleaned = " ".join(str(value or "").split())[:limit]
    if not cleaned:
        raise ValueError(f"{label} must not be empty")
    return cleaned


def trim(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def now_s(now: int | None) -> int:
    return int(time.time() if now is None else now)


def metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlon = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlon / 2) ** 2
    # rounding can push h a hair past 1.0, which makes asin return NaN
    return 2 * radius * math.asin(math.sqrt(max(0.0, min(1.0, h))))


def fog_cell(lat: float, lon: float) -> tuple[int, int]:
    return round(lon * FOG_LON_SCALE), round(lat * FOG_LAT_SCALE)


def code_hint(code: str) -> str:
    raw = re.sub(r"[^A-Za-z0-9]", "", code).upper()
    return f"…{raw[-4:]}" if raw else "…"


def normalise_code(code: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()


def member_from(row: sqlite3.Row) -> Member:
    available = set(row.keys())
    fields = Member.__dataclass_fields__
    return Member(**{name: row[name] for name in fields if name in available})
