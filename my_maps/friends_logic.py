"""London lookups and the Meet Halfway solver for friend rooms.

Reuses the public place index and the local router/TfL clients; never opens the
personal map store.
"""

from __future__ import annotations

import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import friends_db as store
from . import friends_model as model
from . import places, routing, transit
from .friends_hubs import Place, candidate_hubs

__all__ = [
    "Place",
    "candidate_hubs",
    "meet_halfway",
    "nearest_place_label",
    "plan_halfway",
]

#: what a "let's meet here" point may be, in the search index's own vocabulary
HUB_KINDS = (
    "station",
    "subway entrance",
    "subway_entrance",
    "halt",
    "transit",
    "cafe",
    "restaurant",
    "fast food",
    "fast_food",
    "pub",
    "bar",
    "bakery",
    "park",
    "garden",
    "mall",
    "shopping centre",
    "market",
    "museum",
    "theatre",
    "cinema",
    "gallery",
    "landmark",
    "area",
    "college",
    "university",
    "town",
)
#: wider, coarser vocabulary used only when nothing walkable is indexed nearby
AREA_KINDS = ("area", "town", "borough", "station")
#: "in X" reads right for these; every other area kind is merely "near"
IN_KINDS = frozenset({"area", "town", "borough"})
MODES = ("transit", "foot", "bike", "car")
NEAR_M, AT_M = 350.0, 80.0
AREA_FALLBACK_M = 2500.0
SPOT_AT_M = 100.0
#: a room-wide halfway plan must not fan out into TfL rate-limit territory
MAX_HALFWAY_LEGS = 16


@dataclass(frozen=True)
class LegPlan:
    minutes: float | None
    summary: str
    line: list[list[float]]


def _near_point(lat: float, lon: float) -> tuple[float, float]:
    return float(lat), float(lon)


def _labelled(prefix: str, name: str) -> str:
    return f"{prefix} {name}"[:80]


def _spot_label(lat: float, lon: float, spots: list[dict] | None) -> str | None:
    """A room spot within 100m beats any hub the public index knows about."""
    best_distance, best_name = SPOT_AT_M, ""
    for spot in spots or []:
        try:
            distance = model.metres(lat, lon, float(spot["lat"]), float(spot["lon"]))
        except (KeyError, TypeError, ValueError):
            continue
        name = str(spot.get("name") or "").strip()[:60]
        if name and distance <= best_distance:
            best_distance, best_name = distance, name
    return _labelled("at", best_name) if best_name else None


def _first_label(hits: list[dict], limit: float) -> tuple[float, dict] | None:
    """Nearest hit that carries both a usable name and a real distance."""
    for hit in hits:
        distance = hit.get("distance_m")
        if (
            distance is not None
            and distance <= limit
            and str(hit.get("name") or "").strip()
        ):
            return float(distance), hit
    return None


def _area_label(lat: float, lon: float) -> str | None:
    """Describe the wider area when not even a hub is close enough to name."""
    try:
        hits = places.nearest_by_kind(
            AREA_KINDS, _near_point(lat, lon), 20, db=places.SEARCH_DB
        )
    except sqlite3.Error:
        return None
    found = _first_label(hits, AREA_FALLBACK_M)
    if found is None:
        return None
    _distance, hit = found
    prefix = "in" if str(hit.get("kind") or "") in IN_KINDS else "near"
    return _labelled(prefix, str(hit["name"]).strip()[:60])


def nearest_place_label(
    lat: float, lon: float, spots: list[dict] | None = None
) -> str | None:
    """'at Stratford Station' when close, 'in Stratford' when merely nearby."""
    spot_label = _spot_label(lat, lon, spots)
    if spot_label:
        return spot_label
    try:
        hits = places.nearest_by_kind(
            HUB_KINDS, _near_point(lat, lon), 40, db=places.SEARCH_DB
        )
    except sqlite3.Error:
        return None
    found = _first_label(hits, NEAR_M)
    if found is None:
        return _area_label(lat, lon)
    distance, hit = found
    prefix = "at" if distance < AT_M else "near"
    return _labelled(prefix, str(hit["name"]).strip()[:60])


def _flatten(journey: dict) -> list[list[float]]:
    line: list[list[float]] = []
    for leg in journey.get("legs") or []:
        for point in leg.get("coords") or []:
            if isinstance(point, (list, tuple)) and len(point) >= 2:
                try:
                    line.append([float(point[0]), float(point[1])])
                except (TypeError, ValueError):
                    continue
    return line


def _transit_once(start, end) -> LegPlan | None:
    try:
        result = transit.journeys(start, end)
    except (OSError, ValueError):
        return None
    journeys = result.get("journeys") if isinstance(result, dict) else None
    if not result.get("ok") or not journeys:
        return None
    journey = journeys[0]
    raw = journey.get("duration_min")
    # a 0-minute leg is real: the member is already standing at the hub
    if raw is None or isinstance(raw, bool):
        return None
    try:
        minutes = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(minutes) or minutes < 0:
        return None
    return LegPlan(minutes, f"{minutes:.0f} min by TfL", _flatten(journey))


