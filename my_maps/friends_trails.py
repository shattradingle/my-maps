"""Breadcrumb trails: a bounded, ordered walk line per non-ghost member.

Split from friends_live so the live file stays about current state, not history.
"""

from __future__ import annotations

import itertools
import math
import sqlite3
from datetime import datetime, timedelta

from . import friends_model as model

__all__ = ["clamp_hours", "room_trails", "timeline"]

#: a trail is cheap to draw; six hours of a whole room still has to be bounded
TRAIL_HOURS_MIN, TRAIL_HOURS_MAX = 0.25, 48.0
TRAIL_POINT_CAP = 160
TRAIL_GAP_M, TRAIL_GAP_S = 25.0, 180
#: a stop is a run of fixes inside one small circle for two minutes or more
STOP_RADIUS_M, MIN_DWELL_S = 60.0, 120
TIMELINE_POINT_CAP = 80


def clamp_hours(hours: float = 6.0) -> float:
    # nan/inf must fail loudly: clamping them silently would answer a bad query
    value = model.finite(hours, "hours")
    return min(TRAIL_HOURS_MAX, max(TRAIL_HOURS_MIN, value))


def _trail_point(row: sqlite3.Row) -> dict:
    return {
        "lat": row["lat"],
        "lon": row["lon"],
        "ts": row["ts"],
        "speed_mps": row["speed_mps"],
        "motion": row["motion"],
    }


def _downsample(points: list[dict]) -> list[dict]:
    """Keep the shape of a walk without shipping every 30-second fix."""
    if not points:
        return []
    kept = [points[0]]
    for point in points[1:]:
        last = kept[-1]
        if (
            model.metres(last["lat"], last["lon"], point["lat"], point["lon"])
            >= TRAIL_GAP_M
            or point["ts"] - last["ts"] >= TRAIL_GAP_S
        ):
            kept.append(point)
    if kept[-1] is not points[-1]:
        kept.append(points[-1])
    if len(kept) <= TRAIL_POINT_CAP:
        return kept
    step = math.ceil(len(kept) / TRAIL_POINT_CAP)
    sampled = kept[::step]
    if sampled[-1] is not kept[-1]:
        sampled.append(kept[-1])
    return sampled


