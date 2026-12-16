"""The whole basemap as one downloadable file, with resumable ranges."""

from __future__ import annotations

import re
from pathlib import Path

CHUNK = 65_536


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """(start, end) inclusive for a single byte range, or None when it cannot
    be served. `bytes=-N` means the last N bytes, which a resumed download
    uses and the old parser silently read as `bytes=0-N`.
    """
    match = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header or "")
    if not match or (not match.group(1) and not match.group(2)) or size <= 0:
        return None
    if not match.group(1):
        wanted = int(match.group(2))
        if wanted <= 0:
            return None
        return max(0, size - wanted), size - 1
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else size - 1
    if start >= size or end < start:
        return None
    return start, min(end, size - 1)


def _tag(info) -> str:
    """Strong validator from the two things that change when the bytes do."""
    return f'"{info.st_size:x}-{info.st_mtime_ns:x}"'


def etag(path: Path) -> str | None:
    """The archive's current ETag, or None when there is no archive."""
    try:
        return _tag(path.stat())
    except OSError:
        return None


def send(handler, path: Path) -> None:
    """Stream the archive, or the one range the caller asked for."""
    if not path.is_file():
        handler._error(404, "no basemap archive on the pc")
        return
    stat = path.stat()
    size = stat.st_size
    tag = _tag(stat)
    if handler.headers.get("If-None-Match") == tag:
        handler._headers_sent = True
        handler.send_response(304)
        handler.send_header("ETag", tag)
        handler.end_headers()
        return
    rng = handler.headers.get("Range", "")
    span = parse_range(rng, size) if rng else None
    if rng and span is None:
        handler._headers_sent = True
        handler.send_response(416)
        handler.send_header("Content-Range", f"bytes */{size}")
        handler.send_header("Content-Length", "0")
        handler.send_header("Accept-Ranges", "bytes")
        handler.end_headers()
        return
    start, end = span if span else (0, size - 1)
    length = end - start + 1
    handler._headers_sent = True
    handler.send_response(206 if span else 200)
    handler.send_header("Content-Type", "application/octet-stream")
    handler.send_header("Content-Length", str(length))
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("ETag", tag)
    handler.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
    if span:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    handler.end_headers()
    if handler.command == "HEAD":
        return
    with path.open("rb") as fh:
        fh.seek(start)
        left = length
        while left > 0:
            chunk = fh.read(min(CHUNK, left))
            if not chunk:
                break
            handler.wfile.write(chunk)
            left -= len(chunk)
