"""Live trip / ETA sharing: where someone is going and when they get there."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import friends_model as model

__all__ = [
    "ARRIVE_M",
    "MAX_TRIP_AGE_S",
    "TRIP_MODES",
    "TripInput",
    "active_trips",
    "arrive_if_near",
    "clear_trip",
    "expire_stale",
    "set_trip",
]

TRIP_MODES = ("foot", "bike", "car", "transit")
#: four hours is the longest a commute-with-updates claim stays believable
MAX_TRIP_AGE_S = 4 * 3600
#: within this of the pin, the trip is done even if the phone never says so
ARRIVE_M = 80.0


@dataclass(frozen=True)
class TripInput:
    dest_name: str
    dest_lat: float
    dest_lon: float
    mode: str
    eta_ts: int
    remaining_m: float

    @classmethod
    def from_body(cls, body: dict, now: int) -> TripInput:
        if not isinstance(body, dict):
            raise TypeError("body must be a json object")
        dest_lat, dest_lon = model.clean_point(
            body.get("dest_lat"), body.get("dest_lon")
        )
        mode = model.trim(body.get("mode"), 16).lower() or "foot"
        if mode not in TRIP_MODES:
            raise ValueError("mode is " + "|".join(TRIP_MODES))
        eta_ts = body.get("eta_ts")
        eta_minutes = body.get("eta_minutes")
        if eta_ts is not None:
            eta = int(model.ranged(eta_ts, "eta_ts", 0, 4_102_444_800))
        elif eta_minutes is not None:
            minutes = model.ranged(eta_minutes, "eta_minutes", 0, 24 * 60)
            eta = now + round(float(minutes) * 60)
        else:
            raise ValueError("need eta_ts or eta_minutes")
        remaining = body.get("remaining_m")
        remaining_m = (
            0.0
            if remaining is None
            else float(model.ranged(remaining, "remaining_m", 0, 200_000))
        )
        return cls(
            dest_name=model.text(body.get("dest_name"), model.NAME_MAX, "dest_name"),
            dest_lat=dest_lat,
            dest_lon=dest_lon,
            mode=mode,
            eta_ts=eta,
            remaining_m=remaining_m,
        )


def _trip_dict(row: sqlite3.Row) -> dict:
    return {
        "member_id": row["member_id"],
        "dest_name": row["dest_name"],
        "dest_lat": row["dest_lat"],
        "dest_lon": row["dest_lon"],
        "mode": row["mode"],
        "eta_ts": row["eta_ts"],
        "remaining_m": row["remaining_m"],
        "started_at": row["started_at"],
        "updated_at": row["updated_at"],
    }


def set_trip(
    con: sqlite3.Connection, member: model.Member, trip: TripInput, now: int
) -> dict:
    """Start a trip, or update the destination of the one already running."""
    existing = con.execute(
        "SELECT started_at FROM trips WHERE member_id = ?", (member.id,)
    ).fetchone()
    started_at = existing["started_at"] if existing is not None else now
    con.execute(
        "INSERT INTO trips (member_id, room_id, dest_name, dest_lat, dest_lon,"
        " mode, eta_ts, remaining_m, started_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(member_id) DO UPDATE SET room_id = excluded.room_id,"
        " dest_name = excluded.dest_name, dest_lat = excluded.dest_lat,"
        " dest_lon = excluded.dest_lon, mode = excluded.mode,"
        " eta_ts = excluded.eta_ts, remaining_m = excluded.remaining_m,"
        " updated_at = excluded.updated_at",
        (
            member.id,
            member.room_id,
            trip.dest_name,
            trip.dest_lat,
            trip.dest_lon,
            trip.mode,
            trip.eta_ts,
            trip.remaining_m,
            started_at,
            now,
        ),
    )
    con.commit()
    row = con.execute(
        "SELECT * FROM trips WHERE member_id = ?", (member.id,)
    ).fetchone()
    return _trip_dict(row)


def clear_trip(con: sqlite3.Connection, member: model.Member) -> bool:
    cur = con.execute("DELETE FROM trips WHERE member_id = ?", (member.id,))
    con.commit()
    return cur.rowcount > 0


def expire_stale(con: sqlite3.Connection, room_id: str, now: int) -> None:
    """A trip nobody updated in four hours is not live any more."""
    con.execute(
        "DELETE FROM trips WHERE room_id = ? AND updated_at < ?",
        (room_id, now - MAX_TRIP_AGE_S),
    )
    con.commit()


def arrive_if_near(
    con: sqlite3.Connection, member: model.Member, lat: float, lon: float, _now: int
) -> bool:
    """End the trip when the ping lands on the destination pin."""
    row = con.execute(
        "SELECT dest_lat, dest_lon FROM trips WHERE member_id = ?", (member.id,)
    ).fetchone()
    if row is None:
        return False
    if model.metres(lat, lon, row["dest_lat"], row["dest_lon"]) > ARRIVE_M:
        return False
    con.execute("DELETE FROM trips WHERE member_id = ?", (member.id,))
    con.commit()
    return True


def active_trips(
    con: sqlite3.Connection, room_id: str, now: int | None = None
) -> dict[str, dict]:
    """Only live trips: the stale sweep runs here so a reader never sees one."""
    expire_stale(con, room_id, model.now_s(now))
    rows = con.execute("SELECT * FROM trips WHERE room_id = ?", (room_id,)).fetchall()
    return {row["member_id"]: _trip_dict(row) for row in rows}
