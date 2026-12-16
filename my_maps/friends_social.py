"""Shared bumps, spots and the single room-state payload the map draws.

Separate from friends_db only so each file stays small enough to read in one
sitting; it still writes nothing outside the friend-room database.
"""

from __future__ import annotations

import json
import secrets
import sqlite3

from . import friends_db as store
from . import friends_fog, friends_live, friends_places, friends_trips
from . import friends_model as model

_linkup_dict = friends_live.linkup_dict

__all__ = ["create_spot", "delete_spot", "room_state", "send_bump", "toggle_like"]

Bump = model.Bump
#: a room's history is a short scroll, not a full export
RECENT_LINKUP_LIMIT = 10
#: the state payload names only the newest few meetups; stats use the full set
VISIBLE_LINKUP_LIMIT = 20
MAX_BUMPS_PER_ROOM = 200


def send_bump(
    con: sqlite3.Connection,
    member: model.Member,
    to_id: str,
    emoji: str,
    text: str = "",
    lat=None,
    lon=None,
    now: int | None = None,
) -> dict:
    now = model.now_s(now)
    target = con.execute(
        "SELECT id FROM members WHERE id = ? AND room_id = ?",
        (str(to_id or ""), member.room_id),
    ).fetchone()
    if target is None:
        raise LookupError("that person is not in your room")
    # the caller's Member is a pre-lock snapshot: a bump sent microseconds after
    # ghosting must not carry the position they just asked to forget
    sender = con.execute(
        "SELECT ghost_mode FROM members WHERE id = ? AND room_id = ?",
        (member.id, member.room_id),
    ).fetchone()
    if sender is None:
        raise LookupError("that sender is not in this room")
    lat_f, lon_f = (None, None)
    if not sender["ghost_mode"] and lat is not None and lon is not None:
        lat_f, lon_f = model.clean_point(lat, lon)
    bump = Bump(
        id=secrets.token_hex(8),
        room_id=member.room_id,
        from_id=member.id,
        to_id=target["id"],
        emoji=model.text(emoji, model.EMOJI_MAX, "emoji"),
        text=model.trim(text, model.TEXT_MAX),
        lat=lat_f,
        lon=lon_f,
        created_at=now,
    )
    con.execute(
        "INSERT INTO bumps VALUES (?,?,?,?,?,?,?,?,?)",
        (
            bump.id,
            bump.room_id,
            bump.from_id,
            bump.to_id,
            bump.emoji,
            bump.text,
            bump.lat,
            bump.lon,
            bump.created_at,
        ),
    )
    # a long-lived room must not grow an unbounded bumps table
    con.execute(
        "DELETE FROM bumps WHERE room_id = ? AND rowid NOT IN"
        " (SELECT rowid FROM bumps WHERE room_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT ?)",
        (bump.room_id, bump.room_id, MAX_BUMPS_PER_ROOM),
    )
    con.commit()
    return {
        "id": bump.id,
        "to_id": bump.to_id,
        "emoji": bump.emoji,
        "text": bump.text,
        "created_at": bump.created_at,
    }


MAX_SPOTS_PER_ROOM = 200

_SPOT_SQL = (
    "SELECT s.*, m.name AS creator_name,"
    " (SELECT COUNT(*) FROM spot_likes l WHERE l.spot_id = s.id) AS like_count,"
    " EXISTS(SELECT 1 FROM spot_likes l WHERE l.spot_id = s.id AND l.member_id = ?)"
    " AS liked FROM spots s LEFT JOIN members m ON m.id = s.member_id"
    " WHERE s.room_id = ? AND s.deleted = 0"
)


def _spot_row(row) -> dict:
    spot = dict(row)
    if not spot.get("creator_name"):
        spot["creator_name"] = ""
    return spot


def _spots(con, room_id, me_id) -> list[dict]:
    rows = con.execute(
        f"{_SPOT_SQL} ORDER BY s.created_at DESC LIMIT ?",
        (me_id, room_id, MAX_SPOTS_PER_ROOM),
    ).fetchall()
    return [_spot_row(row) for row in rows]


def _one_spot(con, room_id: str, spot_id: str, me_id: str) -> dict | None:
    row = con.execute(f"{_SPOT_SQL} AND s.id = ?", (me_id, room_id, spot_id)).fetchone()
    return None if row is None else _spot_row(row)


def create_spot(
    con: sqlite3.Connection,
    member: model.Member,
    name: str,
    *,
    note: str = "",
    category: str = "spot",
    lat=None,
    lon=None,
    now: int | None = None,
) -> dict:
    now = model.now_s(now)
    lat_f, lon_f = model.clean_point(lat, lon)
    active = con.execute(
        "SELECT COUNT(*) FROM spots WHERE room_id = ? AND deleted = 0",
        (member.room_id,),
    ).fetchone()[0]
    if active >= MAX_SPOTS_PER_ROOM:
        raise ValueError("this room already has too many spots")
    spot_id = secrets.token_hex(8)
    con.execute(
        "INSERT INTO spots (id, room_id, member_id, name, note, category, lat, lon,"
        " created_at, deleted) VALUES (?,?,?,?,?,?,?,?,?,0)",
        (
            spot_id,
            member.room_id,
            member.id,
            model.text(name, model.NAME_MAX, "name"),
            model.trim(note, model.NOTE_MAX),
            model.trim(category, 24) or "spot",
            lat_f,
            lon_f,
            now,
        ),
    )
    con.commit()
    # read the row we just wrote instead of scanning the room's newest 200
    spot = _one_spot(con, member.room_id, spot_id, member.id)
    if spot is None:  # committed above, so a miss means the row was deleted
        raise LookupError("spot vanished right after it was created")
    return spot


