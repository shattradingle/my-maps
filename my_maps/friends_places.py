"""Geofenced places, arrival/departure events and quick check-ins.

Room-local only: every query is scoped by room_id and this file never opens the
personal map store.
"""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass

from . import friends_model as model

__all__ = [
    "CheckinInput",
    "MAX_PLACES_PER_ROOM",
    "PLACE_KINDS",
    "PlaceInput",
    "checkins",
    "create_place",
    "delete_place",
    "evaluate",
    "list_places",
    "place_events",
    "record_checkin",
]

PLACE_KINDS = ("home", "college", "work", "gym", "hangout", "other")
PLACE_ICONS = {
    "home": "🏠",
    "college": "🎓",
    "work": "💼",
    "gym": "🏋️",
    "hangout": "📍",
    "other": "📌",
}
#: below 60m a GPS bounce crosses the fence on its own; above 500m it is a region
RADIUS_MIN, RADIUS_MAX, RADIUS_DEFAULT = 60.0, 500.0, 150.0
#: leave later than you arrived: a dot sitting on the line must not flap
HYSTERESIS_M = 35.0
MAX_PLACES_PER_ROOM = 40
PLACE_EVENTS_SHOWN = 30
CHECKINS_SHOWN = 20
CHECKIN_KEEP = 200


@dataclass(frozen=True)
class PlaceInput:
    """A geofence exactly as the phone asked for it, already bounded."""

    name: str
    kind: str
    icon: str
    lat: float
    lon: float
    radius_m: float

    @classmethod
    def from_body(cls, body: dict) -> PlaceInput:
        if not isinstance(body, dict):
            raise TypeError("body must be a json object")
        kind = model.trim(body.get("kind"), 24).lower() or "other"
        if kind not in PLACE_KINDS:
            raise ValueError("kind is " + "|".join(PLACE_KINDS))
        lat, lon = model.clean_point(body.get("lat"), body.get("lon"))
        raw_radius = body.get("radius_m")
        radius = (
            RADIUS_DEFAULT
            if raw_radius is None
            else model.ranged(raw_radius, "radius_m", RADIUS_MIN, RADIUS_MAX)
        )
        return cls(
            name=model.text(body.get("name"), model.NAME_MAX, "name"),
            kind=kind,
            icon=model.trim(body.get("icon"), 8) or PLACE_ICONS[kind],
            lat=lat,
            lon=lon,
            radius_m=float(radius),
        )


@dataclass(frozen=True)
class CheckinInput:
    place_name: str
    note: str
    lat: float
    lon: float

    @classmethod
    def from_body(cls, body: dict) -> CheckinInput:
        if not isinstance(body, dict):
            raise TypeError("body must be a json object")
        lat, lon = model.clean_point(body.get("lat"), body.get("lon"))
        return cls(
            place_name=model.text(body.get("place_name"), model.NAME_MAX, "place_name"),
            note=model.trim(body.get("note"), model.NOTE_MAX),
            lat=lat,
            lon=lon,
        )


def _place_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "room_id": row["room_id"],
        "name": row["name"],
        "kind": row["kind"],
        "icon": row["icon"],
        "lat": row["lat"],
        "lon": row["lon"],
        "radius_m": row["radius_m"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }


def list_places(con: sqlite3.Connection, room_id: str) -> list[dict]:
    rows = con.execute(
        "SELECT * FROM places_geo WHERE room_id = ? ORDER BY created_at",
        (room_id,),
    ).fetchall()
    return [_place_dict(row) for row in rows]


def create_place(
    con: sqlite3.Connection, member: model.Member, place: PlaceInput
) -> dict:
    count = con.execute(
        "SELECT COUNT(*) FROM places_geo WHERE room_id = ?", (member.room_id,)
    ).fetchone()[0]
    if count >= MAX_PLACES_PER_ROOM:
        raise ValueError("this room already has too many places")
    place_id = secrets.token_hex(8)
    con.execute(
        "INSERT INTO places_geo (id, room_id, name, kind, icon, lat, lon,"
        " radius_m, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            place_id,
            member.room_id,
            place.name,
            place.kind,
            place.icon,
            place.lat,
            place.lon,
            place.radius_m,
            member.id,
            model.now_s(None),
        ),
    )
    con.commit()
    row = con.execute("SELECT * FROM places_geo WHERE id = ?", (place_id,)).fetchone()
    return _place_dict(row)


def delete_place(con: sqlite3.Connection, member: model.Member, place_id: str) -> bool:
    """Remove a fence owned by this member and any inside state pointing at it."""
    cur = con.execute(
        "DELETE FROM places_geo WHERE id = ? AND room_id = ? AND created_by = ?",
        (str(place_id or ""), member.room_id, member.id),
    )
    if cur.rowcount > 0:
        con.execute(
            "DELETE FROM member_place_state WHERE room_id = ? AND place_id = ?",
            (member.room_id, str(place_id or "")),
        )
    con.commit()
    return cur.rowcount > 0


def _open_state(con, room_id: str, member_id: str) -> dict[str, sqlite3.Row]:
    rows = con.execute(
        "SELECT place_id, entered_at FROM member_place_state"
        " WHERE room_id = ? AND member_id = ?",
        (room_id, member_id),
    ).fetchall()
    return {row["place_id"]: row for row in rows}


