"""The shapes and parsers for a TfL answer. Pure, no network.

Kept apart from transit.py so the parsing can be tested without a request and
the request code can stay about timeouts and caching.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

JOURNEY_TTL = 90.0
STOP_TTL = 60.0

#: official TfL line colours, keyed by the name on the route option
LINE_COLORS = {
    "victoria": "#0098D4",
    "piccadilly": "#003688",
    "northern": "#52525B",
    "central": "#E32017",
    "jubilee": "#A0A5A9",
    "bakerloo": "#B36305",
    "circle": "#FFD300",
    "district": "#00782A",
    "metropolitan": "#9B0056",
    "hammersmith & city": "#F3A9BB",
    "hammersmith and city": "#F3A9BB",
    "waterloo & city": "#95CDBA",
    "elizabeth": "#6950A1",
    "overground": "#EE7C0E",
    "mildmay": "#EE7C0E",
    "windrush": "#EE7C0E",
    "weaver": "#EE7C0E",
    "lioness": "#EE7C0E",
    "suffragette": "#EE7C0E",
    "liberty": "#EE7C0E",
    "dlr": "#00A4A7",
}
BUS_COLOR = "#DC241F"
WALK_COLOR = "#38BDF8"
DEFAULT_COLOR = "#64748B"

#: stop types the nearby stop search may return
STOP_TYPES = "NaptanPublicBusCoachTram,NaptanMetroStation,NaptanRailStation"


@dataclass(frozen=True)
class Leg:
    mode: str
    line: str
    line_color: str
    direction: str
    departure: str
    arrival: str
    duration_min: int
    stops_count: int
    summary: str
    coords: tuple[tuple[float, float], ...] = ()
    disruptions: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "line": self.line,
            "line_color": self.line_color,
            "direction": self.direction,
            "departure": self.departure,
            "arrival": self.arrival,
            "duration_min": self.duration_min,
            "stops_count": self.stops_count,
            "summary": self.summary,
            "coords": [[lat, lon] for lat, lon in self.coords],
            "disruptions": list(self.disruptions),
        }


@dataclass(frozen=True)
class Journey:
    duration_min: int
    start_time: str
    arrival_time: str
    fare_pence: int | None
    legs: tuple[Leg, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict:
        return {
            "duration_min": self.duration_min,
            "start_time": self.start_time,
            "arrival_time": self.arrival_time,
            "fare_pence": self.fare_pence,
            "legs": [leg.as_dict() for leg in self.legs],
        }


@dataclass(frozen=True)
class Arrival:
    line: str
    line_color: str
    destination: str
    seconds: int
    mode: str

    def as_dict(self) -> dict:
        return {
            "line": self.line,
            "line_color": self.line_color,
            "destination": self.destination,
            "seconds": self.seconds,
            "mode": self.mode,
        }


@dataclass(frozen=True)
class Stop:
    name: str
    distance_m: int
    modes: tuple[str, ...]
    arrivals: tuple[Arrival, ...] = ()

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "distance_m": self.distance_m,
            "modes": list(self.modes),
            "arrivals": [a.as_dict() for a in self.arrivals],
        }


def line_color(name: str, mode: str = "") -> str:
    """The colour a Londoner expects for this service, official hex or a grey."""
    lowered = (name or "").strip().lower()
    if mode == "walking" or lowered in ("walking", "walk"):
        return WALK_COLOR
    if mode in ("bus", "bus-overground") or lowered.isdigit():
        return BUS_COLOR
    for key, colour in LINE_COLORS.items():
        if key in lowered:
            return colour
    return DEFAULT_COLOR


def _parse_coords(raw: object) -> tuple[tuple[float, float], ...]:
    """lineString is a JSON array hidden inside a JSON string. Never trust it."""
    if not isinstance(raw, str) or not raw:
        return ()
    try:
        points = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(points, list):
        return ()
    out = []
    for pair in points:
        if (
            isinstance(pair, (list, tuple))
            and len(pair) >= 2
            and isinstance(pair[0], (int, float))
            and isinstance(pair[1], (int, float))
        ):
            out.append((float(pair[0]), float(pair[1])))
    return tuple(out)


def _route_name(leg: dict) -> str:
    options = leg.get("routeOptions")
    if isinstance(options, list) and options and isinstance(options[0], dict):
        return str(options[0].get("name") or "")
    return ""


def _leg_disruptions(leg: dict) -> tuple[str, ...]:
    rows = leg.get("disruptions")
    if not isinstance(rows, list):
        return ()
    out = []
    for row in rows:
        if isinstance(row, dict) and row.get("description"):
            out.append(str(row["description"]))
    return tuple(out)


def parse_leg(raw: dict) -> Leg:
    """One leg of a journey, flattened to the fields the phone draws."""
    mode = str((raw.get("mode") or {}).get("name") or "")
    line = _route_name(raw)
    direction = str(raw.get("direction") or "")
    if not direction:
        direction = str((raw.get("departurePoint") or {}).get("commonName") or "")
    path = raw.get("path") or {}
    stops = path.get("stopPoints") or []
    return Leg(
        mode=mode,
        line=line,
        line_color=line_color(line, mode),
        direction=direction,
        departure=str((raw.get("departurePoint") or {}).get("commonName") or ""),
        arrival=str((raw.get("arrivalPoint") or {}).get("commonName") or ""),
        duration_min=int(raw.get("duration") or 0),
        stops_count=len(stops) if isinstance(stops, list) else 0,
        summary=str((raw.get("instruction") or {}).get("summary") or ""),
        coords=_parse_coords(path.get("lineString")),
        disruptions=_leg_disruptions(raw),
    )


def _fare_pence(raw: dict) -> int | None:
    fare = raw.get("fare")
    if not isinstance(fare, dict):
        return None
    cost = fare.get("totalCost")
    if isinstance(cost, (int, float)) and cost > 0:
        return round(cost)
    return None


def parse_journeys(payload: object) -> list[Journey]:
    """Up to three journeys from TfL's answer. Anything odd is dropped, not raised."""
    if not isinstance(payload, dict):
        return []
    journeys = payload.get("journeys")
    if not isinstance(journeys, list):
        return []
    out = []
    for raw in journeys[:3]:
        if not isinstance(raw, dict):
            continue
        legs_raw = raw.get("legs")
        legs = tuple(
            parse_leg(leg)
            for leg in (legs_raw if isinstance(legs_raw, list) else [])
            if isinstance(leg, dict)
        )
        out.append(
            Journey(
                duration_min=int(raw.get("duration") or 0),
                start_time=str(raw.get("startDateTime") or ""),
                arrival_time=str(raw.get("arrivalDateTime") or ""),
                fare_pence=_fare_pence(raw),
                legs=legs,
            )
        )
    return out
