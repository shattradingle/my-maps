"""Live TfL requests: journey plans and next departures.

The network and the cache live here; the shapes and parsers live in
transit_model. Users of this module can keep treating it as the whole TfL API.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .transit_model import (
    BUS_COLOR,
    DEFAULT_COLOR,
    LINE_COLORS,
    WALK_COLOR,
    Arrival,
    Journey,
    Leg,
    Stop,
    _parse_coords,
    line_color,
    parse_journeys,
    parse_leg,
)

__all__ = [
    "API",
    "BUS_COLOR",
    "DEFAULT_COLOR",
    "JOURNEY_TTL",
    "LINE_COLORS",
    "STOP_TTL",
    "STOP_TYPES",
    "TIMEOUT",
    "USER_AGENT",
    "WALK_COLOR",
    "Arrival",
    "Journey",
    "Leg",
    "Stop",
    "_parse_coords",
    "departures",
    "journeys",
    "line_color",
    "line_status",
    "parse_journeys",
    "parse_leg",
]

API = "https://api.tfl.gov.uk"
USER_AGENT = "my_maps/1.0"
TIMEOUT = 8.0
JOURNEY_TTL = 90.0
STOP_TTL = 60.0
LINE_STATUS_TTL = 120.0
STOP_TYPES = "NaptanPublicBusCoachTram,NaptanMetroStation,NaptanRailStation"
LINE_STATUS_PATH = "/Line/Mode/tube,overground,elizabeth-line,dlr/Status"

_CACHE: dict[str, tuple[float, object]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 256


@dataclass(frozen=True)
class LineStatus:
    """One tube/rail line's current service level, already parsed."""

    id: str
    name: str
    mode: str
    status: str
    reason: str

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "mode": self.mode,
            "status": self.status,
            "reason": self.reason,
        }


class UpstreamFailure(Exception):
    """A TfL call that failed, carrying whether trying again can help."""

    def __init__(self, message: str, error_code: str, retryable: bool):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.retryable = retryable

    def as_dict(self) -> dict:
        return {
            "error": self.message,
            "error_code": self.error_code,
            "retryable": self.retryable,
        }


def _get(path: str, params: dict | None = None) -> object:
    """One GET against TfL. Raises on a dead network so the caller can say why."""
    url = f"{API}{path}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
        return json.loads(resp.read())


def _cached(key: str, ttl: float, load) -> tuple[object, str | None]:
    """Serve from memory inside the TTL; otherwise load once and keep the result."""
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] > now:
            return hit[1], None
    try:
        value = load()
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:
        failure = _classify(exc)
        # an expired answer still beats no answer while TfL is down; only a
        # first-ever miss has nothing to fall back to
        if hit is not None:
            return hit[1], None
        return None, failure
    with _CACHE_LOCK:
        if len(_CACHE) >= _CACHE_MAX:
            expired = [k for k, (exp, _) in _CACHE.items() if exp <= now]
            for k in expired:
                _CACHE.pop(k, None)
            if len(_CACHE) >= _CACHE_MAX:
                _CACHE.pop(next(iter(_CACHE)), None)
        _CACHE[key] = (now + ttl, value)
    return value, None


def _classify(exc: Exception) -> UpstreamFailure:
    """One failure, named for a client that may retry: 5xx/429 yes, bad JSON no."""
    if isinstance(exc, urllib.error.HTTPError):
        retryable = exc.code == 429 or exc.code >= 500
        return UpstreamFailure(f"TfL said {exc.code}", "TFL_UPSTREAM", retryable)
    if isinstance(exc, ValueError):
        return UpstreamFailure(f"TfL sent nonsense: {exc}", "TFL_BAD_PAYLOAD", False)
    return UpstreamFailure(f"TfL unreachable: {exc}", "TFL_UNREACHABLE", True)


