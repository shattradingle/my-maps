"""Meeting-point selection: which nearby places are real hangout hubs.

Split from friends_logic so the halfway solver stays about times, not place
vocabulary. Reads the public search index only.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import friends_model as model
from . import places

__all__ = ["HUB_RADIUS_M", "HUB_RADIUS_WIDE_M", "Place", "candidate_hubs"]


#: what a group can actually meet at: interchanges, squares, parks, hangouts.
#: Fast food, benches and subway mouths are excluded on purpose - nobody wants
#: to be routed to a bin. Verified against search.db's own kind vocabulary.
MEET_HUB_KINDS = (
    "station",
    "area",
    "town",
    "mall",
    "shopping centre",
    "shopping_centre",
    "park",
    "landmark",
    "square",
    "market",
)
#: stations and named areas beat a generic landmark when they sit close together
HUB_PRIORITY = {
    "station": 0,
    "area": 1,
    "town": 2,
    "mall": 3,
    "shopping centre": 3,
    "shopping_centre": 3,
    "park": 4,
    "square": 5,
    "landmark": 6,
    "market": 7,
}
HUB_RADIUS_M = 2500.0
#: sparse edge of London: widen once before giving up on a real hub
HUB_RADIUS_WIDE_M = 3000.0
#: one meeting point, not four names for the same station exit
HUB_DEDUPE_M = 250.0
#: the index caps its own result list, so ask for as much as it will give
HUB_LOOKUP = 50


@dataclass(frozen=True)
class Place:
    """One meeting-point candidate: name, index kind and a real position."""

    name: str
    kind: str
    lat: float
    lon: float

    @classmethod
    def from_hit(cls, hit: dict) -> Place | None:
        try:
            return cls(
                str(hit["name"]), str(hit["kind"]), float(hit["lat"]), float(hit["lon"])
            )
        except (KeyError, TypeError, ValueError):
            return None


def _hub_hits(centre: tuple[float, float]) -> list[dict]:
    try:
        return places.nearest_by_kind(
            MEET_HUB_KINDS, centre, HUB_LOOKUP, db=places.SEARCH_DB
        )
    except sqlite3.Error:
        return []


def _kind_rank(hit: dict) -> int:
    kind = str(hit.get("kind") or "").strip().lower()
    return HUB_PRIORITY.get(kind, 99)


def _by_distance(hit: dict) -> float:
    distance = hit.get("distance_m")
    return 1e9 if distance is None else float(distance)


def _pick_hubs(hits: list[dict], limit: int, radius: float) -> list[Place]:
    """Nearest first, folded to one hub per 250m (the best kind wins that spot)."""
    hubs: list[Place] = []
    for hit in sorted(hits, key=_by_distance):
        if _by_distance(hit) > radius:
            continue
        place = Place.from_hit(hit)
        if place is None or any(place.name == seen.name for seen in hubs):
            continue
        same_spot = next(
            (
                seen
                for seen in hubs
                if model.metres(place.lat, place.lon, seen.lat, seen.lon) < HUB_DEDUPE_M
            ),
            None,
        )
        if same_spot is not None:
            # a park behind a station is the same meeting point: keep the station
            if _kind_rank(hit) < HUB_PRIORITY.get(same_spot.kind, 99):
                hubs[hubs.index(same_spot)] = place
            continue
        hubs.append(place)
        if len(hubs) >= limit:
            break
    return hubs


def candidate_hubs(centre: tuple[float, float], limit: int = 4) -> list[Place]:
    """Up to four real hangout hubs near the group centroid."""
    hits = _hub_hits(centre)
    hubs = _pick_hubs(hits, limit, HUB_RADIUS_M)
    if not hubs:
        # sparse edge of London: go wider before falling back to the centroid
        hubs = _pick_hubs(hits, limit, HUB_RADIUS_WIDE_M)
    if not hubs:
        # no index on this box: the centroid is still a sane meeting point
        hubs.append(Place("meeting point", "centroid", centre[0], centre[1]))
    return hubs
