"""The friends server: rooms, pings, geofences, trips and shared map lookups.

Standalone. It does not mount server.py or routes_v2.py, and it does not import
the personal map modules or their token, so no personal endpoint is reachable
from a friend's phone.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import friends_db as store
from . import friends_events as events
from . import friends_reads, friends_web, routing, tiles
from .friends_actions import (
    h_bump,
    h_checkin,
    h_geofence_create,
    h_geofence_delete,
    h_geofence_list,
    h_ping,
    h_place_review,
    h_profile,
    h_spot_create,
    h_spot_delete,
    h_spot_like,
    h_state,
    h_trip_clear,
    h_trip_set,
)
from .friends_join import h_join, h_leave
from .friends_limits import RateLimiter, client_key

__all__ = ["Handler", "RateLimiter", "serve"]

#: a stalled socket must not pin a thread for the life of the funnel
REQUEST_TIMEOUT_S = 15
JOIN_LIMIT, JOIN_WINDOW_S = 10, 60
TOKEN_LIMIT, TOKEN_WINDOW_S = 12, 60
WRITE_LIMIT, WRITE_WINDOW_S = 60, 60
READ_LIMIT, READ_WINDOW_S = 240, 60
STATE_LIMIT, STATE_WINDOW_S = 120, 60
GEOFENCE_LIMIT, GEOFENCE_WINDOW_S = 60, 60

JOIN_LIMITER = RateLimiter(JOIN_LIMIT, JOIN_WINDOW_S)
TOKEN_LIMITER = RateLimiter(TOKEN_LIMIT, TOKEN_WINDOW_S)
WRITE_LIMITER = RateLimiter(WRITE_LIMIT, WRITE_WINDOW_S)
READ_LIMITER = RateLimiter(READ_LIMIT, READ_WINDOW_S)
STATE_LIMITER = RateLimiter(STATE_LIMIT, STATE_WINDOW_S)
GEOFENCE_LIMITER = RateLimiter(GEOFENCE_LIMIT, GEOFENCE_WINDOW_S)

#: expensive lookups and chatty writes get metered per friend token
ROUTE_LIMITERS = {
    "/f/meet-halfway": TOKEN_LIMITER,
    "/f/route": TOKEN_LIMITER,
    "/f/transit": TOKEN_LIMITER,
    "/f/departures": TOKEN_LIMITER,
    "/f/reverse": TOKEN_LIMITER,
    "/f/search": TOKEN_LIMITER,
    "/f/state": STATE_LIMITER,
    "/f/trails": READ_LIMITER,
    "/f/timeline": READ_LIMITER,
    "/f/places": READ_LIMITER,
    "/f/place-detail": TOKEN_LIMITER,
    "/f/offline-places": READ_LIMITER,
    "/f/line-status": READ_LIMITER,
    "/f/geofences": GEOFENCE_LIMITER,
    "/f/ping": WRITE_LIMITER,
    "/f/profile": WRITE_LIMITER,
    "/f/leave": WRITE_LIMITER,
    "/f/bump": WRITE_LIMITER,
    "/f/spots": WRITE_LIMITER,
    "/f/trip": WRITE_LIMITER,
    "/f/checkin": WRITE_LIMITER,
    "/f/place-review": WRITE_LIMITER,
}

_CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type, X-Friend-Token, Authorization",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
}

#: short aliases keep the route table and tile gate readable
TILE_PREFIX = friends_reads.TILE_PREFIX
GLYPH_PREFIX = friends_web.GLYPH_PREFIX
valid_zxy = friends_reads.valid_zxy
h_tile = friends_reads.h_tile


class Handler(BaseHTTPRequestHandler):
    """Plain HTTP on purpose: the personal handler and its token are off-limits."""

    server_version = "mymaps-friends/1"
    con: sqlite3.Connection
    lock: threading.Lock
    MAX_BODY = 256_000
    timeout = REQUEST_TIMEOUT_S
    member_token = ""  # raw token of this request, for the rate limiter
    _headers_sent = False

    # ---- plumbing -------------------------------------------------------
    def log_message(self, fmt, *args):  # keep the journal clean
        if os.environ.get("MYMAPS_VERBOSE"):
            super().log_message(fmt, *args)

    def _send(self, code, body: bytes, ctype: str, extra=None):
        self._headers_sent = True  # a later _error() must not stack on this
        headers = dict(_CORS)
        headers.update(extra or {})
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if not any(key.lower() == "cache-control" for key in headers):
            self.send_header("Cache-Control", "no-store")
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, code: int = 200):
        self._send(code, json.dumps(data).encode(), "application/json")

    def _error(self, code, msg):
        """A 500 after the headers went out would corrupt an already-live body."""
        if self._headers_sent:
            return None
        return self._send(code, json.dumps({"error": msg}).encode(), "application/json")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        # a negative length makes rfile.read() swallow the next request too
        if length < 0:
            raise ValueError("negative content length")
        if not length:
            return {}
        if length > self.MAX_BODY:
            raise ValueError("body too large")
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError as exc:
            raise ValueError("malformed json body") from exc
        if not isinstance(data, dict):
            raise TypeError("body must be a json object")
        return data

    def _key(self) -> str:
        return client_key(self.client_address[0], self.headers)

    def do_OPTIONS(self):
        self._send(204, b"", "text/plain")

    def _query(self) -> dict:
        return parse_qs(urlparse(self.path).query)

    def _member(self, query: dict | None = None, allow_query: bool = False):
        """The caller, from a header or a bearer token; ?t= only for tiles."""
        given = (self.headers.get("X-Friend-Token") or "").strip()
        if not given:
            auth = self.headers.get("Authorization") or ""
            if auth.startswith("Bearer "):
                given = auth[len("Bearer ") :].strip()
        if not given and allow_query:
            given = ((query or {}).get("t") or [""])[0]
        self.member_token = given
        if not given:
            self._error(401, "missing friend token")
            return None
        with self.lock:
            member = store.member_by_token(self.con, given)
        if member is None:
            self._error(401, "unknown friend token")
            return None
        return member

    def _guarded(
        self,
        route_fn,
        route: str,
        body,
        query: dict,
        *,
        allow_query: bool = False,
        member_required: bool = True,
    ):
        """Resolve the token, meter the route, then map errors to clean JSON."""
        member = None
        try:
            if member_required:
                member = self._member(query, allow_query)
                if member is None:
                    return None
                limiter = ROUTE_LIMITERS.get(route)
                if limiter is not None and not limiter.allow(self.member_token):
                    return self._error(429, "rate limit exceeded")
            return route_fn(self, member, body, query)
        except (BrokenPipeError, ConnectionResetError):
            return None  # the phone hung up: there is nobody left to answer
        except LookupError as exc:
            return self._error(404, str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            return self._error(400, str(exc))
        except Exception:
            # the client gets JSON, the traceback still reaches the journal
            self._error(500, "internal error")
            raise

    # ---- GET ------------------------------------------------------------
    def do_GET(self):
        route, query = urlparse(self.path).path, self._query()
        if route == "/f/healthz":
            return self._json(_health(self))
        try:
            if friends_web.h_app_asset(self, route):
                return None
            # static cartography carries no room data and boots before any join
            if route == "/f/style.json":
                return friends_web.h_style(self)
            if route.startswith(GLYPH_PREFIX):
                return friends_web.h_glyph(self)
        except (BrokenPipeError, ConnectionResetError):
            return None
        except LookupError as exc:
            return self._error(404, str(exc))
        if route.startswith(TILE_PREFIX):
            return self._guarded(h_tile, route, None, query, allow_query=True)
        if route == "/f/pack":
            return self._guarded(
                friends_web.h_pack, route, None, query, allow_query=True
            )
        route_fn = GET_ROUTES.get(route)
        if route_fn is None:
            return self._error(404, "no such route")
        return self._guarded(route_fn, route, None, query)

    do_HEAD = do_GET

    # ---- POST / DELETE --------------------------------------------------
    def do_POST(self):
        route = urlparse(self.path).path
        if not route.startswith("/f/"):
            return self._error(404, "no such route")
        try:
            body = self._body()
        except (ValueError, TypeError) as exc:
            return self._error(400, f"bad request: {exc}")
        if route == "/f/join":
            if not JOIN_LIMITER.allow(self._key()):
                return self._error(429, "rate limit exceeded")
            return self._guarded(
                h_join, route, body, self._query(), member_required=False
            )
        # a like is a POST sub-route, so it cannot live in the flat table
        liked = route.startswith("/f/spots/") and route.endswith("/like")
        route_fn = POST_ROUTES.get(route) or (h_spot_like if liked else None)
        if route_fn is None:
            return self._error(404, "no such route")
        limit_key = "/f/spots" if liked else route
        return self._guarded(route_fn, limit_key, body, self._query())

    def do_DELETE(self):
        route = urlparse(self.path).path
        if route == "/f/trip":
            return self._guarded(h_trip_clear, route, None, self._query())
        if route.startswith("/f/geofences/"):
            return self._guarded(h_geofence_delete, "/f/geofences", None, self._query())
        if not route.startswith("/f/spots/"):
            return self._error(404, "no such route")
        return self._guarded(h_spot_delete, "/f/spots", None, self._query())


def _health(handler) -> dict:
    """Real checks: a room DB that answers, tiles on disk, a live router."""
    try:
        with handler.lock:
            handler.con.execute("SELECT 1").fetchone()
        db_ok = True
    except sqlite3.Error:
        db_ok = False
    return {
        "ok": db_ok,
        "service": "friends",
        "db_ok": db_ok,
        "tiles_ok": tiles.path().is_file(),
        "router_ok": routing.router_ready(),
    }


GET_ROUTES = {
    "/f/state": h_state,
    "/f/stream": events.h_stream,
    "/f/geofences": h_geofence_list,
    **friends_reads.GET_ROUTE_EXTRA,
}
POST_ROUTES = {
    "/f/ping": h_ping,
    "/f/profile": h_profile,
    "/f/leave": h_leave,
    "/f/bump": h_bump,
    "/f/spots": h_spot_create,
    "/f/geofences": h_geofence_create,
    "/f/trip": h_trip_set,
    "/f/checkin": h_checkin,
    "/f/place-review": h_place_review,
}


def serve(host: str = "127.0.0.1", port: int = 8845) -> None:
    con = store.connect()
    handler = type("FriendsHandler", (Handler,), {"con": con, "lock": threading.Lock()})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    print(f"friends on http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    finally:
        # Ctrl-C belongs to the caller: clean up, then let it propagate
        httpd.server_close()
        events.BUS.close()  # wake open streams before the connection goes away
        con.close()
