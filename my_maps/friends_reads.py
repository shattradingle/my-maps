"""Read-only routes: trails, map search, routing, transit and static map assets.

Split from friends_server so the mutation routes stay on one screen and these
cheap lookups can be read (and bounded) on their own. Everything here answers
from the public London index or static cartography, never the personal map.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from . import friends_db as store
from . import friends_logic, friends_trails, offline, place_intel, places, tiles, transit
from . import friends_model as model

__all__ = [
    "GET_ROUTE_EXTRA",
    "TILE_PREFIX",
    "h_departures",
    "h_line_status",
    "h_meet_halfway",
    "h_offline_places",
    "h_place_detail",
    "h_places",
    "h_reverse",
    "h_route",
    "h_search",
    "h_tile",
    "h_timeline",
    "h_trails",
    "h_transit",
    "valid_zxy",
]

TILE_PREFIX = "/f/tiles/"
HHMM = re.compile(r"^\d{4}$")


def valid_zxy(zxy: str) -> bool:
    if not zxy.endswith(".mvt"):
        return False
    parts = zxy[:-4].split("/")
    # isdigit() alone accepts superscripts and other unicode digits
    return len(parts) == 3 and all(part.isascii() and part.isdigit() for part in parts)


def _ids(raw: str) -> list[str]:
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def _one(query: dict, name: str, default: str = "") -> str:
    return (query.get(name) or [default])[0]


def _limit(query: dict, default: int = 60, cap: int = 200, name: str = "limit") -> int:
    raw = _one(query, name, "")
    if not raw:
        return default
    try:
        return max(1, min(cap, int(raw)))
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _pair(query: dict, name: str) -> tuple[float, float]:
    """?from=lat,lon / ?to=lat,lon, the compact form the map app sends."""
    raw = _one(query, name)
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) != 2:
        raise ValueError(f"{name} must be lat,lon")
    return model.clean_point(parts[0], parts[1])


def h_trails(handler, member, _body, query: dict):
    hours = store.clamp_hours(_one(query, "hours", "6"))
    # one shared connection: an unlocked read can interleave with a ping write
    with handler.lock:
        trails = store.room_trails(
            handler.con,
            member.room_id,
            hours=hours,
            member_id=_one(query, "member_id") or None,
        )
    return handler._json({"ok": True, "hours": hours, "trails": trails})


def h_timeline(handler, member, _body, query: dict):
    member_id = _one(query, "member_id")
    date = _one(query, "date")
    if not member_id or not date:
        raise ValueError("need member_id and date=YYYY-MM-DD")
    with handler.lock:
        result = friends_trails.timeline(
            handler.con, member.room_id, member_id, date, requester_id=member.id
        )
    return handler._json({"ok": True, **result})


def h_meet_halfway(handler, member, _body, query: dict):
    mode = _one(query, "mode", "transit")
    ids = _ids(_one(query, "member_ids"))
    # snapshot under the lock, then spend the upstream routes outside it
    with handler.lock:
        members = store.active_members(handler.con, member.room_id)
    return handler._json(friends_logic.plan_halfway(members, ids, mode))


@dataclass(frozen=True)
class RoutePlan:
    """One normalised route: both upstreams land in the same client contract."""

    minutes: float
    distance_m: float | None
    summary: str
    line: list[list[float]]

    def as_dict(self) -> dict:
        return {
            "minutes": self.minutes,
            "distance_m": self.distance_m,
            "summary": self.summary,
            "line": self.line,
        }


def _num(value) -> float | None:
    """A number from an untrusted upstream payload, or None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _line_metres(line: list[list[float]]) -> float | None:
    if len(line) < 2:
        return None
    total = sum(
        model.metres(start[0], start[1], end[0], end[1])
        for start, end in itertools.pairwise(line)
    )
    return float(round(total))


def _transit_summary(journey: dict, minutes: float) -> str:
    legs = journey.get("legs") or []
    names = [str(leg.get("line") or "").strip() for leg in legs]
    label = " + ".join(dict.fromkeys(name for name in names if name)) or "TfL"
    return f"{label} · {minutes:g} min"[:80]


def _transit_plan(start, end, when: str | None) -> tuple[RoutePlan | None, int, list]:
    """TfL journey -> plan, the full journey list and the failure status."""
    try:
        result = transit.journeys(start, end, when)
    except (OSError, ValueError):
        return None, 502, []
    if not result.get("ok"):
        return None, 502, []
    journeys = result.get("journeys") or []
    if not journeys:
        return None, 404, []
    journey = journeys[0]
    minutes = round(_num(journey.get("duration_min")) or 0.0, 1)
    line = friends_logic._flatten(journey)
    plan = RoutePlan(
        minutes, _line_metres(line), _transit_summary(journey, minutes), line
    )
    return plan, 200, journeys


