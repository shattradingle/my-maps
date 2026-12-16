"""The HTTP plumbing every route shares: the token gate, cookies, JSON, errors.

Kept apart from the routes so server.py is about what the map answers, not about
how a header is spelled.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from http import cookies
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from . import config


def token() -> str:
    """A key that is stable across restarts and belongs to this machine only."""
    if config.TOKEN_PATH.exists():
        return config.TOKEN_PATH.read_text().strip()
    config.TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(18)
    # a phone may read the token the instant it appears: never show half a file
    tmp = config.TOKEN_PATH.with_suffix(".tmp")
    tmp.write_text(tok)
    tmp.chmod(0o600)
    os.replace(tmp, config.TOKEN_PATH)
    return tok


def _same(given: str | None, want: str) -> bool:
    """Constant-time compare, so a wrong token cannot be guessed byte by byte."""
    return bool(given) and hmac.compare_digest(given, want)


def _has_header(extra: dict, name: str) -> bool:
    return any(key.lower() == name for key in extra)


class BaseHandler(BaseHTTPRequestHandler):
    server_version = "mymaps/1"
    MAX_BODY = 1_000_000
    timeout = 15
    _headers_sent = False

    def log_message(self, fmt, *args):  # keep the journal clean
        if os.environ.get("MYMAPS_VERBOSE"):
            super().log_message(fmt, *args)

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self._headers_sent = True
        extra = extra or {}
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # one Cache-Control only: a route that set its own must not get a
        # second default header, or caches see two conflicting instructions
        if not _has_header(extra, "cache-control"):
            self.send_header("Cache-Control", "no-store")
        if getattr(self, "_grant", False):
            # remember the key in a cookie: a token in the URL does not travel
            # with the scripts and tiles the page asks for
            self.send_header(
                "Set-Cookie", f"k={token()}; Path=/; SameSite=Lax; HttpOnly"
            )
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, code: int = 200):
        self._send(code, json.dumps(data).encode(), "application/json")

    def _error(self, code: int, msg: str):
        if self._headers_sent:
            return
        self._send(code, json.dumps({"error": msg}).encode(), "application/json")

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
            # a named reason is what turns a silent 500 into a 400 a client can fix
            raise ValueError("malformed json body") from exc
        if not isinstance(data, dict):
            raise TypeError("body must be a json object")
        return data

    def _allowed(self) -> bool:
        want = token()
        if not want:
            return True
        if _same(self.headers.get("X-MM-Token"), want):
            return True
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Bearer ") and _same(auth[len("Bearer ") :].strip(), want):
            return True
        try:
            jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            jar = cookies.SimpleCookie()
        if jar.get("k") and _same(jar["k"].value, want):
            return True
        given = parse_qs(urlparse(self.path).query).get("k", [""])[0]
        if _same(given, want):
            self._grant = True
            return True
        return False
