"""Friend-room operations: fixes, fog, profiles, plus flat re-exports.

Deliberately a separate SQLite file from mymaps.db. Nothing here reads the map,
the insta store, the story ledger or the Vault, so a friend who joins a room can
never see anything that is mine.
"""

from __future__ import annotations

import sqlite3
import threading
from typing import TYPE_CHECKING

from . import friends_model as model
from .friends_members import (
    MAX_MEMBERS_PER_ROOM,
    create_room,
    join_room,
    leave_room,
    list_rooms,
    member_by_token,
    room_name,
)

if TYPE_CHECKING:  # re-exported lazily below, never imported for real here
    from .friends_live import (
        active_linkups,
        active_members,
        detect_linkups,
        expire_linkups,
        label_linkups,
        label_pending,
        record_ping,
        sync_linkups,
    )
    from .friends_social import (
        create_spot,
        delete_spot,
        room_state,
        send_bump,
        toggle_like,
    )
    from .friends_trails import clamp_hours, room_trails

__all__ = [
    "MAX_MEMBERS_PER_ROOM",
    "BadInvite",
    "Bump",
    "Member",
    "Room",
    "active_linkups",
    "active_members",
    "clamp_hours",
    "connect",
    "create_room",
    "create_spot",
    "delete_spot",
    "detect_linkups",
    "expire_linkups",
    "hash_secret",
    "join_room",
    "label_linkups",
    "label_pending",
    "leave_room",
    "list_rooms",
    "member_by_token",
    "record_ping",
    "room_name",
    "room_state",
    "room_trails",
    "send_bump",
    "sync_linkups",
    "toggle_like",
    "update_profile",
]

_SOCIAL = {"create_spot", "delete_spot", "room_state", "send_bump", "toggle_like"}
_LIVE = {
    "active_linkups",
    "active_members",
    "detect_linkups",
    "expire_linkups",
    "label_linkups",
    "label_pending",
    "record_ping",
    "sync_linkups",
}
_TRAILS = {"clamp_hours", "room_trails"}

#: pruning is a room-wide DELETE: doing it on every ping is wasted work
PRUNE_INTERVAL_S = 600
_LAST_PRUNE: dict[str, int] = {}
_PRUNE_LOCK = threading.Lock()


def __getattr__(name: str):
    """Live state and socials live in sibling modules; expose one flat API here."""
    if name in _SOCIAL:
        from . import friends_social

        return getattr(friends_social, name)
    if name in _LIVE:
        from . import friends_live

        return getattr(friends_live, name)
    if name in _TRAILS:
        from . import friends_trails

        return getattr(friends_trails, name)
    raise AttributeError(name)


BadInvite = model.BadInvite
Bump, Member, Room = model.Bump, model.Member, model.Room
connect = model.connect
hash_secret = model.digest
fog_cell = model.fog_cell


def save_fix(
    con: sqlite3.Connection,
    member: Member,
    ping: model.PingInput,
    place_name: str | None,
    arrived_at: int,
    now: int,
) -> None:
    """Write one fix, its breadcrumb, retention and fog cells in one commit.

    One commit is not an optimisation: a half-written fix is a phantom dot on
    every mate's map until the next ping happens to land.
    """
    charging = None if ping.charging is None else (1 if ping.charging else 0)
    prev = con.execute(
        "SELECT lat, lon FROM members WHERE id = ?", (member.id,)
    ).fetchone()
    # every fix overwrites speed/heading/motion: stale ones are worse than none
    # only an explicit battery reading ages the battery timestamp; a fix that
    # omits it must not pretend the old percentage was just measured
    battery_seen = now if ping.battery_pct is not None else None
    con.execute(
        "UPDATE members SET lat = ?, lon = ?, accuracy_m = ?, speed_mps = ?,"
        " heading = ?, battery_pct = COALESCE(?, battery_pct),"
        " battery_updated_at = COALESCE(?, battery_updated_at),"
        " charging = COALESCE(?, charging), motion = ?,"
        " status_text = COALESCE(?, status_text), place_name = ?, arrived_at = ?,"
        " ghost_mode = 0, updated_at = ? WHERE id = ?",
        (
            ping.lat,
            ping.lon,
            ping.accuracy_m,
            ping.speed_mps,
            ping.heading,
            ping.battery_pct,
            battery_seen,
            charging,
            ping.motion,
            ping.status_text,
            place_name,
            arrived_at,
            now,
            member.id,
        ),
    )
    con.execute(
        "INSERT INTO pings (room_id, member_id, lat, lon, speed_mps, motion, ts,"
        " place_name) VALUES (?,?,?,?,?,?,?,?)",
        (
            member.room_id,
            member.id,
            ping.lat,
            ping.lon,
            ping.speed_mps,
            ping.motion,
            now,
            place_name,
        ),
    )
    _maybe_prune(con, member.room_id, now)
    _save_fog(con, member, ping, now, prev)