def journeys(
    from_pt: tuple[float, float],
    to_pt: tuple[float, float],
    when: str | None = None,
) -> dict:
    """Minutes, fare and the legs between two points, straight from TfL."""
    params = {}
    if when:
        params = {"time": when, "timeIs": "Departing"}
    key = f"j:{from_pt[0]:.5f},{from_pt[1]:.5f}:{to_pt[0]:.5f},{to_pt[1]:.5f}:{when or ''}"

    def load():
        payload = _get(
            f"/Journey/JourneyResults/{from_pt[0]},{from_pt[1]}"
            f"/to/{to_pt[0]},{to_pt[1]}",
            params,
        )
        return parse_journeys(payload)

    parsed, error = _cached(key, JOURNEY_TTL, load)
    if error:
        return {"ok": False, "journeys": [], **error.as_dict()}
    return {"ok": True, "journeys": [j.as_dict() for j in parsed]}


def _nearby_stops(lat: float, lon: float, radius: int) -> list[dict]:
    payload = _get(
        "/StopPoint",
        {"lat": lat, "lon": lon, "radius": radius, "stopTypes": STOP_TYPES},
    )
    rows = payload.get("stopPoints") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    stops = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("naptanId"):
            continue
        stops.append(
            {
                "id": str(row["naptanId"]),
                "name": str(row.get("commonName") or ""),
                "distance_m": round(row.get("distance") or 0),
                "modes": tuple(str(m) for m in (row.get("modes") or [])),
            }
        )
    stops.sort(key=lambda s: s["distance_m"])
    return stops[:2]


def _arrivals(stop_id: str) -> tuple[Arrival, ...]:
    payload = _get(f"/StopPoint/{stop_id}/Arrivals")
    if not isinstance(payload, list):
        return ()
    out = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        line = str(row.get("lineName") or "")
        mode = str(row.get("modeName") or "")
        out.append(
            Arrival(
                line=line,
                line_color=line_color(line, mode),
                destination=str(row.get("destinationName") or ""),
                seconds=int(row.get("timeToStation") or 0),
                mode=mode,
            )
        )
    out.sort(key=lambda a: a.seconds)
    return tuple(out)


def _parse_line_status(payload: object) -> tuple[LineStatus, ...]:
    """TfL's status array: anything missing becomes an honest empty field."""
    if not isinstance(payload, list):
        return ()
    out = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        statuses = row.get("lineStatuses")
        first = statuses[0] if isinstance(statuses, list) and statuses else None
        description = ""
        reason = ""
        if isinstance(first, dict):
            description = str(first.get("statusSeverityDescription") or "")
            reason = str(first.get("reason") or "")[:200]
        out.append(
            LineStatus(
                id=str(row.get("id") or ""),
                name=str(row.get("name") or ""),
                mode=str(row.get("modeName") or ""),
                status=description or "Good Service",
                reason=reason,
            )
        )
    return tuple(out)


def line_status() -> list[dict]:
    """Live service level per rail line; TfL being down is an empty list."""
    rows, error = _cached(
        "line-status",
        LINE_STATUS_TTL,
        lambda: _parse_line_status(_get(LINE_STATUS_PATH)),
    )
    if error or rows is None:
        return []
    return [row.as_dict() for row in rows]


def departures(lat: float, lon: float, radius: int = 600) -> dict:
    """The next buses and trains at the nearest one or two stops."""
    key = f"d:{lat:.5f},{lon:.5f}:{radius}"

    def load():
        stops = _nearby_stops(lat, lon, radius)
        built = []
        for stop in stops:
            built.append(
                Stop(
                    name=stop["name"],
                    distance_m=stop["distance_m"],
                    modes=stop["modes"],
                    arrivals=_arrivals(stop["id"]),
                )
            )
        return built

    stops, error = _cached(key, STOP_TTL, load)
    if error:
        return {"ok": False, "stops": [], **error.as_dict()}
    return {"ok": True, "stops": [s.as_dict() for s in stops]}
