"""Tiny local HTTP server for the fictional-map demo (stdlib only)."""
from __future__ import annotations

import json
import math
import mimetypes
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import config, db, fog, pins, synthetic

WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
MAX_BODY = 64 * 1024


def _finite(value, label: str) -> float:
    if isinstance(value, bool):
        raise TypeError(f"{label} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be finite")
    return number


def _point(lat, lon) -> tuple[float, float]:
    la, lo = _finite(lat, "lat"), _finite(lon, "lon")
    if not -90 <= la <= 90:
        raise ValueError("lat must be within -90..90")
    if not -180 <= lo <= 180:
        raise ValueError("lon must be within -180..180")
    return la, lo


def _bbox(raw: str | None) -> tuple[float, float, float, float]:
    if raw:
        parts = raw.split(",")
        if len(parts) != 4:
            raise ValueError("bbox must be west,south,east,north")
        west, south, east, north = (_finite(p, "bbox") for p in parts)
        if west >= east or south >= north:
            raise ValueError("bbox must have west<east and south<north")
        return west, south, east, north
    return config.BBOX


def make_handler(con, lock: threading.Lock):
    class Handler(BaseHTTPRequestHandler):
        server_version = "mymaps-fictional/1"

        def log_message(self, fmt, *args):
            return

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload, code: int = 200):
            self._send(code, json.dumps(payload).encode(), "application/json")

        def _error(self, code: int, message: str):
            self._json({"ok": False, "error": message}, code)

        def do_GET(self):
            parsed = urlparse(self.path)
            route = parsed.path
            qs = parse_qs(parsed.query)
            if route == "/api/state":
                pins_list = pins.pins()
                walks = db.walk_points(con)
                with lock:
                    spots = db.all_spots(con)
                return self._json(
                    {
                        "ok": True,
                        "town": "Alderwick (fictional)",
                        "counts": {
                            "pins": len(pins_list),
                            "fresh_pins": sum(1 for p in pins_list if p["fresh"]),
                            "spots": len(spots),
                            "walk_points": len(walks),
                        },
                        "bbox": synthetic.bbox_for_pins(pins_list, walks),
                    }
                )
            if route == "/api/pins":
                try:
                    days = _finite(qs["days"][0], "days") if "days" in qs else None
                except ValueError as exc:
                    return self._error(400, str(exc))
                sure = qs.get("sure", ["0"])[0] in ("1", "true", "yes")
                return self._json({"ok": True, "pins": pins.pins(days=days, sure_only=sure)})
            if route == "/api/heat":
                return self._json({"ok": True, "cells": pins.heat(pins.pins())})
            if route == "/api/spots":
                with lock:
                    spots = db.all_spots(con)
                return self._json({"ok": True, "spots": spots})
            if route == "/api/walks":
                return self._json({"ok": True, "points": db.walk_points(con)})
            if route == "/api/fog.png":
                try:
                    bbox = _bbox(qs.get("bbox", [None])[0])
                except ValueError as exc:
                    return self._error(400, str(exc))
                points = [{"lat": p["lat"], "lon": p["lon"]} for p in db.walk_points(con)]
                try:
                    data = fog.png(points, bbox, w=512, h=512)
                except RuntimeError as exc:
                    return self._error(503, str(exc))
                return self._send(200, data, "image/png")
            if route.startswith("/api/"):
                return self._error(404, "unknown endpoint")
            return self._static(route)

        def _local_write(self):
            host = self.headers.get("Host")
            port = self.server.server_port
            return host in {f"localhost:{port}", f"127.0.0.1:{port}"} and self.headers.get(
                "Origin", f"http://{host}"
            ) == f"http://{host}"

        def do_POST(self):
            if not self._local_write():
                return self._error(403, "local requests only")
            parsed = urlparse(self.path)
            if parsed.path != "/api/spots":
                return self._error(404, "unknown endpoint")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                return self._error(400, "invalid content length")
            if len(lengths[0]) > 10:
                return self._error(413, "body too large")
            length = int(lengths[0])
            if length > MAX_BODY:
                return self._error(413, "body too large")
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise TypeError("JSON object required")
                lat, lon = _point(payload.get("lat"), payload.get("lon"))
                name = str(payload.get("name") or "")[:80]
                note = str(payload.get("note") or "")[:400]
            except (ValueError, TypeError, RecursionError) as exc:
                return self._error(400, str(exc))
            with lock:
                made = db.add_spot(con, lat, lon, name, note)
            return self._json({"ok": True, "spot": made}, 201)

        def do_DELETE(self):
            if not self._local_write():
                return self._error(403, "local requests only")
            parsed = urlparse(self.path)
            if not parsed.path.startswith("/api/spots/"):
                return self._error(404, "unknown endpoint")
            ref = unquote(parsed.path[len("/api/spots/"):])
            if not ref.isascii() or not ref.isdigit() or len(ref) > 19 or int(ref) >= 2**63:
                return self._error(400, "numeric spot id required")
            with lock:
                removed = db.delete_spot(con, int(ref))
            if not removed:
                return self._error(404, "no such spot")
            return self._json({"ok": True})

        def _static(self, route: str):
            rel = "index.html" if route in ("/", "") else unquote(route.lstrip("/"))
            target = (WEB_DIR / rel).resolve()
            if not target.is_relative_to(WEB_DIR.resolve()) or not target.is_file():
                return self._error(404, "no such file")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            return self._send(200, target.read_bytes(), ctype)

    return Handler


class MapServer(ThreadingHTTPServer):
    con: sqlite3.Connection


def make_server(host: str = "127.0.0.1", port: int = 8840, *, data_dir: Path | None = None):
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("only loopback hosts are supported")
    if data_dir:
        synthetic.ensure_demo_data(data_dir)
    con = db.connect(config.DB_PATH)
    handler = make_handler(con, threading.Lock())
    httpd = MapServer((host, port), handler)
    httpd.daemon_threads = True
    httpd.con = con
    return httpd


def serve(host: str = "127.0.0.1", port: int = 8840, *, data_dir: Path | None = None) -> int:
    httpd = make_server(host, port, data_dir=data_dir)
    print(f"my-maps fictional demo on http://{host}:{port} (Ctrl-C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        httpd.con.close()
    return 0
