"""Debug sink: an instrumented test posts what it rendered, nothing else."""

from __future__ import annotations

import os
import re
from pathlib import Path

MAX_BYTES = 8_000_000
#: a client-chosen name is a filename, never a path: no slash can appear, so it
#: cannot climb out of the sink directory
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")


def safe_name(raw: str | None) -> str | None:
    name = (raw or "shot").strip()
    return name if SAFE_NAME.fullmatch(name) else None


def save(handler) -> None:
    target = os.environ.get("MYMAPS_TEST_SINK", "")
    if not target:
        return handler._error(404, "test sink disabled")
    name = safe_name(handler.headers.get("X-Shot-Name"))
    if name is None:
        return handler._error(400, "bad shot name")
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0 or length > MAX_BYTES:
        return handler._error(400, "bad image")
    body = handler.rfile.read(length)
    out = Path(target) / f"{name}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(body)
    return handler._json({"saved": str(out)})