def _path_plan(start, end, mode: str) -> tuple[RoutePlan | None, int, list]:
    try:
        result = places.route(start, end, mode)
    except (OSError, ValueError):
        return None, 502, []
    if not result.get("ok"):
        # an unreachable router is worth retrying; a bad mode is not
        return None, 502 if result.get("retryable") else 404, []
    seconds = _num(result.get("seconds"))
    if seconds is None:
        return None, 502, []
    line = result.get("line") or []
    distance = _num(result.get("distance_m"))
    km = round(distance / 1000, 1) if distance is not None else 0.0
    summary = f"{mode.title()} · {km:g} km"
    steps = result.get("steps") or []
    return RoutePlan(round(seconds / 60.0, 1), distance, summary, line), 200, steps


def h_route(handler, _member, _body, query: dict):
    def one(name: str) -> float:
        return model.finite(_one(query, name), name)

    start = model.clean_point(one("from_lat"), one("from_lon"))
    end = model.clean_point(one("to_lat"), one("to_lon"))
    mode = _one(query, "mode", "foot").strip().lower()
    if mode not in friends_logic.MODES:
        raise ValueError("mode is transit|foot|bike|car")
    when = _one(query, "time", "").strip()
    if when and not HHMM.match(when):
        raise ValueError("time must be HHMM")
    plan, code, extra = (
        _transit_plan(start, end, when or None)
        if mode == "transit"
        else _path_plan(start, end, mode)
    )
    if plan is None:
        # iOS and Android v2 both read `error`, so no upstream shape leaks out
        return handler._json({"ok": False, "error": "no route"}, code)
    payload = {"ok": True, "mode": mode, **plan.as_dict()}
    if mode == "transit":
        # full multi-journey list, additive to the v2 top-level shape
        payload["journeys"] = extra
    else:
        payload["steps"] = extra
    return handler._json(payload)


def h_transit(handler, _member, _body, query: dict):
    start = _pair(query, "from")
    end = _pair(query, "to")
    when = _one(query, "time", "").strip()
    if when and not HHMM.match(when):
        raise ValueError("time must be HHMM")
    return handler._json(transit.journeys(start, end, when or None))


def h_departures(handler, _member, _body, query: dict):
    lat, lon = model.clean_point(_one(query, "lat"), _one(query, "lon"))
    radius = max(50, min(2000, _limit(query, 600, 2000, name="radius")))
    return handler._json(transit.departures(lat, lon, radius))


def h_line_status(handler, _member, _body, _query: dict):
    return handler._json({"ok": True, "lines": transit.line_status()})


def h_reverse(handler, _member, _body, query: dict):
    lat, lon = model.clean_point(_one(query, "lat"), _one(query, "lon"))
    return handler._json({"ok": True, **places.reverse_geocode(lat, lon)})


def h_places(handler, _member, _body, query: dict):
    raw = _one(query, "bbox")
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) != 4:
        raise ValueError("bbox must be south,west,north,east")
    try:
        south, west, north, east = (float(part) for part in parts)
    except ValueError as exc:
        raise ValueError("bbox must be south,west,north,east") from exc
    if not all(math.isfinite(v) for v in (south, west, north, east)):
        raise ValueError("bbox must be finite numbers")
    found = places.bbox_places(
        south, west, north, east, kind=_one(query, "kind"), limit=_limit(query, 60)
    )
    return handler._json({"ok": True, "places": found})


def h_offline_places(handler, _member, _body, query: dict):
    limit = _limit(query, 2500, 20_000)
    return handler._json({"ok": True, "places": offline.offline_places(limit)})


def h_search(handler, _member, _body, query: dict):
    term = _one(query, "q")
    near = None
    if _one(query, "lat") and _one(query, "lon"):
        near = model.clean_point(_one(query, "lat"), _one(query, "lon"))
    found = places.search(
        term,
        _limit(query, 12, 50),
        near,
        _one(query, "kind") or None,
    )
    return handler._json({"ok": True, "places": found})


def h_tile(handler, _member, _body, _query):
    zxy = urlparse(handler.path).path[len(TILE_PREFIX) :]
    if not valid_zxy(zxy):
        return handler._error(404, "tiles are /f/tiles/{z}/{x}/{y}.mvt")
    if not tiles.path().exists():
        return handler._json({"ok": False, "error": "tile archive missing"}, 503)
    if tiles.proxy(handler, zxy):
        return None
    tiles.ensure_running()
    if tiles.proxy(handler, zxy):
        return None
    return handler._json({"ok": False, "error": "tile reader not up"}, 503)


def h_place_detail(handler, member, _body, query: dict):
    lat, lon = model.clean_point(_one(query, "lat"), _one(query, "lon"))
    name = _one(query, "name", "")
    hours_hint = _one(query, "hours", "")
    detail = place_intel.place_detail(lat, lon, name, hours_hint)
    with handler.lock:
        rev = place_intel.list_reviews(handler.con, detail["place_key"], room_id=member.room_id)
    return handler._json({"ok": True, **detail, **rev})


GET_ROUTE_EXTRA = {
    "/f/trails": h_trails,
    "/f/timeline": h_timeline,
    "/f/meet-halfway": h_meet_halfway,
    "/f/route": h_route,
    "/f/transit": h_transit,
    "/f/departures": h_departures,
    "/f/line-status": h_line_status,
    "/f/reverse": h_reverse,
    "/f/places": h_places,
    "/f/place-detail": h_place_detail,
    "/f/offline-places": h_offline_places,
    "/f/search": h_search,
}