def delete_spot(con: sqlite3.Connection, member: model.Member, spot_id: str) -> bool:
    cur = con.execute(
        "UPDATE spots SET deleted = 1 WHERE id = ? AND room_id = ? AND member_id = ?"
        " AND deleted = 0",
        (str(spot_id or ""), member.room_id, member.id),
    )
    con.commit()
    return cur.rowcount > 0


def toggle_like(
    con: sqlite3.Connection, member: model.Member, spot_id: str, now: int | None = None
) -> dict:
    spot_id = str(spot_id or "")
    exists = con.execute(
        "SELECT 1 FROM spots WHERE id = ? AND room_id = ? AND deleted = 0",
        (spot_id, member.room_id),
    ).fetchone()
    if exists is None:
        raise LookupError("no such spot")
    liked = con.execute(
        "SELECT 1 FROM spot_likes WHERE spot_id = ? AND member_id = ?",
        (spot_id, member.id),
    ).fetchone()
    if liked:
        con.execute(
            "DELETE FROM spot_likes WHERE spot_id = ? AND member_id = ?",
            (spot_id, member.id),
        )
    else:
        con.execute(
            "INSERT INTO spot_likes VALUES (?,?,?)",
            (spot_id, member.id, model.now_s(now)),
        )
    con.commit()
    count = con.execute(
        "SELECT COUNT(*) FROM spot_likes WHERE spot_id = ?", (spot_id,)
    ).fetchone()[0]
    return {"spot_id": spot_id, "liked": not liked, "like_count": count}


def _bumps(con, room_id) -> list[dict]:
    rows = con.execute(
        "SELECT b.*, f.name AS from_name, t.name AS to_name,"
        " f.ghost_mode AS from_ghost FROM bumps b"
        " LEFT JOIN members f ON f.id = b.from_id"
        " LEFT JOIN members t ON t.id = b.to_id"
        " WHERE b.room_id = ? ORDER BY b.created_at DESC, b.rowid DESC LIMIT 50",
        (room_id,),
    ).fetchall()
    bumps = []
    for row in rows:
        item = dict(row)
        if item.pop("from_ghost"):
            # a ghost's past bump heart must not point at where they were
            item["lat"] = None
            item["lon"] = None
        bumps.append(item)
    return bumps


def _visible_linkups(con, room_id, me_id) -> list[dict]:
    """Every room linkup whose participants are still visible to `me`."""
    people = {
        row["id"]: dict(row)
        for row in con.execute(
            "SELECT id, name, emoji, color, ghost_mode FROM members WHERE room_id = ?",
            (room_id,),
        )
    }
    rows = con.execute(
        "SELECT * FROM linkups WHERE room_id = ? ORDER BY last_seen_at DESC",
        (room_id,),
    ).fetchall()
    shown = []
    for row in rows:
        ids = tuple(json.loads(row["member_ids"]))
        if any(i not in people for i in ids):
            continue
        # a meetup stays private while any participant other than me is a ghost
        if any(people[i]["ghost_mode"] and i != me_id for i in ids):
            continue
        shown.append(_linkup_dict(row, ids, people))
    return shown


def room_state(
    con: sqlite3.Connection, room_id: str, me_id: str, now: int | None = None
) -> dict:
    now = model.now_s(now)
    members = [
        model.member_from(row)
        for row in con.execute(
            # ghosts last: list order must not leak whose fix is freshest
            # a member who left is gone from the map, not from the history
            "SELECT * FROM members WHERE room_id = ? AND left_at IS NULL"
            " ORDER BY ghost_mode ASC, updated_at DESC, name",
            (room_id,),
        ).fetchall()
    ]
    linkups = store.active_linkups(con, room_id, now)
    history = _visible_linkups(con, room_id, me_id)
    trips = friends_trips.active_trips(con, room_id)
    counts = {member.id: 0 for member in members}
    for linkup in history:
        for member_id in linkup["member_ids"]:
            counts[member_id] = counts.get(member_id, 0) + 1
    shown = []
    for member in members:
        # ghosting hides a member from everyone else, never from themselves
        hidden = member.id != me_id and bool(member.ghost_mode)
        data = member.as_dict(hide=hidden)
        data["linkup_count"] = counts.get(member.id, 0)
        # a ghost's destination is location data too; it must vanish with the dot
        data["trip"] = None if hidden else trips.get(member.id)
        shown.append(data)
    room = con.execute("SELECT id, name FROM rooms WHERE id = ?", (room_id,)).fetchone()
    return {
        "room": {"id": room["id"], "name": room["name"]} if room else None,
        "me_id": me_id,
        "members": shown,
        "linkups": linkups,
        "recent_linkups": history[:RECENT_LINKUP_LIMIT],
        "linkup_stats": {
            "total_linkups": len(history),
            "total_minutes": sum(item["duration_min"] for item in history),
            "active_count": len(linkups),
        },
        "bumps": _bumps(con, room_id),
        "spots": _spots(con, room_id, me_id),
        "geofences": friends_places.list_places(con, room_id),
        "place_events": friends_places.place_events(con, room_id, me_id=me_id),
        "checkins": friends_places.checkins(con, room_id, me_id=me_id),
        "fog": friends_fog.fog_state(con, room_id, me_id, now),
    }