def _day_bounds(date: str) -> tuple[int, int]:
    """Local midnight to local midnight: a day is how the person lived it."""
    try:
        start = datetime.strptime(str(date), "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("date must be YYYY-MM-DD") from exc
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def _common(values) -> str:
    counts: dict[str, int] = {}
    for value in values:
        word = str(value or "")
        if word:
            counts[word] = counts.get(word, 0) + 1
    return max(counts, key=counts.get) if counts else ""


def _run_end(points: list[dict], start: int) -> int:
    """Last index still within the stop circle of the run's first point."""
    end = start
    while end + 1 < len(points) and (
        model.metres(
            points[start]["lat"],
            points[start]["lon"],
            points[end + 1]["lat"],
            points[end + 1]["lon"],
        )
        <= STOP_RADIUS_M
    ):
        end += 1
    return end


def _stop(points: list[dict], start: int, end: int) -> dict:
    run = points[start : end + 1]
    return {
        "place_name": _common(point["place_name"] for point in run),
        "start_ts": run[0]["ts"],
        "end_ts": run[-1]["ts"],
        "dwell_s": run[-1]["ts"] - run[0]["ts"],
        "lat": round(sum(point["lat"] for point in run) / len(run), 6),
        "lon": round(sum(point["lon"] for point in run) / len(run), 6),
    }


def _leg(points: list[dict], start: int, end: int) -> dict:
    run = points[start : end + 1]
    distance = sum(
        model.metres(left["lat"], left["lon"], right["lat"], right["lon"])
        for left, right in itertools.pairwise(run)
    )
    coords = [[point["lat"], point["lon"]] for point in run]
    if len(coords) > TIMELINE_POINT_CAP:
        step = math.ceil(len(coords) / TIMELINE_POINT_CAP)
        sampled = coords[::step]
        if sampled[-1] != coords[-1]:
            sampled.append(coords[-1])
        coords = sampled
    return {
        "mode": _common(point["motion"] for point in run),
        "start_ts": run[0]["ts"],
        "end_ts": run[-1]["ts"],
        "distance_m": round(distance),
        "points": coords,
    }


def _segment(points: list[dict]) -> tuple[list[dict], list[dict]]:
    """Walk the day once: stationary runs become stops, the gaps become legs."""
    stops: list[dict] = []
    legs: list[dict] = []
    index, count = 0, len(points)
    while index < count:
        end = _run_end(points, index)
        if end > index and points[end]["ts"] - points[index]["ts"] >= MIN_DWELL_S:
            stops.append(_stop(points, index, end))
            index = end + 1
            continue
        leg_start = index
        index = end + 1
        while index < count:
            run = _run_end(points, index)
            if run > index and points[run]["ts"] - points[index]["ts"] >= MIN_DWELL_S:
                break
            index = run + 1
        # include the first fix of the next stationary run: the walk to the
        # door is still part of getting there
        legs.append(_leg(points, leg_start, min(index, count - 1)))
    return stops, legs


def timeline(
    con: sqlite3.Connection,
    room_id: str,
    member_id: str,
    date: str,
    *,
    requester_id: str | None = None,
) -> dict:
    """One member's day: where they stopped and how they got between stops."""
    begin, end = _day_bounds(date)
    member = con.execute(
        "SELECT id, name, ghost_mode, left_at FROM members WHERE id = ? AND room_id = ?",
        (str(member_id or ""), room_id),
    ).fetchone()
    if member is None:
        raise LookupError("no such member in this room")
    # ghosts and departed members never leak historical positions to other members
    hidden = (bool(member["ghost_mode"]) or member["left_at"] is not None) and (
        requester_id is not None and member["id"] != requester_id
    )
    if hidden:
        return {
            "member_id": member_id,
            "name": member["name"],
            "date": date,
            "stops": [],
            "legs": [],
        }
    rows = con.execute(
        "SELECT lat, lon, ts, speed_mps, motion, place_name FROM pings"
        " WHERE room_id = ? AND member_id = ? AND ts >= ? AND ts < ?"
        " ORDER BY ts ASC",
        (room_id, member_id, begin, end),
    ).fetchall()
    points = [dict(row) for row in rows]
    stops, legs = _segment(points)
    return {
        "member_id": member_id,
        "name": member["name"],
        "date": date,
        "stops": stops,
        "legs": legs,
    }


def _trail_members(con, room_id: str, member_id: str | None) -> list[sqlite3.Row]:
    sql = (
        "SELECT id, name, color FROM members WHERE room_id = ?"
        " AND ghost_mode = 0 AND left_at IS NULL"
    )
    params: list = [room_id]
    if member_id:
        sql += " AND id = ?"
        params.append(member_id)
    return con.execute(f"{sql} ORDER BY name", params).fetchall()


def room_trails(
    con: sqlite3.Connection,
    room_id: str,
    *,
    hours: float = 6.0,
    member_id: str | None = None,
    now: int | None = None,
) -> list[dict]:
    """Ordered, downsampled breadcrumbs per non-ghost member; ghosts have none."""
    now = model.now_s(now)
    hours = clamp_hours(hours)
    since = now - int(hours * 3600)
    trails = []
    for member in _trail_members(con, room_id, member_id):
        rows = con.execute(
            "SELECT lat, lon, ts, speed_mps, motion FROM pings"
            " WHERE room_id = ? AND member_id = ? AND ts >= ? ORDER BY ts ASC",
            (room_id, member["id"], since),
        ).fetchall()
        points = _downsample([_trail_point(row) for row in rows])
        if not points:
            continue
        trails.append(
            {
                "member_id": member["id"],
                "name": member["name"],
                "color": member["color"],
                "points": points,
            }
        )
    return trails