def _insert_event(con, room_id, member_id, place, event_type, now) -> dict:
    con.execute(
        "INSERT INTO place_events (room_id, member_id, place_id, place_name,"
        " event_type, ts) VALUES (?,?,?,?,?,?)",
        (room_id, member_id, place["id"], place["name"], event_type, now),
    )
    return {
        "member_id": member_id,
        "place_id": place["id"],
        "place_name": place["name"],
        "event_type": event_type,
        "ts": now,
    }


def evaluate(
    con: sqlite3.Connection,
    member: model.Member,
    lat: float,
    lon: float,
    now: int,
) -> list[dict]:
    """Arrive at <= radius, leave only past radius + hysteresis; emit both."""
    places = con.execute(
        "SELECT id, name, lat, lon, radius_m FROM places_geo WHERE room_id = ?",
        (member.room_id,),
    ).fetchall()
    inside = _open_state(con, member.room_id, member.id)
    events: list[dict] = []
    for place in places:
        distance = model.metres(lat, lon, place["lat"], place["lon"])
        radius = float(place["radius_m"])
        seen = inside.get(place["id"])
        if seen is None and distance <= radius:
            con.execute(
                "INSERT INTO member_place_state (room_id, member_id, place_id,"
                " entered_at, updated_at) VALUES (?,?,?,?,?)",
                (member.room_id, member.id, place["id"], now, now),
            )
            events.append(
                _insert_event(con, member.room_id, member.id, place, "arrived", now)
            )
        elif seen is not None and distance > radius + HYSTERESIS_M:
            con.execute(
                "DELETE FROM member_place_state WHERE room_id = ? AND member_id = ?"
                " AND place_id = ?",
                (member.room_id, member.id, place["id"]),
            )
            events.append(
                _insert_event(con, member.room_id, member.id, place, "departed", now)
            )
        elif seen is not None:
            # keep the open state fresh so a stale row cannot look like a visit
            con.execute(
                "UPDATE member_place_state SET updated_at = ? WHERE room_id = ?"
                " AND member_id = ? AND place_id = ?",
                (now, member.room_id, member.id, place["id"]),
            )
    if events:
        con.execute(
            "DELETE FROM place_events WHERE room_id = ? AND id NOT IN"
            " (SELECT id FROM place_events WHERE room_id = ?"
            " ORDER BY ts DESC, id DESC LIMIT ?)",
            (member.room_id, member.room_id, CHECKIN_KEEP),
        )
    con.commit()
    return events


def place_events(
    con: sqlite3.Connection,
    room_id: str,
    limit: int = PLACE_EVENTS_SHOWN,
    me_id: str | None = None,
) -> list[dict]:
    rows = con.execute(
        "SELECT e.id, e.member_id, e.place_id, e.place_name, e.event_type, e.ts"
        " FROM place_events e LEFT JOIN members m ON m.id = e.member_id"
        " WHERE e.room_id = ? AND (COALESCE(m.ghost_mode, 0) = 0 OR e.member_id = ?)"
        " ORDER BY e.ts DESC, e.id DESC LIMIT ?",
        (room_id, me_id or "", max(1, min(200, limit))),
    ).fetchall()
    return [dict(row) for row in rows]


def record_checkin(
    con: sqlite3.Connection, member: model.Member, checkin: CheckinInput
) -> dict:
    checkin_id = secrets.token_hex(8)
    now = model.now_s(None)
    con.execute(
        "INSERT INTO checkins (id, room_id, member_id, place_name, note, lat, lon,"
        " ts) VALUES (?,?,?,?,?,?,?,?)",
        (
            checkin_id,
            member.room_id,
            member.id,
            checkin.place_name,
            checkin.note,
            checkin.lat,
            checkin.lon,
            now,
        ),
    )
    # a long-lived room must not grow an unbounded check-in scroll
    con.execute(
        "DELETE FROM checkins WHERE room_id = ? AND id NOT IN"
        " (SELECT id FROM checkins WHERE room_id = ?"
        " ORDER BY ts DESC, rowid DESC LIMIT ?)",
        (member.room_id, member.room_id, CHECKIN_KEEP),
    )
    con.commit()
    return {
        "id": checkin_id,
        "room_id": member.room_id,
        "member_id": member.id,
        "place_name": checkin.place_name,
        "note": checkin.note,
        "lat": checkin.lat,
        "lon": checkin.lon,
        "ts": now,
    }


def checkins(
    con: sqlite3.Connection,
    room_id: str,
    limit: int = CHECKINS_SHOWN,
    me_id: str | None = None,
) -> list[dict]:
    rows = con.execute(
        "SELECT c.id, c.member_id, c.place_name, c.note, c.lat, c.lon, c.ts,"
        " m.name AS member_name, m.emoji AS member_emoji"
        " FROM checkins c LEFT JOIN members m ON m.id = c.member_id"
        " WHERE c.room_id = ? AND (COALESCE(m.ghost_mode, 0) = 0 OR c.member_id = ?)"
        " ORDER BY c.ts DESC, c.rowid DESC LIMIT ?",
        (room_id, me_id or "", max(1, min(100, limit))),
    ).fetchall()
    return [dict(row) for row in rows]
