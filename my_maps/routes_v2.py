"""The /v2 routes: everything the phone asks for, kept out of server.py.

Each route is a small function that parses its query, calls one module, and
answers. The handler object is passed in so this file never owns a connection.
"""

from __future__ import annotations

import math
import mimetypes
import re
import sqlite3
from urllib.parse import parse_qs, unquote

from . import (
    apk,
    clock,
    config,
    db,
    pack,
    place_intel,
    places,
    radar,
    sync,
    tiles,
    transit,
)

MODES = {"all", "live", "recent", "habit"}
FILTERS = {"all", "watchlist", "taste", "met"}
HHMM = re.compile(r"^\d{4}$")
HANDLE = re.compile(r"^[\w.-]{1,64}$", re.UNICODE)


def _text(q: dict, key: str, default: str = "") -> str:
    return (q.get(key) or [default])[0]


def _int(q: dict, key: str, default: int) -> int:
    raw = _text(q, key)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _coord(q: dict, lat_key: str, lon_key: str) -> tuple[float, float] | None:
    try:
        lat, lon = float(q[lat_key][0]), float(q[lon_key][0])
    except (KeyError, IndexError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


def _notes(h) -> dict[str, dict]:
    with h.lock:
        return db.person_notes(h.con)


def _delta(h, q: dict) -> None:
    since = max(0, _int(q, "since", 0))
    limit = max(1, min(5000, _int(q, "limit", 2000)))
    with h.lock:
        payload = sync.delta(h.con, since, limit)
    h._json(payload)


def _search(h, q: dict) -> None:
    near = _coord(q, "lat", "lon") if q.get("lat") and q.get("lon") else None
    results = places.search(
        _text(q, "q"), _int(q, "limit", 12), near, _text(q, "kind") or None
    )
    h._json({"results": results})


def _route(h, q: dict) -> None:
    start = _coord(q, "from_lat", "from_lon")
    end = _coord(q, "to_lat", "to_lon")
    if start is None or end is None:
        return h._error(400, "need from_lat/from_lon/to_lat/to_lon")
    result = places.route(start, end, _text(q, "mode", "foot"))
    if result.get("ok"):
        return h._json(result)
    # a router that is down can be retried by the phone; a bad mode cannot
    h._json(result, 503 if result.get("retryable") else 502)


def _transit(h, q: dict) -> None:
    start = _coord(q, "from_lat", "from_lon")
    end = _coord(q, "to_lat", "to_lon")
    when = _text(q, "time")
    if start is None or end is None:
        return h._error(400, "need from_lat/from_lon/to_lat/to_lon")
    if when and not HHMM.match(when):
        return h._error(400, "time must be HHMM")
    h._json(transit.journeys(start, end, when or None))


def _departures(h, q: dict) -> None:
    point = _coord(q, "lat", "lon")
    if point is None:
        return h._error(400, "need lat/lon")
    radius = max(50, min(2000, _int(q, "radius", 600)))
    h._json(transit.departures(point[0], point[1], radius))


def _offline(h, q: dict) -> None:
    limit = max(1, min(20_000, _int(q, "limit", 2500)))
    h._json({"places": places.offline_places(limit)})


def _radar(h, q: dict) -> None:
    point = _coord(q, "lat", "lon")
    if point is None:
        return h._error(400, "need lat/lon")
    mode = _text(q, "mode", "all")
    filt = _text(q, "filter", "all")
    if mode not in MODES:
        return h._error(400, "mode is all|live|recent|habit")
    if filt not in FILTERS:
        return h._error(400, "filter is all|watchlist|taste|met")
    hour = _int(q, "hour", -1)
    dow = _int(q, "dow", -1)
    payload = radar.radar(
        point[0],
        point[1],
        radius_m=max(100, min(50_000, _int(q, "radius_m", 3000))),
        mode=mode,
        filter=filt,
        hour=hour if 0 <= hour <= 23 else None,
        dow=dow if 0 <= dow <= 6 else None,
        notes=_notes(h),
    )
    h._json(payload)


def _brief(h, q: dict) -> None:
    start = _coord(q, "from_lat", "from_lon")
    end = _coord(q, "to_lat", "to_lon")
    if start is None or end is None:
        return h._error(400, "need from_lat/from_lon/to_lat/to_lon")
    hour = _int(q, "hour", -1)
    dow = _int(q, "dow", -1)
    with h.lock:
        spots = db.all_spots(h.con)
    h._json(
        radar.brief(
            start,
            end,
            _text(q, "label"),
            hour=hour if 0 <= hour <= 23 else None,
            dow=dow if 0 <= dow <= 6 else None,
            spots=spots,
            notes=_notes(h),
        )
    )


def _person(h, route: str) -> None:
    handle = unquote(route[len("/v2/person/") :]).strip("/")
    if not HANDLE.match(handle):
        return h._error(404, "no such person")
    h._json(radar.person(handle, _notes(h)))


def _thumb(h, route: str) -> None:
    item_id = unquote(route[len("/v2/thumb/") :]).strip("/")
    if not item_id or len(item_id) > 200:
        return h._error(404, "no picture for that pin")
    path = sync.thumb_path(item_id)
    if path is None:
        return h._error(404, "no picture for that pin")
    roots = (
        config.INSTA_THUMBS.resolve(),
        (config.STORY_DIR / "runs").resolve(),
        (config.STORY_DIR / "media").resolve(),
    )
    try:
        target = path.resolve()
    except OSError:
        return h._error(404, "no picture for that pin")
    # the thumbnail column is somebody else's data: a row pointing at
    # /etc/passwd must not become a file read
    if not any(target.is_relative_to(r) for r in roots) or not target.is_file():
        return h._error(404, "no picture for that pin")
    h._send(
        200,
        target.read_bytes(),
        mimetypes.guess_type(target.name)[0] or "image/jpeg",
        {"Cache-Control": "private, max-age=604800"},
    )


def _pack(h, _q: dict) -> None:
    return h._send_pack()


def _apk_meta(h, _q: dict) -> None:
    h._json(apk.meta().as_dict())


def _apk(h, _q: dict) -> None:
    path = config.apk_path()
    if not path.is_file():
        return h._error(404, "no apk staged")
    # HEAD is dispatched through do_GET, so the method decides the body, not the route
    apk.serve_apk(h, path, head_only=h.command == "HEAD")


def _health(h, _q: dict) -> None:
    """Everything an app needs to decide whether it can draw right now."""
    archive = tiles.path()
    exists = archive.is_file()
    staged = apk.meta()
    with h.lock:
        try:
            h.con.execute("SELECT 1").fetchone()
            db_ok = True
        except sqlite3.Error:
            db_ok = False
    h._json(
        {
            "ok": db_ok,
            "tiles_ready": tiles.ready(),
            "router_ready": places.router_ready(),
            "db_ok": db_ok,
            "pack_exists": exists,
            "pack_bytes": archive.stat().st_size if exists else 0,
            "pack_etag": pack.etag(archive),
            "apk_available": staged.available,
            "apk_version_code": staged.version_code,
            "apk_version_name": staged.version_name,
            "apk_bytes": staged.bytes,
            "apk_sha256": staged.sha256,
            "apk_etag": staged.etag,
            "apk_notes": staged.notes,
            "server_time": clock.now_iso(),
        }
    )


def _place_detail(h, q: dict) -> None:
    point = _coord(q, "lat", "lon")
    if point is None:
        return h._error(400, "need lat/lon")
    name = _text(q, "name", "")
    hours_hint = _text(q, "hours", "")
    detail = place_intel.place_detail(point[0], point[1], name, hours_hint)
    with h.lock:
        rev = place_intel.list_reviews(h.con, detail["place_key"])
    h._json({"ok": True, **detail, **rev})


def v2_place_review(h, body: dict) -> None:
    raw_lat, raw_lon = body.get("lat"), body.get("lon")
    if isinstance(raw_lat, bool) or isinstance(raw_lon, bool):
        return h._error(400, "need finite lat/lon")
    try:
        lat, lon = float(raw_lat), float(raw_lon)
    except (TypeError, ValueError):
        return h._error(400, "need finite lat/lon")
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return h._error(400, "coordinates out of range")
    name = str(body.get("name") or "")
    pkey = place_intel.place_key(lat, lon, name)
    rating = body.get("rating")
    with h.lock:
        created = place_intel.add_review(
            h.con,
            pkey,
            str(body.get("author") or "me"),
            rating,
            str(body.get("text") or ""),
            body.get("tags") if isinstance(body.get("tags"), list) else [],
        )
        summary = place_intel.list_reviews(h.con, pkey)
    h._json({"ok": True, "review": created, **summary})


ROUTES = {
    "/v2/delta": _delta,
    "/v2/search": _search,
    "/v2/route": _route,
    "/v2/transit": _transit,
    "/v2/departures": _departures,
    "/v2/offline-places": _offline,
    "/v2/radar": _radar,
    "/v2/brief": _brief,
    "/v2/place-detail": _place_detail,
    "/v2/pack": _pack,
    "/v2/apk": _apk,
    "/v2/apk/meta": _apk_meta,
    "/v2/health": _health,
}


def v2_get(h, route: str, query: str):
    """Send the answer for one /v2 GET, or a JSON 404."""
    q = parse_qs(query)
    handler = ROUTES.get(route)
    if handler is not None:
        return handler(h, q)
    if route.startswith("/v2/person/"):
        return _person(h, route)
    if route.startswith("/v2/thumb/"):
        return _thumb(h, route)
    if route.startswith("/v2/tiles/") or route == "/v2/tiles":
        return h._tiles()
    return h._error(404, "no such route")


def _push_spots(h, rows) -> tuple[list[str], list[str]]:
    accepted: list[str] = []
    rejected: list[str] = []
    for row in rows:
        try:
            if row.get("deleted"):
                db.delete_pushed_spot(h.con, str(row["id"]))
            else:
                db.upsert_pushed_spot(h.con, row)
            accepted.append(str(row["id"]))
        except (KeyError, TypeError, ValueError):
            rejected.append(str(row.get("id", "?")))
    return accepted, rejected


def _push_people(h, rows) -> tuple[list[str], list[str]]:
    accepted: list[str] = []
    rejected: list[str] = []
    for row in rows:
        try:
            db.set_person_note(
                h.con,
                str(row["handle"]),
                str(row.get("note", "")),
                str(row.get("status", "seen")),
            )
            accepted.append(str(row["handle"]))
        except (KeyError, TypeError, ValueError):
            rejected.append(str(row.get("handle", "?")))
    return accepted, rejected


def _push_walks(h, rows) -> tuple[list[str], list[str]]:
    accepted: list[str] = []
    rejected: list[str] = []
    for row in rows:
        try:
            db.upsert_pushed_walk(h.con, row)
            accepted.append(str(row["id"]))
            from .server import clear_fog  # imported here to avoid an import cycle

            clear_fog()
        except (KeyError, TypeError, ValueError):
            rejected.append(str(row.get("id", "?")))
    return accepted, rejected


def v2_push(h, body: dict) -> None:
    """The phone's write-behind queue. A bad row is rejected, never fatal."""
    accepted: list[str] = []
    rejected: list[str] = []
    with h.lock:
        for kind, rows, worker in (
            ("spots", body.get("spots", []), _push_spots),
            ("people", body.get("people", []), _push_people),
            ("walks", body.get("walks", []), _push_walks),
        ):
            if not isinstance(rows, list):
                rejected.append(kind)
                continue
            ok, bad = worker(h, rows)
            accepted += ok
            rejected += bad
        h.con.commit()
    h._json({"accepted": accepted, "rejected": rejected})


__all__ = ["v2_get", "v2_place_review", "v2_push"]
