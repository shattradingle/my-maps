"""Routing through the local GraphHopper, with every upstream field guarded."""

from __future__ import annotations

import http.client
import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["PROFILES", "ROUTER", "ROUTER_TIMEOUT", "route", "router_ready"]

ROUTER = os.environ.get("MYMAPS_ROUTER", "http://127.0.0.1:8989")
ROUTER_TIMEOUT = float(os.environ.get("MYMAPS_ROUTER_TIMEOUT", "12"))

PROFILES = {
    "foot": "foot",
    "walk": "foot",
    "bike": "bike",
    "cycle": "bike",
    "car": "car",
    "drive": "car",
}


def router_ready(timeout: float = 0.4) -> bool:
    """Is GraphHopper answering? A health probe, never a route calculation."""
    try:
        with urllib.request.urlopen(f"{ROUTER}/health", timeout=timeout) as resp:
            return resp.status < 500
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def _number(value) -> float:
    """A JSON field that should be a number, with a safe default."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _route_error(message: str, code: str, retryable: bool) -> dict:
    return {
        "ok": False,
        "error": message,
        "error_code": code,
        "retryable": retryable,
    }


def _steps(path: dict) -> list[dict]:
    """Instructions thin enough to draw; a missing field is noise, not a crash."""
    instructions = path.get("instructions")
    if not isinstance(instructions, list):
        return []
    steps = []
    for step in instructions:
        if not isinstance(step, dict):
            continue
        distance = _number(step.get("distance"))
        if distance <= 8:
            continue
        steps.append(
            {
                "text": str(step.get("text") or ""),
                "street": str(step.get("street_name") or ""),
                "distance_m": round(distance),
                "seconds": round(_number(step.get("time")) / 1000),
            }
        )
    return steps


def _line(path: dict) -> list[list[float]] | None:
    points = path.get("points")
    coords = points.get("coordinates") if isinstance(points, dict) else None
    if not isinstance(coords, list):
        return None
    line = []
    for pair in coords:
        if not isinstance(pair, (list, tuple)) or len(pair) < 2:
            continue
        try:
            lat_f, lon_f = float(pair[1]), float(pair[0])
            if math.isfinite(lat_f) and math.isfinite(lon_f):
                line.append([round(lat_f, 6), round(lon_f, 6)])
        except (TypeError, ValueError):
            continue
    return line


def route(
    start: tuple[float, float],
    end: tuple[float, float],
    mode: str = "foot",
) -> dict:
    """One route, normalised: distance, time, a line, and plain-English steps."""
    profile = PROFILES.get(str(mode or "foot").strip().lower())
    if profile is None:
        return _route_error("mode is foot|bike|car", "BAD_MODE", retryable=False)
    query = urllib.parse.urlencode(
        {
            "point": [f"{start[0]},{start[1]}", f"{end[0]},{end[1]}"],
            "profile": profile,
            "locale": "en",
            "instructions": "true",
            "points_encoded": "false",
            "calc_points": "true",
        },
        doseq=True,
    )
    url = f"{ROUTER}/route?{query}"
    try:
        with urllib.request.urlopen(url, timeout=ROUTER_TIMEOUT) as resp:
            body = json.loads(resp.read())
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        return _route_error(f"router unreachable: {exc}", "ROUTER_DOWN", retryable=True)
    except ValueError as exc:
        return _route_error(
            f"router sent nonsense: {exc}", "ROUTER_BAD_PAYLOAD", retryable=False
        )

    paths = body.get("paths") if isinstance(body, dict) else None
    if not isinstance(paths, list) or not paths:
        message = body.get("message") if isinstance(body, dict) else None
        return _route_error(
            str(message or "no route")[:200], "NO_ROUTE", retryable=False
        )
    path = paths[0]
    if not isinstance(path, dict):
        return _route_error(
            "router sent no path object", "ROUTER_BAD_PAYLOAD", retryable=False
        )
    distance = path.get("distance")
    time_s = path.get("time")
    line = _line(path)
    if (
        isinstance(distance, bool)
        or isinstance(time_s, bool)
        or not isinstance(distance, (int, float))
        or not isinstance(time_s, (int, float))
        or not math.isfinite(distance)
        or not math.isfinite(time_s)
    ):
        return _route_error(
            "router sent a path without distance/time",
            "ROUTER_BAD_PAYLOAD",
            retryable=False,
        )
    if line is None:
        return _route_error(
            "router sent a path without points", "ROUTER_BAD_PAYLOAD", retryable=False
        )
    return {
        "ok": True,
        "mode": profile,
        "distance_m": round(distance),
        "seconds": round(time_s / 1000),
        "line": line,
        "steps": _steps(path),
    }
