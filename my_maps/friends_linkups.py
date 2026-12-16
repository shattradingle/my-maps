"""Meetup grouping: who is standing together, and when that meetup ends.

Pure geometry plus the one SQL cleanup, split from friends_live so the ping
path stays readable.
"""

from __future__ import annotations

import json
from itertools import combinations

from . import friends_model as model

__all__ = ["claim", "clusters", "expire_separated", "midpoint", "still_together"]


def together(left: model.Member, right: model.Member) -> bool:
    """Close AND both fixes recent: one stale dot is not a shared hangout."""
    if abs(left.updated_at - right.updated_at) > model.LINKUP_SYNC_S:
        return False
    return model.metres(left.lat, left.lon, right.lat, right.lon) <= model.LINKUP_M


def clusters(fresh: list[model.Member]) -> list[list[model.Member]]:
    """Connected components, so 3 mates at one table are ONE meetup, not three."""
    parent = {member.id: member.id for member in fresh}

    def root(member_id: str) -> str:
        while parent[member_id] != member_id:
            parent[member_id] = parent[parent[member_id]]
            member_id = parent[member_id]
        return member_id

    for left, right in combinations(fresh, 2):
        if together(left, right):
            parent[root(left.id)] = root(right.id)
    groups: dict[str, list[model.Member]] = {}
    for member in fresh:
        groups.setdefault(root(member.id), []).append(member)
    return [group for group in groups.values() if len(group) >= 2]


def midpoint(group: list[model.Member]) -> tuple[float, float]:
    return (
        round(sum(member.lat for member in group) / len(group), 6),
        round(sum(member.lon for member in group) / len(group), 6),
    )


def claim(rows, ids: tuple[str, ...]):
    """Reuse the biggest active row inside this group; fold the rest away."""
    wanted = set(ids)
    overlap = [row for row in rows if set(json.loads(row["member_ids"])) & wanted]
    inside = [row for row in overlap if set(json.loads(row["member_ids"])) <= wanted]
    keep = max(inside, key=lambda row: len(json.loads(row["member_ids"])), default=None)
    return keep, [row for row in overlap if row is not keep]


def still_together(ids: list[str], people: dict, now: int) -> bool:
    """Any member who left, ghosted, went stale or walked off ends the meetup."""
    present = []
    for member_id in ids:
        person = people.get(member_id)
        if person is None or person["left_at"] is not None or person["ghost_mode"]:
            return False
        if person["lat"] is None or person["lon"] is None:
            return False
        if now - int(person["updated_at"] or 0) > model.LINKUP_FRESH_S:
            return False
        present.append(person)
    if len(present) < 2:
        return False
    return all(
        model.metres(a["lat"], a["lon"], b["lat"], b["lon"]) <= model.LINKUP_SEPARATED_M
        for a, b in combinations(present, 2)
    )


def expire_separated(con, room_id: str, now: int) -> None:
    people = {
        row["id"]: row
        for row in con.execute(
            "SELECT id, lat, lon, ghost_mode, left_at, updated_at FROM members"
            " WHERE room_id = ?",
            (room_id,),
        )
    }
    rows = con.execute(
        "SELECT id, member_ids FROM linkups WHERE room_id = ? AND active = 1",
        (room_id,),
    ).fetchall()
    for row in rows:
        if not still_together(json.loads(row["member_ids"]), people, now):
            con.execute("UPDATE linkups SET active = 0 WHERE id = ?", (row["id"],))
