"""story_radar's outputs, read-only: the ledger, watchlist, alerts and dossiers.

Everything is parsed once per file change by filecache, so a redraw does not
re-read the four-megabyte dossier. Malformed ledger lines are skipped line by
line instead of killing the whole read.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import clock, config
from .filecache import _JSON_CACHE, load_json, stamp

_TASTE_CACHE: dict[str, tuple[Any, dict[str, bool]]] = {}


@dataclass(frozen=True)
class Story:
    handle: str
    story_id: str
    epoch: float
    lat: float
    lon: float
    label: str
    zone: str
    tier: str
    thumb: str
    posted_at: str

    @property
    def ts(self) -> float:
        if self.posted_at:
            stamp_ = clock.epoch(self.posted_at)
            if stamp_ is not None:
                return stamp_
        return self.epoch


def _num(value: object, default: float | None = 0.0) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    return default


def _story(raw: object) -> Story | None:
    if not isinstance(raw, dict):
        return None
    handle = str(raw.get("handle") or "")
    lat = _num(raw.get("lat"), None)
    lon = _num(raw.get("lon"), None)
    epoch = _num(raw.get("epoch"), None)
    if not handle or lat is None or lon is None or epoch is None:
        return None
    return Story(
        handle=handle,
        story_id=str(raw.get("story_id") or ""),
        epoch=epoch,
        lat=lat,
        lon=lon,
        label=str(raw.get("label") or ""),
        zone=str(raw.get("zone") or ""),
        tier=str(raw.get("tier") or ""),
        thumb=str(raw.get("proof_png") or ""),
        posted_at=str(raw.get("posted_at") or ""),
    )


def ledger(path: Path | None = None) -> list[Story]:
    """story_radar's placed stories. Malformed lines are skipped, never fatal."""
    target = Path(path or config.STORY_DIR / "ledger.jsonl")
    current = stamp(target)
    if current is None:
        return []
    key = f"ledger:{target}"
    hit = _JSON_CACHE.get(key)
    if hit and hit[0] == current:
        return hit[1]
    try:
        text = target.read_text()
    except OSError:
        return []
    out: list[Story] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        story = _story(raw)
        if story is not None:
            out.append(story)
    _JSON_CACHE[key] = (current, out)
    return out


def watchlist() -> set[str]:
    data = load_json(config.STORY_DIR / "watchlist.json")
    handles = data.get("handles") if isinstance(data, dict) else None
    return {str(h) for h in handles} if isinstance(handles, list) else set()


def cluster_alerts() -> dict[str, float]:
    data = load_json(config.STORY_DIR / "cluster_alerts.json")
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))}


def dossier() -> dict[str, Any]:
    data = load_json(config.STORY_DIR / "dossier.json")
    profiles = data.get("profiles") if isinstance(data, dict) else None
    return profiles if isinstance(profiles, dict) else {}


def taste_map() -> dict[str, bool]:
    """handle -> did story_radar's taste pass accept them. Built once per dossier."""
    target = config.STORY_DIR / "dossier.json"
    current = stamp(target)
    if current is None:
        return {}
    hit = _TASTE_CACHE.get(str(target))
    if hit and hit[0] == current:
        return hit[1]
    out: dict[str, bool] = {}
    for handle, profile in dossier().items():
        taste = profile.get("taste") if isinstance(profile, dict) else None
        if isinstance(taste, dict):
            out[str(handle)] = bool(taste.get("meets_mtb"))
    _TASTE_CACHE[str(target)] = (current, out)
    return out


def thumb_url(raw: str | None) -> str:
    """A local media path as a URL the app already knows how to serve."""
    if not raw:
        return ""
    try:
        rel = Path(raw).relative_to(config.INSTA_THUMBS)
    except ValueError:
        return ""
    return f"/media/{rel.as_posix()}"


def _read_excerpt(path: Path, limit: int) -> str:
    try:
        text = path.read_text()
    except OSError:
        return ""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            text = text[end + 4:]
    words = " ".join(line.strip("# ").strip() for line in text.splitlines())
    return " ".join(words.split())[:limit]


def vault_excerpt(handle: str, limit: int = 350) -> str:
    """First paragraph-ish text of a matching Vault dossier, if one exists."""
    if not handle:
        return ""
    root = config.VAULT_DOSSIERS
    for candidate in (
        root / "instagram" / f"{handle}.md",
        root / "tiktok" / f"{handle}.md",
        root / f"{handle}.md",
    ):
        text = _read_excerpt(candidate, limit)
        if text:
            return text
    try:
        matches = sorted(root.glob(f"*/{handle}.md"))
    except OSError:
        matches = []
    for candidate in matches:
        text = _read_excerpt(candidate, limit)
        if text:
            return text
    return ""


def now_ts() -> float:
    return time.time()
