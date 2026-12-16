"""Room membership: rooms, joins, device reclaim, leaving and tokens.

Split from friends_db so the fix/fog writer stays one screen long; this module
only touches the isolated friend-room database.
"""

from __future__ import annotations

import secrets
import sqlite3

from . import friends_model as model

__all__ = [
    "MAX_MEMBERS_PER_ROOM",
    "create_room",
    "join_room",
    "leave_room",
    "list_rooms",
    "member_by_token",
    "room_name",
]

#: one invite link is not a public square: cap what a leaked code can build
MAX_MEMBERS_PER_ROOM = 30

BadInvite = model.BadInvite
Member, Room = model.Member, model.Room


def _load_member(con: sqlite3.Connection, member_id: str) -> Member:
    row = con.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    return model.member_from(row)


def create_room(
    con: sqlite3.Connection, name: str, code: str | None = None, now: int | None = None
) -> tuple[Room, str]:
    now = model.now_s(now)
    room_name = model.text(name, 64, "name")
    invite_code = (code or _new_code()).strip().upper()
    if len(model.normalise_code(invite_code)) < 6:
        raise ValueError("invite code must have at least six characters")
    room = Room(
        id=secrets.token_hex(8),
        name=room_name,
        invite_code_hash=model.digest(model.normalise_code(invite_code)),
        invite_code_hint=model.code_hint(invite_code),
        created_at=now,
    )
    con.execute(
        "INSERT INTO rooms VALUES (?,?,?,?,?)",
        (
            room.id,
            room.name,
            room.invite_code_hash,
            room.invite_code_hint,
            room.created_at,
        ),
    )
    con.commit()
    return room, invite_code


def _new_code() -> str:
    """Eight unambiguous characters: the alphabet drops I/O/0/1."""

    def pick() -> str:
        return "".join(secrets.choice(model.CODE_ALPHABET) for _ in range(4))

    return f"{pick()}-{pick()}"


def list_rooms(con: sqlite3.Connection) -> list[dict]:
    rows = con.execute(
        "SELECT r.id, r.name, r.invite_code_hint, r.created_at,"
        " (SELECT COUNT(*) FROM members m WHERE m.room_id = r.id) AS member_count"
        " FROM rooms r ORDER BY r.created_at"
    ).fetchall()
    return [dict(row) for row in rows]


def _room_for_code(con: sqlite3.Connection, invite_code: str) -> sqlite3.Row:
    wanted = model.digest(model.normalise_code(invite_code))
    row = con.execute(
        "SELECT * FROM rooms WHERE invite_code_hash = ?", (wanted,)
    ).fetchone()
    if row is None:
        raise BadInvite("that invite code is not a room")
    return row


def _rejoin(
    con: sqlite3.Connection,
    device: str | None,
    room_id: str,
    name: str,
    emoji: str,
    color: str,
    now: int,
) -> tuple[Member, str] | None:
    """Reuse the row this phone already owns so its fog history survives."""
    if not device:
        return None
    row = con.execute(
        "SELECT id FROM members WHERE room_id = ? AND device_id = ?",
        (room_id, device),
    ).fetchone()
    if row is None:
        return None
    token = secrets.token_urlsafe(32)  # a rotating token revokes the old phone
    con.execute(
        "UPDATE members SET name = ?, emoji = ?, color = ?, token_hash = ?,"
        " left_at = NULL, updated_at = ?, lat = NULL, lon = NULL, accuracy_m = NULL,"
        " speed_mps = NULL, heading = NULL, place_name = NULL, arrived_at = NULL,"
        " motion = NULL, ghost_mode = 0 WHERE id = ?",
        (name, emoji, color, model.digest(token), now, row["id"]),
    )
    con.commit()
    return _load_member(con, row["id"]), token


def join_room(
    con: sqlite3.Connection,
    invite_code: str,
    name: str,
    emoji: str | None = None,
    color: str | None = None,
    now: int | None = None,
    device_id: str | None = None,
) -> tuple[Member, str]:
    now = model.now_s(now)
    row = _room_for_code(con, invite_code)
    member_name = model.text(name, model.NAME_MAX, "name")
    room_id = row["id"]
    device = model.clean_device(device_id)
    palette = model.COLORS[sum(member_name.encode()) % len(model.COLORS)]
    member_emoji = model.text(emoji, model.EMOJI_MAX, "emoji") if emoji else "🙂"
    member_color = model.clean_color(color) if color else palette
    reclaimed = _rejoin(
        con, device, room_id, member_name, member_emoji, member_color, now
    )
    if reclaimed is not None:
        return reclaimed
    # a shared invite link must not be able to grow a room without bound
    count = con.execute(
        "SELECT COUNT(*) FROM members WHERE room_id = ? AND left_at IS NULL",
        (room_id,),
    ).fetchone()[0]
    if count >= MAX_MEMBERS_PER_ROOM:
        raise ValueError("this room is full")
    member = Member(
        id=secrets.token_hex(8),
        room_id=room_id,
        name=member_name,
        emoji=member_emoji,
        color=member_color,
    )
    token = secrets.token_urlsafe(32)  # 256 bits, so guessing is not a thing
    con.execute(
        "INSERT INTO members (id, room_id, name, emoji, color, token_hash,"
        " updated_at, device_id) VALUES (?,?,?,?,?,?,?,?)",
        (
            member.id,
            member.room_id,
            member.name,
            member.emoji,
            member.color,
            model.digest(token),
            now,
            device,
        ),
    )
    con.commit()
    return member, token


def leave_room(con: sqlite3.Connection, member: Member, now: int | None = None) -> None:
    """Revoke the token, drop live crumbs, but keep fog and meetup history."""
    now = model.now_s(now)
    # a random hash means the old bearer token can never match again
    con.execute(
        "UPDATE members SET left_at = ?, token_hash = ?, lat = NULL, lon = NULL,"
        " accuracy_m = NULL, speed_mps = NULL, heading = NULL, motion = NULL,"
        " place_name = NULL, arrived_at = NULL WHERE id = ?",
        (now, model.digest(secrets.token_urlsafe(32)), member.id),
    )
    # raw fixes, active trips, and open geofence states are live location, not history
    con.execute(
        "DELETE FROM pings WHERE room_id = ? AND member_id = ?",
        (member.room_id, member.id),
    )
    con.execute(
        "DELETE FROM member_place_state WHERE room_id = ? AND member_id = ?",
        (member.room_id, member.id),
    )
    con.execute("DELETE FROM trips WHERE member_id = ?", (member.id,))
    con.commit()
    from . import friends_live  # deferred: friends_live imports this module

    friends_live.expire_linkups(con, member.room_id, member.id, now)
    con.commit()


def member_by_token(con: sqlite3.Connection, token: str) -> Member | None:
    if not token:
        return None
    row = con.execute(
        "SELECT * FROM members WHERE token_hash = ? AND left_at IS NULL",
        (model.digest(token),),
    ).fetchone()
    return model.member_from(row) if row else None


def room_name(con: sqlite3.Connection, room_id: str) -> str:
    row = con.execute("SELECT name FROM rooms WHERE id = ?", (room_id,)).fetchone()
    return str(row["name"]) if row else ""