def _maybe_prune(con: sqlite3.Connection, room_id: str, now: int) -> None:
    """Drop expired breadcrumbs at most once every ten minutes per room."""
    with _PRUNE_LOCK:
        if now - _LAST_PRUNE.get(room_id, 0) < PRUNE_INTERVAL_S:
            return
        _LAST_PRUNE[room_id] = now
    con.execute(
        "DELETE FROM pings WHERE room_id = ? AND ts < ?",
        (room_id, now - model.PING_RETENTION_S),
    )


def _displacement(prev, ping: model.PingInput) -> float | None:
    """Metres since the last fix, or None when this is the first one."""
    if prev is None or prev["lat"] is None or prev["lon"] is None:
        return None
    return model.metres(prev["lat"], prev["lon"], ping.lat, ping.lon)


def _is_moving(prev, ping: model.PingInput) -> bool:
    """Indoor drift must not paint a cross: only real travel unlocks neighbours."""
    if ping.motion == "still":
        return False
    if ping.speed_mps is not None:
        return model.FOG_STILL_SPEED <= ping.speed_mps <= model.FOG_WALK_SPEED
    moved = _displacement(prev, ping)
    return moved is not None and moved >= model.FOG_STEP_M


def _save_fog(
    con: sqlite3.Connection,
    member: Member,
    ping: model.PingInput,
    now: int,
    prev,
) -> None:
    """Insert the fog cells only; the fix's commit carries them."""
    # an unnamed accuracy is an unproven position; a fast fix is a vehicle, and
    # a car's corridor is not the room's walking map. Neither may paint.
    if ping.accuracy_m is None or ping.accuracy_m > model.FOG_MAX_ACCURACY_M:
        return
    if ping.speed_mps is not None and ping.speed_mps > model.FOG_WALK_SPEED:
        return
    gx, gy = model.fog_cell(ping.lat, ping.lon)
    cells = [(gx, gy)]
    if _is_moving(prev, ping):
        cells += [(gx + 1, gy), (gx - 1, gy), (gx, gy + 1), (gx, gy - 1)]
    con.executemany(
        "INSERT OR IGNORE INTO fog_cells (room_id, member_id, gx, gy, first_seen)"
        " VALUES (?,?,?,?,?)",
        [(member.room_id, member.id, cx, cy, now) for cx, cy in cells],
    )


def update_profile(
    con: sqlite3.Connection,
    member: Member,
    *,
    name=None,
    emoji=None,
    color=None,
    status_text=None,
    ghost_mode=None,
) -> Member:
    """One fixed UPDATE: unset fields keep what the row already holds."""
    current = _load_member(con, member.id)
    new_name = (
        current.name if name is None else model.text(name, model.NAME_MAX, "name")
    )
    new_emoji = (
        current.emoji if emoji is None else model.text(emoji, model.EMOJI_MAX, "emoji")
    )
    new_color = current.color if color is None else model.clean_color(color)
    new_status = (
        current.status_text
        if status_text is None
        else (model.trim(status_text, model.STATUS_MAX) or None)
    )
    new_ghost = (
        current.ghost_mode
        if ghost_mode is None
        else (1 if model.clean_bool(ghost_mode, "ghost_mode") else 0)
    )
    con.execute(
        "UPDATE members SET name = ?, emoji = ?, color = ?, status_text = ?,"
        " ghost_mode = ? WHERE id = ?",
        (new_name, new_emoji, new_color, new_status, new_ghost, member.id),
    )
    if new_ghost:
        # a ghost must not leave a last-known position or a live meetup on the map
        con.execute(
            "UPDATE members SET lat = NULL, lon = NULL, accuracy_m = NULL,"
            " speed_mps = NULL, heading = NULL, motion = NULL, place_name = NULL,"
            " arrived_at = NULL WHERE id = ?",
            (member.id,),
        )
        con.execute(
            "DELETE FROM member_place_state WHERE room_id = ? AND member_id = ?",
            (member.room_id, member.id),
        )
        from . import friends_live  # deferred: friends_live imports this module

        friends_live.expire_linkups(con, member.room_id, member.id, model.now_s(None))
    con.commit()
    return _load_member(con, member.id)


def _load_member(con: sqlite3.Connection, member_id: str) -> Member:
    row = con.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    return model.member_from(row)
