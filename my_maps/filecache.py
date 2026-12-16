"""A tiny parsed-JSON memo keyed by the file's mtime and size.

Both the store view and the story view want this, so it lives on its own. A
redraw only re-reads a file when its bytes actually moved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_JSON_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}


def stamp(path: Path) -> tuple[int, int] | None:
    """Identity of a file's current contents. A missing file has none."""
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


def load_json(path: Path) -> Any:
    """A parsed JSON file, re-read only when its mtime or size moved."""
    current = stamp(path)
    if current is None:
        return None
    key = str(path)
    hit = _JSON_CACHE.get(key)
    if hit and hit[0] == current:
        return hit[1]
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    _JSON_CACHE[key] = (current, data)
    return data
