"""Rich public place intelligence: photos, street view, website, hours & reviews.

Purely public data (Nominatim OSM tags, Wikipedia, Wikimedia Commons, Panoramax
street-level imagery, and safe OG metadata). Never touches the personal pin DB.
Cached in SQLite + bounded LRU so repeat taps answer in <5ms.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from pathlib import Path

from . import config, place_hours

__all__ = [
    "add_review",
    "list_reviews",
    "place_detail",
    "place_key",
]

UA = "my-maps/1.3 (https://github.com/shattradingle/my-maps)"
CACHE_TTL_S = 86_400
CACHE_DB_MAX = 2000
MEM_MAX = 256
_MEM_LOCK = threading.Lock()
_MEM: OrderedDict[str, tuple[float, dict]] = OrderedDict()
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[str, threading.Lock] = {}
_OG_IMG_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
    re.I,
)
_OG_IMG_REV_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
    re.I,
)
_DESC_RE = re.compile(
    r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]+content=["\']([^"\']+)["\']',
    re.I,
)
_SKIP_EXT = (".svg", ".ogg", ".ogv", ".webm", ".pdf", ".tif", ".tiff", ".flac", ".wav")


def place_key(lat: float, lon: float, name: str = "") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:40]
    return f"{lat:.4f},{lon:.4f}:{slug}"


def _cache_db_path() -> Path:
    env = os.environ.get("MYMAPS_INTEL_DB")
    return Path(env) if env else (config.HOME / "place_intel.sqlite3")


def _open_cache(path: Path | None = None) -> sqlite3.Connection:
    target = path or _cache_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(target), timeout=5)
    con.execute(
        "CREATE TABLE IF NOT EXISTS intel_cache ("
        " key TEXT PRIMARY KEY, payload TEXT NOT NULL, fetched_at REAL NOT NULL)"
    )
    return con


def _get_json(url: str, timeout: float = 3.8) -> dict | list | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read(262_144).decode("utf-8", "replace"))
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        return None


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_public_url(newurl):
            raise urllib.error.URLError("blocked non-public redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_SAFE_OPENER = urllib.request.build_opener(_SafeRedirectHandler)


def _is_public_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return True


def _clean_url(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if not val.startswith(("http://", "https://")):
        val = "https://" + val
    parsed = urllib.parse.urlparse(val)
    return val if parsed.scheme in ("http", "https") and parsed.netloc else ""


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return int(round((math.degrees(math.atan2(y, x)) + 360) % 360))


def _dist_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 12_742_000.0 * math.asin(math.sqrt(min(1.0, max(0.0, h))))


def _fetch_nominatim(lat: float, lon: float, name: str) -> dict:
    item = None
    if name.strip():
        d = 0.004
        vb = f"{lon - d:.5f},{lat + d:.5f},{lon + d:.5f},{lat - d:.5f}"
        qs = urllib.parse.urlencode(
            {
                "q": name.strip(),
                "format": "jsonv2",
                "extratags": "1",
                "addressdetails": "1",
                "bounded": "1",
                "viewbox": vb,
                "limit": "3",
            }
        )
        rows = _get_json(f"https://nominatim.openstreetmap.org/search?{qs}")
        if isinstance(rows, list) and rows:
            best = min(
                rows,
                key=lambda r: _dist_m(lat, lon, float(r.get("lat", lat)), float(r.get("lon", lon))),
            )
            if _dist_m(lat, lon, float(best.get("lat", lat)), float(best.get("lon", lon))) <= 250:
                item = best
    if item is None:
        qs = urllib.parse.urlencode(
            {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "format": "jsonv2", "extratags": "1", "zoom": "18"}
        )
        rev = _get_json(f"https://nominatim.openstreetmap.org/reverse?{qs}")
        if isinstance(rev, dict) and not rev.get("error"):
            item = rev
    if not isinstance(item, dict):
        return {}
    tags = item.get("extratags") or {}
    website = _clean_url(tags.get("website") or tags.get("contact:website") or tags.get("url"))
    phone = (tags.get("phone") or tags.get("contact:phone") or "").strip()
    hours = (tags.get("opening_hours") or "").strip()
    fhrs = tags.get("fhrs:rating") or tags.get("fhrs:hygiene")
    hygiene = int(fhrs) if isinstance(fhrs, str) and fhrs.isdigit() and 0 <= int(fhrs) <= 5 else None
    highlights: list[str] = []
    if tags.get("cuisine"):
        highlights.append(tags["cuisine"].replace("_", " ").replace(";", " · ").title())
    if tags.get("wheelchair") == "yes":
        highlights.append("Wheelchair accessible")
    if tags.get("outdoor_seating") == "yes":
        highlights.append("Outdoor seating")
    if tags.get("internet_access") in ("wlan", "yes", "wifi"):
        highlights.append("Wi-Fi")
    if tags.get("takeaway") == "yes":
        highlights.append("Takeaway")
    return {
        "website": website,
        "phone": phone,
        "hours": hours,
        "address": (item.get("display_name") or "").strip(),
        "hygiene_rating": hygiene,
        "highlights": highlights[:6],
        "wikipedia_tag": (tags.get("wikipedia") or "").strip(),
        "osm_image": _clean_url(tags.get("image")),
    }


def _name_matches(name: str, title: str) -> bool:
    low_n = name.strip().lower()
    low_t = title.strip().lower()
    if not low_n or not low_t:
        return False
    if low_n in low_t or low_t in low_n:
        return True
    stop = {"london", "station", "street", "road", "square", "park", "house", "hotel", "cafe", "bar", "the", "and"}
    words_n = {w for w in re.findall(r"[a-z0-9]{4,}", low_n) if w not in stop}
    words_t = {w for w in re.findall(r"[a-z0-9]{4,}", low_t) if w not in stop}
    return bool(words_n & words_t)


def _fetch_wikipedia(lat: float, lon: float, name: str) -> dict:
    qs = urllib.parse.urlencode(
        {
            "action": "query",
            "generator": "geosearch",
            "ggscoord": f"{lat:.6f}|{lon:.6f}",
            "ggsradius": "180",
            "ggslimit": "5",
            "prop": "pageimages|extracts|info",
            "exintro": "1",
            "explaintext": "1",
            "exsentences": "2",
            "pithumbsize": "960",
            "inprop": "url",
            "format": "json",
        }
    )
    data = _get_json(f"https://en.wikipedia.org/w/api.php?{qs}")
    pages = list(((data or {}).get("query") or {}).get("pages", {}).values()) if isinstance(data, dict) else []
    if not pages:
        return {}
    chosen = None
    if name.strip():
        for p in pages:
            if _name_matches(name, str(p.get("title") or "")):
                chosen = p
                break
        if chosen is None:
            return {}
    else:
        chosen = pages[0]
    thumb = (chosen.get("thumbnail") or {}).get("source") or ""
    return {
        "summary": (chosen.get("extract") or "").strip()[:320],
        "wiki_title": (chosen.get("title") or "").strip(),
        "wiki_url": (chosen.get("fullurl") or "").strip(),
        "photo": {"url": thumb, "caption": chosen.get("title") or "", "source": "Wikipedia"} if thumb else None,
    }


def _fetch_commons(lat: float, lon: float) -> list[dict]:
    qs = urllib.parse.urlencode(
        {
            "action": "query",
            "generator": "geosearch",
            "ggscoord": f"{lat:.6f}|{lon:.6f}",
            "ggsradius": "130",
            "ggslimit": "6",
            "ggsnamespace": "6",
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": "960",
            "format": "json",
        }
    )
    data = _get_json(f"https://commons.wikimedia.org/w/api.php?{qs}")
    pages = list(((data or {}).get("query") or {}).get("pages", {}).values()) if isinstance(data, dict) else []
    out: list[dict] = []
    for p in pages:
        title = str(p.get("title") or "")
        low = title.lower()
        if any(low.endswith(ext) for ext in _SKIP_EXT) or "map" in low or "logo" in low or "icon" in low:
            continue
        info = (p.get("imageinfo") or [{}])[0]
        url = info.get("thumburl") or info.get("url") or ""
        if not url:
            continue
        clean_title = title.removeprefix("File:").rsplit(".", 1)[0].replace("_", " ")[:90]
        out.append({"url": url, "full_url": info.get("url") or url, "caption": clean_title, "source": "Wikimedia"})
    return out[:5]


def _fetch_panoramax(lat: float, lon: float) -> list[dict]:
    feats = []
    for d in (0.0016, 0.0032):
        url = f"https://api.panoramax.xyz/api/search?bbox={lon - d:.5f},{lat - d:.5f},{lon + d:.5f},{lat + d:.5f}&limit=6"
        data = _get_json(url)
        cand = (data or {}).get("features") if isinstance(data, dict) else None
        if isinstance(cand, list) and cand:
            feats = cand
            break
    if not feats:
        return []
    out: list[dict] = []
    for f in feats:
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        plon, plat = float(coords[0]), float(coords[1])
        assets = f.get("assets") or {}
        sd = (assets.get("sd") or {}).get("href") or ""
        thumb = (assets.get("thumb") or {}).get("href") or sd
        hd = (assets.get("hd") or {}).get("href") or sd
        if not sd and not thumb:
            continue
        pid = str(f.get("id") or "")
        props = f.get("properties") or {}
        dist = round(_dist_m(lat, lon, plat, plon))
        out.append(
            {
                "id": pid,
                "image_url": sd or thumb,
                "thumb_url": thumb,
                "hd_url": hd or sd or thumb,
                "lat": plat,
                "lon": plon,
                "distance_m": dist,
                "heading": props.get("view:azimuth") if props.get("view:azimuth") is not None else _bearing(plat, plon, lat, lon),
                "captured_at": str(props.get("datetime") or "")[:10],
                "viewer_url": f"https://api.panoramax.xyz/#focus=pic&pic={pid}" if pid else "",
            }
        )
    out.sort(key=lambda item: item["distance_m"])
    return out[:4]


def _fetch_website_og(website: str) -> dict:
    if not website or not _is_public_url(website):
        return {}
    req = urllib.request.Request(website, headers={"User-Agent": UA, "Accept": "text/html"})
    try:
        with _SAFE_OPENER.open(req, timeout=2.5) as resp:
            if resp.status != 200 or "html" not in (resp.headers.get("Content-Type") or "").lower():
                return {}
            html = resp.read(49_152).decode("utf-8", "replace")
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        return {}
    m = _OG_IMG_RE.search(html) or _OG_IMG_REV_RE.search(html)
    img = urllib.parse.urljoin(website, unescape(m.group(1).strip())) if m else ""
    if img and not img.startswith(("http://", "https://")):
        img = ""
    dm = _DESC_RE.search(html)
    desc = unescape(dm.group(1).strip())[:240] if dm else ""
    return {"og_image": img, "description": desc}


def _fetch_live(lat: float, lon: float, name: str) -> dict:
    with ThreadPoolExecutor(max_workers=4) as pool:
        f_nom = pool.submit(_fetch_nominatim, lat, lon, name)
        f_wiki = pool.submit(_fetch_wikipedia, lat, lon, name)
        f_com = pool.submit(_fetch_commons, lat, lon)
        f_pan = pool.submit(_fetch_panoramax, lat, lon)
        nom = f_nom.result()
        wiki = f_wiki.result()
        commons = f_com.result()
        panos = f_pan.result()

    photos: list[dict] = []
    seen_urls: set[str] = set()

    def _add_photo(p: dict | None):
        if not p or not p.get("url") or p["url"] in seen_urls:
            return
        seen_urls.add(p["url"])
        photos.append(p)

    if nom.get("osm_image"):
        _add_photo({"url": nom["osm_image"], "caption": name or "Photo", "source": "OSM"})
    _add_photo(wiki.get("photo"))
    for c in commons:
        _add_photo(c)

    og: dict = {}
    if nom.get("website") and (len(photos) < 2 or not wiki.get("summary")):
        og = _fetch_website_og(nom["website"])
        if og.get("og_image"):
            _add_photo({"url": og["og_image"], "caption": name or "Website", "source": "Website"})

    gsv_url = f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat:.6f},{lon:.6f}"
    hours_raw = nom.get("hours") or ""
    return {
        "website": nom.get("website") or "",
        "phone": nom.get("phone") or "",
        "hours": hours_raw,
        "address": nom.get("address") or "",
        "hygiene_rating": nom.get("hygiene_rating"),
        "highlights": nom.get("highlights") or [],
        "summary": wiki.get("summary") or og.get("description") or "",
        "wiki_url": wiki.get("wiki_url") or "",
        "photos": photos[:6],
        "street_view": panos,
        "street_view_url": (panos[0]["viewer_url"] if panos and panos[0].get("viewer_url") else gsv_url),
        "gsv_url": gsv_url,
    }


def _read_cache(key: str, db_path: Path | None) -> dict | None:
    now = time.time()
    with _MEM_LOCK:
        hit = _MEM.get(key)
        if hit and now - hit[0] < CACHE_TTL_S:
            _MEM.move_to_end(key)
            return dict(hit[1])
    try:
        con = _open_cache(db_path)
        try:
            row = con.execute(
                "SELECT payload, fetched_at FROM intel_cache WHERE key = ?", (key,)
            ).fetchone()
        finally:
            con.close()
        if row and now - float(row[1]) < CACHE_TTL_S:
            parsed = json.loads(row[0])
            with _MEM_LOCK:
                _MEM[key] = (float(row[1]), parsed)
                if len(_MEM) > MEM_MAX:
                    _MEM.popitem(last=False)
            return dict(parsed)
    except (sqlite3.Error, ValueError):
        return None
    return None


def _has_signal(data: dict) -> bool:
    return bool(
        data.get("website")
        or data.get("phone")
        or data.get("hours")
        or data.get("address")
        or data.get("summary")
        or data.get("photos")
        or data.get("street_view")
    )


def _write_cache(key: str, data: dict, db_path: Path | None) -> None:
    if not _has_signal(data):
        return
    now = time.time()
    with _MEM_LOCK:
        _MEM[key] = (now, dict(data))
        _MEM.move_to_end(key)
        while len(_MEM) > MEM_MAX:
            _MEM.popitem(last=False)
    try:
        con = _open_cache(db_path)
        try:
            con.execute(
                "INSERT INTO intel_cache (key, payload, fetched_at) VALUES (?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, fetched_at=excluded.fetched_at",
                (key, json.dumps(data), now),
            )
            con.execute(
                "DELETE FROM intel_cache WHERE key IN ("
                " SELECT key FROM intel_cache ORDER BY fetched_at DESC LIMIT -1 OFFSET ?)",
                (CACHE_DB_MAX,),
            )
            con.commit()
        finally:
            con.close()
    except sqlite3.Error:
        return


def place_detail(
    lat: float,
    lon: float,
    name: str = "",
    hours_hint: str = "",
    *,
    db_path: Path | None = None,
    skip_network: bool = False,
) -> dict:
    """Return cached or freshly gathered public intel for one place."""
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("coordinates out of range")
    key = place_key(lat, lon, name)
    cached = _read_cache(key, db_path)
    if cached is None:
        if skip_network:
            gsv = f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat:.6f},{lon:.6f}"
            cached = {
                "website": "", "phone": "", "hours": hours_hint, "address": "",
                "hygiene_rating": None, "highlights": [], "summary": "", "wiki_url": "",
                "photos": [], "street_view": [], "street_view_url": gsv, "gsv_url": gsv,
            }
        else:
            with _INFLIGHT_LOCK:
                lock = _INFLIGHT.setdefault(key, threading.Lock())
            try:
                with lock:
                    cached = _read_cache(key, db_path)
                    if cached is None:
                        cached = _fetch_live(lat, lon, name)
                        _write_cache(key, cached, db_path)
            finally:
                with _INFLIGHT_LOCK:
                    if _INFLIGHT.get(key) is lock and not lock.locked():
                        _INFLIGHT.pop(key, None)

    hours_raw = cached.get("hours") or hours_hint or ""
    hours_eval = place_hours.evaluate_hours(hours_raw)
    return {
        **cached,
        "place_key": key,
        "hours": hours_raw,
        "open_now": hours_eval["open_now"],
        "status_label": hours_eval["status_label"],
        "today_hours": hours_eval["today_hours"],
    }


def list_reviews(con: sqlite3.Connection, pkey: str, room_id: str | None = None) -> dict:
    """Return rating summary + up to 20 newest reviews for a place key."""
    if room_id is not None:
        agg = con.execute(
            "SELECT COUNT(*), AVG(rating) FROM place_reviews WHERE room_id = ? AND place_key = ?",
            (room_id, pkey),
        ).fetchone()
        rows = con.execute(
            "SELECT id, author, rating, text, tags, created_at FROM place_reviews"
            " WHERE room_id = ? AND place_key = ? ORDER BY created_at DESC LIMIT 20",
            (room_id, pkey),
        ).fetchall()
    else:
        agg = con.execute(
            "SELECT COUNT(*), AVG(rating) FROM place_reviews WHERE place_key = ?",
            (pkey,),
        ).fetchone()
        rows = con.execute(
            "SELECT id, author, rating, text, tags, created_at FROM place_reviews"
            " WHERE place_key = ? ORDER BY created_at DESC LIMIT 20",
            (pkey,),
        ).fetchall()
    reviews = []
    for r in rows:
        try:
            tags = json.loads(r["tags"] or "[]")
        except ValueError:
            tags = []
        reviews.append(
            {
                "id": r["id"],
                "author": r["author"],
                "rating": int(r["rating"]),
                "text": r["text"],
                "tags": tags if isinstance(tags, list) else [],
                "created_at": int(r["created_at"]),
            }
        )
    count = int(agg[0] or 0) if agg else 0
    avg = round(float(agg[1]), 1) if agg and agg[1] is not None and count else None
    return {"rating_avg": avg, "rating_count": count, "reviews": reviews}


def add_review(
    con: sqlite3.Connection,
    pkey: str,
    author: str,
    rating: int,
    text: str,
    tags: list[str] | None = None,
    room_id: str | None = None,
) -> dict:
    if isinstance(rating, bool) or not isinstance(rating, int) or not (1 <= rating <= 5):
        raise ValueError("rating must be 1..5")
    clean_text = (text or "").strip()[:280]
    clean_author = (author or "anon").strip()[:40] or "anon"
    clean_tags = [str(t).strip()[:24] for t in (tags or []) if str(t).strip()][:5]
    now = int(time.time())
    rid = f"rev-{now}-{secrets.token_hex(6)}"
    if room_id is not None:
        con.execute(
            "INSERT INTO place_reviews (id, room_id, place_key, author, rating, text, tags, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (rid, room_id, pkey, clean_author, rating, clean_text, json.dumps(clean_tags), now),
        )
    else:
        con.execute(
            "INSERT INTO place_reviews (id, place_key, author, rating, text, tags, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (rid, pkey, clean_author, rating, clean_text, json.dumps(clean_tags), now),
        )
    con.commit()
    return {
        "id": rid,
        "place_key": pkey,
        "author": clean_author,
        "rating": rating,
        "text": clean_text,
        "tags": clean_tags,
        "created_at": now,
    }