def _transit_leg(
    origin: tuple[float, float], dest: tuple[float, float]
) -> LegPlan | None:
    """One brief retry for a TfL 429/blip, then give up on this hub.

    Never substitute a walk: four hours on foot is not a transit answer, and
    ranking it would hand the group a meeting point nobody can actually reach.
    """
    plan = _transit_once(origin, dest)
    if plan is None:
        plan = _transit_once(origin, dest)
    return plan


def _route_leg(
    origin: tuple[float, float], dest: tuple[float, float], mode: str
) -> LegPlan | None:
    try:
        result = routing.route(origin, dest, mode)
    except (OSError, ValueError):
        return None
    if not result.get("ok"):
        return None
    seconds = result.get("seconds")
    if seconds is None or isinstance(seconds, bool):
        return None
    try:
        sec_val = float(seconds)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(sec_val) or sec_val < 0:
        return None
    minutes = round(sec_val / 60, 1)
    summary = f"{minutes:g} min {mode}"
    return LegPlan(minutes, summary, result.get("line") or [])


def _leg(
    origin: tuple[float, float], dest: tuple[float, float], mode: str
) -> LegPlan | None:
    if mode == "transit":
        # a failed transit leg is unreachable, not a two-hour walk
        return _transit_leg(origin, dest)
    return _route_leg(origin, dest, mode)


def _centroid(members: list[store.Member]) -> tuple[float, float]:
    return (
        sum(member.lat for member in members) / len(members),
        sum(member.lon for member in members) / len(members),
    )


#: a hub one person cannot reach is not "nearby" for the group at any price
UNREACHABLE_PENALTY = 10_000.0


def _candidate(
    member_rows: list[store.Member], hub: Place, legs: list[LegPlan | None]
) -> dict | None:
    missing = sum(1 for leg in legs if leg is None)
    timed = [leg.minutes for leg in legs if leg is not None]
    if not timed:
        return None  # every route to this hub failed; it cannot be recommended
    max_min, avg_min = max(timed), sum(timed) / len(timed)
    # 1.3 on the worst leg, plus a hard penalty: a spot all can reach always
    # beats a closer one that strands somebody
    score = round(max_min * 1.3 + avg_min + missing * UNREACHABLE_PENALTY, 1)
    return {
        "name": hub.name,
        "kind": hub.kind,
        "lat": hub.lat,
        "lon": hub.lon,
        "max_min": round(max_min, 1),
        "avg_min": round(avg_min, 1),
        "unreachable_count": missing,
        "score": score,
        "legs": [
            {
                "member_id": member.id,
                "name": member.name,
                "emoji": member.emoji,
                "color": member.color,
                "minutes": None if leg is None else leg.minutes,
                "summary": "no route" if leg is None else leg.summary,
                "line": [] if leg is None else leg.line,
            }
            for member, leg in zip(member_rows, legs, strict=True)
        ],
    }


def plan_halfway(
    members: list[store.Member],
    member_ids: list[str] | None = None,
    mode: str = "transit",
) -> dict:
    """Pure solver over an already-snapshotted member list: no DB, no lock."""
    mode = str(mode or "transit").strip().lower()
    if mode not in MODES:
        raise ValueError("mode is transit|foot|bike|car")
    wanted = {str(value) for value in (member_ids or []) if str(value)}
    if wanted:
        members = [member for member in members if member.id in wanted]
    if len(members) < 2:
        raise ValueError("need at least two active members with a position")
    # cap hubs so hubs x members never exceeds the leg budget, and drop hubs
    # that point at the same spot: a duplicate point is a redundant TfL call
    unique: list[Place] = []
    for hub in candidate_hubs(_centroid(members)):
        key = (round(hub.lat, 5), round(hub.lon, 5))
        if all((round(other.lat, 5), round(other.lon, 5)) != key for other in unique):
            unique.append(hub)
    hubs = unique[: max(1, MAX_HALFWAY_LEGS // len(members))]
    jobs = [(member, hub) for hub in hubs for member in members]
    with ThreadPoolExecutor(max_workers=6) as pool:
        plans = list(
            pool.map(
                lambda job: _leg(
                    (job[0].lat, job[0].lon), (job[1].lat, job[1].lon), mode
                ),
                jobs,
            )
        )
    candidates = []
    for index, hub in enumerate(hubs):
        legs = plans[index * len(members) : (index + 1) * len(members)]
        candidate = _candidate(members, hub, legs)
        if candidate is not None:
            candidates.append(candidate)
    candidates.sort(key=lambda item: item["score"])
    shown = [member.as_dict() for member in members]
    reason = _blocked_reason(candidates)
    if reason:
        return {
            "ok": False,
            "mode": mode,
            "members": shown,
            "candidates": [],
            "reason": reason,
        }
    return {
        "ok": True,
        "mode": mode,
        "members": shown,
        "candidates": candidates[:3],
    }


def _blocked_reason(candidates: list[dict]) -> str | None:
    """No honest meeting point is better than a bogus one."""
    if not candidates:
        return "no route to any meeting point"
    if all(item["unreachable_count"] for item in candidates):
        return "no meeting point every member can reach"
    return None


def meet_halfway(
    con: sqlite3.Connection,
    room_id: str,
    member_ids: list[str] | None = None,
    mode: str = "transit",
) -> dict:
    """Snapshot members, then plan. Callers that already hold a snapshot (the
    server, under its lock) should call plan_halfway directly."""
    return plan_halfway(store.active_members(con, room_id), member_ids, mode)
