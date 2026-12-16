"""Live state: one ping, the fog it paints, and who has bumped into whom.

Separated from friends_db so no single store file grows past a screenful; it
still only ever touches the isolated friend-room database.
"""

from __future__ import annotations

import json
import secrets
import sqlite3

from . import friends_db as store
from . import friends_logic
from . import friends_model as model
from .friends_linkups import claim, clusters, expire_separated, midpoint
from .friends_trails import clamp_hours, room_trails

__all__ = [
    "active_linkups",
    "active_members",
    "clamp_hours",
    "detect_linkups",
    "expire_linkups",
    "label_linkups",
    "label_pending",
    "linkup_dict",
    "record_ping",
    "room_trails",
    "sync_linkups",
]


def _dwell_start(prev, lat_f: float, lon_f: float, now: int) -> int:
    """Keep the old arrived_at only while the person has stayed within 120m."""
    if (
        prev
        and prev["lat"] is not None
        and prev["lon"] is not None
        and prev["arrived_at"] is not None
        and model.metres(prev["lat"], prev["lon"], lat_f, lon_f) <= model.DWELL_RESET_M
    ):
        return prev["arrived_at"]
    return now


def _ghost_flag(ghost_mode, prev) -> int:
    if ghost_mode is not None:
        return 1 if ghost_mode else 0
    return int(prev["ghost_mode"]) if prev is not None else 0


def _check(ping: model.PingInput) -> None:
    """A PingInput built by hand still has to sit inside the same bands."""
    model.clean_point(ping.lat, ping.lon)
    model.ranged(ping.accuracy_m, "accuracy_m", 0, 1_000_000)
    model.ranged(ping.speed_mps, "speed_mps", 0, 1_000)
    model.ranged(ping.heading, "heading", 0, 360)
    model.ranged(ping.battery_pct, "battery_pct", 0, 100, integer=True)


def expire_linkups(
    con: sqlite3.Connection, room_id: str, member_id: str, now: int
) -> None:
    """End active meetups involving this member, or older than the window.

    The history rows stay: the meetup happened, and the timestamps are shared
    truth. What must not leak is a stale `active = 1` row no reader will ever
    show but every reader would count or resurface later.
    """
    con.execute(
        "UPDATE linkups SET active = 0 WHERE room_id = ? AND member_ids LIKE ?"
        " AND active = 1",
        (room_id, f'%"{member_id}"%'),
    )
    con.execute(
        "UPDATE linkups SET active = 0 WHERE room_id = ? AND active = 1"
        " AND last_seen_at < ?",
        (room_id, now - model.LINKUP_WINDOW_S),
    )
    # and anyone who ghosted, left or walked apart since the last ping
    expire_separated(con, room_id, now)


def _go_ghost(con: sqlite3.Connection, member: model.Member, now: int) -> dict:
    """Forget the position and live linkups: a later un-ghost reveals nothing."""
    con.execute(
        "UPDATE members SET lat = NULL, lon = NULL, accuracy_m = NULL,"
        " speed_mps = NULL, heading = NULL, motion = NULL, place_name = NULL,"
        " arrived_at = NULL, ghost_mode = 1 WHERE id = ?",
        (member.id,),
    )
    con.execute(
        "DELETE FROM member_place_state WHERE room_id = ? AND member_id = ?",
        (member.room_id, member.id),
    )
    expire_linkups(con, member.room_id, member.id, now)
    con.commit()
    return {
        "place_name": None,
        "arrived_at": None,
        "ghost_mode": True,
        "active_linkups": active_linkups(con, member.room_id, now),
    }


def record_ping(
    con: sqlite3.Connection,
    member: model.Member,
    ping: model.PingInput,
    now: int | None = None,
    *,
    label_linkup: bool = True,
) -> dict:
    now = model.now_s(now)
    _check(ping)
    prev = con.execute(
        "SELECT lat, lon, arrived_at, ghost_mode FROM members WHERE id = ?",
        (member.id,),
    ).fetchone()
    ghost = _ghost_flag(ping.ghost_mode, prev)
    if ghost:
        return _go_ghost(con, member, now)
    arrived_at = _dwell_start(prev, ping.lat, ping.lon, now)
    place = model.trim(ping.place_name, 80) or None
    store.save_fix(con, member, ping, place, arrived_at, now)
    # sync_linkups commits the fix, the fog and the linkup together; a
    # half-written ping would be a phantom dot on every mate's map
    pending = sync_linkups(con, member.room_id, now)
    if label_linkup:
        # direct store callers get names now; the server labels off-lock instead
        label_pending(con, member.room_id, pending)
        pending = []
    return {
        "place_name": place,
        "arrived_at": arrived_at,
        "ghost_mode": False,
        "active_linkups": active_linkups(con, member.room_id, now),
        "pending_linkup_labels": pending,
    }


def _fresh_members(con, room_id, now) -> list[model.Member]:
    rows = con.execute(
        "SELECT * FROM members WHERE room_id = ? AND ghost_mode = 0"
        " AND left_at IS NULL AND lat IS NOT NULL AND lon IS NOT NULL"
        " AND updated_at IS NOT NULL AND ? - updated_at <= ?",
        (room_id, now, model.LINKUP_FRESH_S),
    ).fetchall()
    return [model.member_from(row) for row in rows]


