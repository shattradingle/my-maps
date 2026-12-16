"""One small HTTP server: the app, the pins, my spots, and the tiles.

No framework, no external service. It binds to everything so the phone can reach
it over tailscale or the house wifi, and it refuses to answer without the token
when one has been made.
"""

from __future__ import annotations

import math
import mimetypes
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import config, db, fog, pack, pins, places, routes_v2, shot, tiles, walks
from .httpbase import BaseHandler, token

__all__ = ["Handler", "serve", "token"]

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MEDIA_ROOTS = {
    "/media/": config.INSTA_THUMBS,
    "/story-media/": config.STORY_DIR / "runs",
    "/story-raw/": config.STORY_DIR / "media",
}
FOG_CACHE: dict[str, bytes] = {}
#: a render is slow; two threads must not both write the same cache key
_FOG_LOCK = threading.Lock()
TILE_PREFIXES = ("/tiles/", "/v2/tiles/")


def clear_fog() -> None:
    """Fog is drawn from walk points, so new walks make every cached image lie."""
    with _FOG_LOCK:
        FOG_CACHE.clear()


def _finite(value, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def valid_point(lat, lon) -> tuple[float, float]:
    """A latitude/longitude pair from untrusted input, or a 400-shaped reason."""
    lat_f, lon_f = _finite(lat, "lat"), _finite(lon, "lon")
    if not -90.0 <= lat_f <= 90.0:
        raise ValueError("lat must be within -90..90")
    if not -180.0 <= lon_f <= 180.0:
        raise ValueError("lon must be within -180..180")
    return lat_f, lon_f


def valid_zxy(zxy: str) -> bool:
    """Exactly z/x/y, three integer segments, ending in .mvt."""
    if not zxy.endswith(".mvt"):
        return False
    return (
        all(part.isdigit() and part.isascii() for part in zxy[:-4].split("/"))
        and len(zxy[:-4].split("/")) == 3
    )


class Handler(BaseHandler):
    con: sqlite3.Connection
    lock: threading.Lock

    # ---- routing --------------------------------------------------------
    PUBLIC = ("/healthz", "/api/healthz", "/manifest.webmanifest", "/icon.svg")

    def do_GET(self):
        route = urlparse(self.path).path
        if route in self.PUBLIC:
            if route in ("/healthz", "/api/healthz"):
                return self._json(
                    {
                        "ok": True,
                        "tiles": tiles.ready(),
                        "router": places.router_ready(),
                    }
                )
            return self._static(route)
        if not self._allowed():
            is_tile = route.startswith(TILE_PREFIXES)
            return self._error(
                403 if is_tile else 401, "needs token: open the URL with ?k=..."
            )
        try:
            if route.startswith("/v2/"):
                return self._v2_get(route)
            if route.startswith("/tiles/"):
                return self._tiles()
            if route.startswith("/api/"):
                return self._api(route)
            if any(route.startswith(prefix) for prefix in MEDIA_ROOTS):
                return self._media(route)
            return self._static(route)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            # answer, then let the traceback land in the journal: a 500 must not
            # also mean a silent failure
            self._error(500, f"{type(exc).__name__}: {exc}")
            raise

    do_HEAD = do_GET

    def do_POST(self):
        if not self._allowed():
            return self._error(401, "token")
        route = urlparse(self.path).path
        if route == "/api/test/screenshot":
            return shot.save(self)
        try:
            body = self._body()
            return self._post_route(route, body)
        except (KeyError, ValueError, TypeError) as exc:
            return self._error(400, f"bad request: {exc}")
        except Exception as exc:
            self._error(500, f"{type(exc).__name__}: {exc}")
            raise

    def _post_route(self, route: str, body: dict):
        if route == "/v2/push":
            return self._v2_push(body)
        if route == "/v2/place-review":
            return routes_v2.v2_place_review(self, body)
        if route == "/api/spots":
            try:
                lat, lon = valid_point(body.get("lat"), body.get("lon"))
            except ValueError as exc:
                return self._error(400, str(exc))
            with self.lock:
                return self._json(
                    db.add_spot(
                        self.con,
                        lat,
                        lon,
                        str(body.get("name", "")),
                        str(body.get("note", "")),
                        str(body.get("kind", "spot")),
                    )
                )
        if route.startswith("/api/spots/") and route.endswith("/visited"):
            ref = route[len("/api/spots/") : -len("/visited")].strip("/")
            if not ref:
                return self._error(400, "need a spot id")
            with self.lock:
                marked = db.mark_any_visited(self.con, ref)
            return (
                self._json(marked)
                if marked is not None
                else self._error(404, "no such spot")
            )
        if route == "/api/people-notes":
            with self.lock:
                return self._json(
                    db.set_person_note(
                        self.con,
                        str(body["person"]),
                        str(body.get("note", "")),
                        str(body.get("status", "seen")),
                    )
                )
        if route == "/api/import-zero-loc":
            with self.lock:
                added = walks.import_zero_loc(self.con)
                clear_fog()
                return self._json({"added": added})
        return self._error(404, "no such route")

    def do_DELETE(self):
        if not self._allowed():
            return self._error(401, "token")
        route = urlparse(self.path).path
        if route.startswith("/api/spots/"):
            ref = route[len("/api/spots/") :].strip("/")
            if not ref:
                return self._error(400, "need a spot id")
            with self.lock:
                ok = db.delete_any_spot(self.con, ref)
            if not ok:
                return self._error(404, "no such spot")
            return self._json({"deleted": True})
        return self._error(404, "no such route")

    # ---- handlers -------------------------------------------------------
    def _api_fog(self, q: dict):
        raw = q.get("bbox", [""])[0]
        try:
            bbox = tuple(float(x) for x in raw.split(","))
            if len(bbox) != 4 or not all(math.isfinite(v) for v in bbox):
                raise ValueError(raw)
        except ValueError:
            return self._error(400, "bbox=west,south,east,north")
        try:
            size = int(q.get("size", ["768"])[0])
        except ValueError:
            return self._error(400, "size must be an integer")
        size = max(64, min(2048, size))
        key = ",".join(f"{v:.4f}" for v in bbox) + f"|{size}"
        with _FOG_LOCK:
            cached = FOG_CACHE.get(key)
        if cached is None:
            if not fog.available():
                return self._error(503, "pillow missing on the server")
            with self.lock:
                pts = fog.walk_points(self.con)
            cached = fog.png(pts, bbox, size, size)
            with _FOG_LOCK:
                FOG_CACHE[key] = cached
                while len(FOG_CACHE) > fog.CACHE_MAX:
                    FOG_CACHE.pop(next(iter(FOG_CACHE)))
        return self._send(
            200, cached, "image/png", {"Cache-Control": "private, max-age=60"}
        )

    def _api(self, route: str):
        q = parse_qs(urlparse(self.path).query)
        if route == "/api/fog.png":
            return self._api_fog(q)
        if route == "/api/pins":
            try:
                days = _finite(q["days"][0], "days") if q.get("days") else None
            except ValueError as exc:
                return self._error(400, str(exc))
            sure = q.get("sure", ["0"])[0] == "1"
            pin_list = pins.pins(days=days, sure_only=sure)
            return self._json(
                {
                    "pins": pin_list,
                    "heat": pins.heat(pin_list),
                    "people": pins.people(pin_list),
                }
            )
        if route == "/api/state":
            pin_list = pins.pins()
            with self.lock:
                spots = db.all_spots(self.con)
                notes = db.person_notes(self.con)
                walk_count = db.walk_point_count(self.con)
            fresh = sum(1 for p in pin_list if p["fresh"])
            return self._json(
                {
                    "pins": len(pin_list),
                    "fresh": fresh,
                    "stale": len(pin_list) - fresh,
                    "people": len({p["person"] for p in pin_list}),
                    "places": len({p["place"] for p in pin_list if p["place"]}),
                    "spots": len(spots),
                    "walks": walk_count,
                    "people_with_notes": len(notes),
                    "fresh_days": config.FRESH_DAYS,
                    "tiles": tiles.path().name,
                    "tiles_ready": tiles.ready(),
                    "tiles_bytes": tiles.path().stat().st_size
                    if tiles.path().exists()
                    else 0,
                }
            )
        if route == "/api/spots":
            with self.lock:
                return self._json({"spots": db.all_spots(self.con)})
        if route == "/api/people-notes":
            with self.lock:
                return self._json({"notes": db.person_notes(self.con)})
        if route == "/api/walks":
            with self.lock:
                pts = db.walk_points(self.con)
                own = db.own_walk_points(self.con)
                pushed = db.pushed_walks(self.con)
            return self._json(
                {
                    "points": walks.thin(pts),
                    "coverage": walks.coverage(pts),
                    "total": len(pts),
                    "geojson": walks.geojson(own, pushed),
                }
            )
        return self._error(404, "no such route")

    def _v2_get(self, route: str):
        return routes_v2.v2_get(self, route, urlparse(self.path).query)

    def _send_pack(self):
        return pack.send(self, tiles.path())

    def _v2_push(self, body: dict):
        return routes_v2.v2_push(self, body)

    def _tiles(self):
        # both /tiles/z/x/y.mvt and /v2/tiles/z/x/y.mvt are the same reader;
        # strip the exact prefix that matched, never a fixed length
        path = urlparse(self.path).path
        zxy = next(
            (
                path[len(prefix) :]
                for prefix in TILE_PREFIXES
                if path.startswith(prefix)
            ),
            "",
        )
        if not valid_zxy(zxy):
            return self._error(404, "tiles are /tiles/{z}/{x}/{y}.mvt")
        # a missing archive is a local stat, so say so before paying for a
        # round-trip to a reader that has nothing to read
        if not tiles.path().exists():
            return self._json(
                {
                    "ok": False,
                    "error": "tile archive missing",
                    "error_code": "TILES_MISSING",
                    "retryable": False,
                },
                503,
            )
        # the happy path is one HTTP call to the reader. ready() used to run in
        # front of every tile, doubling the round-trips for no new information.
        if tiles.proxy(self, zxy):
            return
        tiles.ensure_running()
        if tiles.proxy(self, zxy):
            return
        return self._json(
            {
                "ok": False,
                "error": "tile reader not up",
                "error_code": "TILES_DOWN",
                "retryable": True,
            },
            503,
        )

    def _media(self, route: str):
        for prefix, root in MEDIA_ROOTS.items():
            if not route.startswith(prefix):
                continue
            rel = unquote(route[len(prefix) :])
            target = (root / rel).resolve()
            if not target.is_relative_to(root.resolve()) or not target.is_file():
                return self._error(404, "no such file")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            return self._send(
                200,
                target.read_bytes(),
                ctype,
                {"Cache-Control": "private, max-age=604800"},
            )
        return self._error(404, "no such file")

    def _static(self, route: str):
        rel = "index.html" if route in ("/", "") else unquote(route.lstrip("/"))
        target = (WEB_DIR / rel).resolve()
        if not target.is_relative_to(WEB_DIR.resolve()):
            return self._error(404, "no such file")
        if not target.is_file():
            # one-page app: unknown paths get the shell
            target = WEB_DIR / "index.html"
            if not target.is_file():
                return self._error(404, "no app built")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        cache = (
            "no-cache"
            if target.suffix in (".html", ".js", ".json")
            else "max-age=86400"
        )
        return self._send(200, target.read_bytes(), ctype, {"Cache-Control": cache})


def serve(host: str = "127.0.0.1", port: int = 8840) -> None:
    con = db.connect()
    handler = type("BoundHandler", (Handler,), {"con": con, "lock": threading.Lock()})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    started = tiles.ensure_running()
    print(f"mymaps on http://{host}:{port}  tiles: {started}", flush=True)
    print(
        f"token in {config.TOKEN_PATH}  → open http://<host>:{port}/?k=<token>",
        flush=True,
    )
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()
        con.close()
