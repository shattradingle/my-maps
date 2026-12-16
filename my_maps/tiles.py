"""The basemap: one OpenStreetMap archive on disk, served as z/x/y tiles.

The archive is a PMTiles file (the whole city in one file, made by go-pmtiles
from the daily planetiler build). go-pmtiles is the reader that turns a
position into the bytes of one tile; this module starts it and proxies it, so
the browser only ever talks to one origin and one port.
"""

from __future__ import annotations

import http.client
import os
import shutil
import subprocess
import threading
import time
from functools import lru_cache
from pathlib import Path

from . import config

TILES_PORT = int(os.environ.get("MYMAPS_TILES_PORT", "7791"))
START_TIMEOUT = 10.0

#: only one request may decide to spawn the reader: two concurrent tile asks
#: used to race into two go-pmtiles processes fighting over one port
_START_LOCK = threading.Lock()


def binary() -> str | None:
    for cand in (
        shutil.which("pmtiles"),
        shutil.which("go-pmtiles"),
        str(Path.home() / "go/bin/go-pmtiles"),
    ):
        if cand and Path(cand).exists():
            return cand
    return None


def path() -> Path:
    return config.TILES_DIR / config.TILES_NAME


def archive_name() -> str:
    return path().stem


def ready(timeout: float = 1.5) -> bool:
    """Is the reader answering for this archive?

    The timeout is deliberately short: /healthz must never wait on a dead
    reader, and a caller that needs tile bytes uses proxy() instead.
    """
    if not path().exists():
        return False
    try:
        conn = http.client.HTTPConnection("127.0.0.1", TILES_PORT, timeout=timeout)
        conn.request("GET", f"/{archive_name()}/0/0/0.mvt")
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status < 500
    except OSError:
        return False


def ensure_running(wait: float = START_TIMEOUT) -> str:
    """Spawn the reader at most once, even when tile requests arrive together."""
    with _START_LOCK:
        return _ensure_running_locked(wait)


def _ensure_running_locked(wait: float) -> str:
    if not path().exists():
        return f"missing {path()}"
    if ready():
        return "already up"
    exe = binary()
    if not exe:
        return "go-pmtiles not installed"
    subprocess.Popen(
        serve_args(exe),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.time() + wait
    while time.time() < deadline:
        if ready():
            return "started"
        time.sleep(0.2)
    return "failed to start"


@lru_cache(maxsize=4)
def _serve_help(exe: str) -> str:
    """What this go-pmtiles build says it can take. Empty when it cannot be asked."""
    try:
        done = subprocess.run(
            [exe, "serve", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"{done.stdout or ''}\n{done.stderr or ''}"


def serve_args(exe: str) -> list[str]:
    """Reader arguments, bound to this machine when the build lets us say so.

    The tile endpoint has no token in front of it, so it must not listen on the
    LAN. Older builds only know `--host`; this one calls it `--interface`, and a
    build that knows neither gets today's behaviour rather than an unknown flag.
    """
    args = [exe, "serve", str(config.TILES_DIR), f"--port={TILES_PORT}", "--cors=*"]
    options = _serve_help(exe)
    if "--interface" in options:
        args.append("--interface=127.0.0.1")
    elif "--host" in options:
        args.append("--host=127.0.0.1")
    return args


def proxy(handler, zxy: str) -> bool:
    """Copy one tile (and its own headers) through. True when it was answered."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", TILES_PORT, timeout=30)
        conn.request("GET", f"/{archive_name()}/{zxy}")
        resp = conn.getresponse()
    except OSError:
        return False
    try:
        if resp.status in (204, 404):
            resp.read()
            handler._headers_sent = True
            handler.send_response(204)
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.send_header("Content-Length", "0")
            handler.send_header("Cache-Control", "private, max-age=3600")
            handler.end_headers()
            return True
        if resp.status != 200:
            handler._error(resp.status, "tile backend error")
            return True
        body = resp.read()
        handler._headers_sent = True
        handler.send_response(200)
        handler.send_header("Access-Control-Allow-Origin", "*")
        handler.send_header(
            "Content-Type", resp.getheader("Content-Type", "application/x-protobuf")
        )
        if resp.getheader("Content-Encoding"):
            handler.send_header("Content-Encoding", resp.getheader("Content-Encoding"))
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "private, max-age=604800")
        handler.end_headers()
        # HEAD asks for the headers only; writing a body makes the next request
        # read this tile's bytes as its own response line.
        if handler.command != "HEAD":
            handler.wfile.write(body)
    finally:
        conn.close()
    return True