def active_members(con: sqlite3.Connection, room_id: str) -> list[model.Member]:
    """Non-ghost members with a position, for halfway planning and linkups."""
    rows = con.execute(
        "SELECT * FROM members WHERE room_id = ? AND ghost_mode = 0"
        " AND left_at IS NULL AND lat IS NOT NULL AND lon IS NOT NULL",
        (room_id,),
    ).fetchall()
    return [model.member_from(row) for row in rows]


def sync_linkups(
    con: sqlite3.Connection, room_id: str, now: int | None = None
) -> list[dict]:
    """Create/extend live meetups; return the rows that still need a place name.

    Naming needs the London search index, so it happens outside whatever lock
    the caller holds: a disk read must never block the whole room.
    """
    now = model.now_s(now)
    fresh = _fresh_members(con, room_id, now)
    active = con.execute(
        "SELECT * FROM linkups WHERE room_id = ? AND active = 1 AND last_seen_at >= ?",
        (room_id, now - model.LINKUP_WINDOW_S),
    ).fetchall()
    unlabelled: list[dict] = []
    for group in clusters(fresh):
        ids = tuple(sorted(member.id for member in group))
        mid_lat, mid_lon = midpoint(group)
        existing, folded = claim(active, ids)
        if folded:
            con.executemany(
                "UPDATE linkups SET active = 0 WHERE id = ?",
                [(row["id"],) for row in folded],
            )
        if existing is not None:
            con.execute(
                "UPDATE linkups SET member_ids = ?, lat = ?, lon = ?,"
                " last_seen_at = ? WHERE id = ?",
                (json.dumps(list(ids)), mid_lat, mid_lon, now, existing["id"]),
            )
            if not existing["place_name"] or _moved(existing, mid_lat, mid_lon):
                unlabelled.append(
                    {"id": existing["id"], "lat": mid_lat, "lon": mid_lon}
                )
            continue
        linkup_id = secrets.token_hex(8)
        con.execute(
            "INSERT INTO linkups (id, room_id, member_ids, lat, lon, place_name,"
            " started_at, last_seen_at) VALUES (?,?,?,?,?,NULL,?,?)",
            (linkup_id, room_id, json.dumps(list(ids)), mid_lat, mid_lon, now, now),
        )
        unlabelled.append({"id": linkup_id, "lat": mid_lat, "lon": mid_lon})
    expire_separated(con, room_id, now)
    con.commit()
    return unlabelled


def _moved(row, lat: float, lon: float) -> bool:
    return model.metres(row["lat"], row["lon"], lat, lon) > 200.0


def label_linkups(
    con: sqlite3.Connection, labels: list[tuple[str, str | None]]
) -> None:
    """Write names resolved off-lock; a stale label is better than a stall."""
    if not labels:
        return
    con.executemany(
        "UPDATE linkups SET place_name = ? WHERE id = ?",
        [(name, linkup_id) for linkup_id, name in labels],
    )
    con.commit()


def label_pending(con: sqlite3.Connection, room_id: str, pending: list[dict]) -> None:
    """Name freshly synced linkups. Callers must not hold a handler lock."""
    if not pending:
        return
    spots = [
        dict(row)
        for row in con.execute(
            "SELECT name, lat, lon FROM spots WHERE room_id = ? AND deleted = 0",
            (room_id,),
        )
    ]
    label_linkups(
        con,
        [
            (
                row["id"],
                friends_logic.nearest_place_label(row["lat"], row["lon"], spots=spots),
            )
            for row in pending
        ],
    )


def detect_linkups(
    con: sqlite3.Connection, room_id: str, now: int | None = None
) -> list[dict]:
    now = model.now_s(now)
    sync_linkups(con, room_id, now)
    return active_linkups(con, room_id, now)


def _room_people(con, room_id: str) -> dict[str, dict]:
    return {
        row["id"]: dict(row)
        for row in con.execute(
            "SELECT id, name, emoji, color, ghost_mode FROM members WHERE room_id = ?",
            (room_id,),
        )
    }


def linkup_dict(row, ids: tuple[str, ...], people: dict[str, dict]) -> dict:
    return {
        "id": row["id"],
        "member_ids": list(ids),
        "members": [
            {key: people[i][key] for key in ("id", "name", "emoji", "color")}
            for i in ids
        ],
        "lat": row["lat"],
        "lon": row["lon"],
        "place_name": row["place_name"],
        "started_at": row["started_at"],
        "last_seen_at": row["last_seen_at"],
        "duration_min": int(max(0, row["last_seen_at"] - row["started_at"]) // 60),
    }


def active_linkups(
    con: sqlite3.Connection, room_id: str, now: int | None = None
) -> list[dict]:
    now = model.now_s(now)
    people = _room_people(con, room_id)
    rows = con.execute(
        "SELECT * FROM linkups WHERE room_id = ? AND active = 1"
        " AND last_seen_at >= ? ORDER BY last_seen_at DESC",
        (room_id, now - model.LINKUP_WINDOW_S),
    ).fetchall()
    shown = []
    for row in rows:
        ids = tuple(json.loads(row["member_ids"]))
        # a meetup becomes private the moment any participant ghosts
        if any(i not in people or people[i]["ghost_mode"] for i in ids):
            continue
        shown.append(linkup_dict(row, ids, people))
    return shown
