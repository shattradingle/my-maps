"""Text and postcode lookups against the local search index.

Split from places.py so its spatial helpers stay one screen; places.py imports
these names back, so callers still use `places.search`.
"""

from __future__ import annotations

import http.client
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .places import (
    _connect,
    _columns,
    _extra_columns,
    _kind_clause,
    _shape,
    distance_m,
    kinds_for,
)

__all__ = ["fts_match", "normalize_postcode", "postcode_search", "search"]

POSTCODE_API = "https://api.postcodes.io/postcodes/"
POSTCODE_TIMEOUT = 3.0
POSTCODE_TTL = 3600.0

#: a word as FTS5 should see it: letters and digits, never a quote or an operator
_WORD = re.compile(r"\w+", re.UNICODE)
#: uppercase forms are FTS5 syntax; lowercase ones are just noise in a place name
OPERATORS = {"and", "or", "not", "near"}
MAX_TOKENS = 12
POSTCODE_RE = re.compile(r"^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$", re.IGNORECASE)

_POSTCODE_CACHE: dict[str, tuple[float, dict | None]] = {}
_POSTCODE_LOCK = threading.Lock()
_POSTCODE_MAX = 256


def fts_match(query: str) -> str:
    """AND the typed words, prefix-matched. Punctuation is discarded instead of
    being handed to FTS5 as syntax, so a quote or a bracket is a search, not an
    error; operator words become nothing rather than a required word."""
    tokens = [
        token
        for token in _WORD.findall(query.lower())[:MAX_TOKENS]
        if any(ch.isalnum() for ch in token) and token not in OPERATORS
    ]
    return " AND ".join(f"{token}*" for token in tokens)


def normalize_postcode(text: str) -> str:
    """Lowercase and missing space become the canonical outward + inward code."""
    compact = re.sub(r"\s+", "", text).upper()
    return f"{compact[:-3]} {compact[-3:]}"


def _fts_rows(con: sqlite3.Connection, match: str, limit: int, kinds) -> list:
    clause, params = _kind_clause(kinds)
    extra = _extra_columns(con, "p")
    sql = (
        "SELECT p.id, p.name, p.kind, p.lat, p.lon, p.detail"
        f"{extra}, bm25(places_fts) AS rank"
        " FROM places_fts f JOIN places p ON p.id = f.rowid"
        f" WHERE places_fts MATCH ?{clause} ORDER BY rank LIMIT ?"
    )
    try:
        return con.execute(sql, (match, *params, max(1, min(50, limit * 4)))).fetchall()
    except sqlite3.Error:  # index missing or written by an older FTS: no results
        return []


def _remote_postcode(pc: str) -> dict | None:
    with _POSTCODE_LOCK:
        hit = _POSTCODE_CACHE.get(pc)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    url = POSTCODE_API + urllib.parse.quote(pc)
    result: dict | None = None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "my_maps/1.0"})
        with urllib.request.urlopen(request, timeout=POSTCODE_TIMEOUT) as resp:
            payload = json.loads(resp.read())
        raw = payload.get("result") if isinstance(payload, dict) else None
        if (
            isinstance(raw, dict)
            and raw.get("latitude") is not None
            and raw.get("longitude") is not None
        ):
            result = {
                "name": str(raw.get("postcode") or pc),
                "kind": "postcode",
                "lat": float(raw["latitude"]),
                "lon": float(raw["longitude"]),
                "detail": ", ".join(
                    part
                    for part in (raw.get("admin_ward"), raw.get("admin_district"))
                    if part
                ),
                "hours": "",
                "postcode": str(raw.get("postcode") or pc),
                "distance_m": None,
            }
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
        ValueError,
        TypeError,
    ):
        result = None
    now = time.monotonic()
    with _POSTCODE_LOCK:
        if len(_POSTCODE_CACHE) >= _POSTCODE_MAX:
            for k in [k for k, (exp, _) in _POSTCODE_CACHE.items() if exp <= now]:
                _POSTCODE_CACHE.pop(k, None)
            if len(_POSTCODE_CACHE) >= _POSTCODE_MAX:
                _POSTCODE_CACHE.pop(next(iter(_POSTCODE_CACHE)), None)
        _POSTCODE_CACHE[pc] = (now + POSTCODE_TTL, result)
    return result


def postcode_search(
    text: str,
    limit: int = 12,
    near: tuple[float, float] | None = None,
    db: Path | None = None,
) -> list[dict]:
    """A full postcode: local index first, then the postcodes.io resolver."""
    pc = normalize_postcode(text)
    con = _connect(db)
    local = []
    if con is not None:
        try:
            cols = _columns(con, "places")
            where = "p.postcode = ?" if "postcode" in cols else "p.detail LIKE ?"
            value = pc if "postcode" in cols else f"%{pc}%"
            local = con.execute(
                "SELECT name, kind, lat, lon, detail"
                f"{_extra_columns(con, 'p')} FROM places p WHERE " + where + " LIMIT ?",
                (value, max(1, min(50, limit))),
            ).fetchall()
        except sqlite3.Error:
            local = []
        finally:
            con.close()
    if local:
        return _shape(local, near, limit)
    remote = _remote_postcode(pc)
    if remote is None:
        return []
    if near:
        remote = dict(remote)
        remote["distance_m"] = round(
            distance_m(near[0], near[1], remote["lat"], remote["lon"])
        )
    return [remote]


def search(
    query: str,
    limit: int = 12,
    near: tuple[float, float] | None = None,
    kind: str | None = None,
    db: Path | None = None,
) -> list[dict]:
    """Prefix-matched names, closest first when we know where the phone is."""
    limit = max(1, min(50, limit))
    q = query.strip()
    kinds = kinds_for(kind)
    if not kinds and kind:
        # a literal index kind is still a valid filter even without a chip
        kinds = (kind.strip().lower(),)
    if not q:
        if kinds and near:
            from .places import nearest_by_kind

            return nearest_by_kind(kinds, near, limit, db)
        return []
    if POSTCODE_RE.match(q):
        hits = postcode_search(q, limit, near, db)
        if hits:
            return hits
    if len(q) < 2:
        return []
    match = fts_match(q)
    if not match:
        return []
    con = _connect(db)
    if con is None:
        return []
    try:
        rows = _fts_rows(con, match, limit, kinds)
    finally:
        con.close()
    return _shape(rows, near, limit)
