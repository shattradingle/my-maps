"""Fog of war: how much of London the room has uncovered, and where.

Split from friends_social because it is a different question with its own SQL:
capped cell lists for drawing, true SQL counts for the numbers people read.
"""

from __future__ import annotations

#: ~90m fog cell, and greater London's area, so a % means something real
CELL_KM2 = 0.00804
LONDON_KM2 = 1572.0
#: a room's composite fog payload is capped so a huge room cannot bloat it;
#: 20k oldest cells keeps a home and a college from being evicted
FOG_CELL_LIMIT = 20_000


def _scalar(con, sql: str, params: tuple) -> int:
    row = con.execute(sql, params).fetchone()
    return int(row[0]) if row else 0


def _leaderboard(con, room_id, since: int) -> list[dict]:
    rows = con.execute(
        "SELECT member_id, COUNT(*) AS cells,"
        " SUM(CASE WHEN first_seen >= ? THEN 1 ELSE 0 END) AS today_cells"
        " FROM fog_cells WHERE room_id = ?"
        " GROUP BY member_id ORDER BY cells DESC",
        (since, room_id),
    ).fetchall()
    return [
        {
            "member_id": row["member_id"],
            "cells": row["cells"],
            "km2": round(row["cells"] * CELL_KM2, 2),
            "today_cells": row["today_cells"] or 0,
        }
        for row in rows
    ]


def _mine_cells(con, room_id, me_id) -> list[list[int]]:
    rows = con.execute(
        "SELECT gx, gy FROM fog_cells WHERE room_id = ? AND member_id = ?"
        " ORDER BY first_seen ASC LIMIT ?",
        (room_id, me_id, FOG_CELL_LIMIT),
    )
    return [[row["gx"], row["gy"]] for row in rows]


def _group_cells(con, room_id) -> list[list[int]]:
    # oldest first, so a capped payload keeps home and college, not today's detour
    rows = con.execute(
        "SELECT gx, gy FROM fog_cells WHERE room_id = ?"
        " GROUP BY gx, gy ORDER BY MIN(first_seen) ASC LIMIT ?",
        (room_id, FOG_CELL_LIMIT),
    )
    return [[row["gx"], row["gy"]] for row in rows]


def _fog_totals(con, room_id, me_id, since: int) -> dict:
    """True counts come from SQL: the capped cell lists are for drawing only."""
    total_my = _scalar(
        con,
        "SELECT COUNT(*) FROM fog_cells WHERE room_id = ? AND member_id = ?",
        (room_id, me_id),
    )
    # ghosting hides live location, never where the room has already walked
    total_group = _scalar(
        con,
        "SELECT COUNT(DISTINCT gx || ',' || gy) FROM fog_cells WHERE room_id = ?",
        (room_id,),
    )
    today_my = _scalar(
        con,
        "SELECT COUNT(*) FROM fog_cells WHERE room_id = ? AND member_id = ?"
        " AND first_seen >= ?",
        (room_id, me_id, since),
    )
    today_group = _scalar(
        con,
        "SELECT COUNT(DISTINCT gx || ',' || gy) FROM fog_cells WHERE room_id = ?"
        " AND first_seen >= ?",
        (room_id, since),
    )
    group_km2 = round(total_group * CELL_KM2, 2)
    return {
        "total_my_cells": total_my,
        "total_group_cells": total_group,
        "today_my_cells": today_my,
        "today_group_cells": today_group,
        "my_km2": round(total_my * CELL_KM2, 2),
        "group_km2": group_km2,
        "london_pct": round(min(100.0, (group_km2 / LONDON_KM2) * 100.0), 3),
    }


def fog_state(con, room_id, me_id, now: int) -> dict:
    since = now - 86400
    return {
        "leaderboard": _leaderboard(con, room_id, since),
        "my_cells": _mine_cells(con, room_id, me_id),
        "group_cells": _group_cells(con, room_id),
        **_fog_totals(con, room_id, me_id, since),
    }
