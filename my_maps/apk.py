"""The staged release APK: what version it is, and resumable bytes to hand out.

An APK is someone else's container, so nothing here trusts it: the manifest is
read as raw binary XML (no android tooling on this machine), and a file that is
not a zip simply reports "no version" instead of taking the server down.
"""

from __future__ import annotations

import hashlib
import json
import stat
import struct
import threading
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config, pack

CHUNK = 65_536
APK_TYPE = "application/vnd.android.package-archive"
FILENAME = "mymaps-release.apk"

STRING_POOL = 0x0001
RESOURCE_MAP = 0x0180
START_ELEMENT = 0x0102
RES_VERSION_CODE = 0x0101021B
RES_VERSION_NAME = 0x0101021C
TYPE_STRING = 0x03
TYPE_INTS = (0x10, 0x11, 0x12)
NO_ENTRY = 0xFFFFFFFF


@dataclass(frozen=True)
class Manifest:
    version_code: int = 0
    version_name: str = ""


@dataclass(frozen=True)
class Sidecar:
    notes: str = ""
    version_code: int = 0
    version_name: str = ""


@dataclass(frozen=True)
class ApkMeta:
    available: bool = False
    version_code: int = 0
    version_name: str = ""
    bytes: int = 0
    sha256: str = ""
    etag: str = ""
    notes: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


MISSING = ApkMeta()


# ---- binary XML ---------------------------------------------------------
def _strings(data: bytes, off: int, hsize: int) -> list[str]:
    count, _styles, flags, start, _styles_start = struct.unpack_from(
        "<IIIII", data, off + 8
    )
    offsets = struct.unpack_from(f"<{count}I", data, off + hsize)
    base = off + start
    utf8 = bool(flags & 0x100)
    out: list[str] = []
    for rel in offsets:
        pos = base + rel
        if utf8:
            length = data[pos]
            pos += 1
            if length & 0x80:
                length = ((length & 0x7F) << 8) | data[pos]
                pos += 1
            out.append(data[pos : pos + length].decode("utf-8", "replace"))
        else:
            length = struct.unpack_from("<H", data, pos)[0]
            pos += 2
            if length & 0x8000:
                low = struct.unpack_from("<H", data, pos)[0]
                pos += 2
                length = ((length & 0x7FFF) << 16) | low
            out.append(data[pos : pos + length * 2].decode("utf-16-le", "replace"))
    return out


def _resids(data: bytes, off: int, hsize: int, size: int) -> tuple[int, ...]:
    count = max(0, (size - hsize) // 4)
    return struct.unpack_from(f"<{count}I", data, off + hsize) if count else ()


def _key(name_idx: int, strings: list[str], resids: tuple[int, ...]) -> str:
    """Map an attribute to its name by resource id first, spelling second."""
    rid = resids[name_idx] if name_idx < len(resids) else 0
    if rid == RES_VERSION_CODE:
        return "versionCode"
    if rid == RES_VERSION_NAME:
        return "versionName"
    name = strings[name_idx] if name_idx < len(strings) else ""
    return name if name in ("versionCode", "versionName") else ""


def _attr(data: bytes, off: int, strings: list[str]) -> tuple[int, object]:
    _ns, name_idx, raw, _sz, _res0, dtype, value = struct.unpack_from(
        "<IIIHBBI", data, off
    )
    if raw != NO_ENTRY and raw < len(strings):
        return name_idx, strings[raw]
    if dtype == TYPE_STRING and value < len(strings):
        return name_idx, strings[value]
    if dtype in TYPE_INTS:
        return name_idx, value & 0xFFFFFFFF
    return name_idx, None


def _manifest_attrs(
    data: bytes, off: int, hsize: int, strings: list[str], resids: tuple[int, ...]
) -> dict[str, object] | None:
    body = off + hsize
    roots = struct.unpack_from("<I", data, body + 4)[0]
    if roots >= len(strings) or strings[roots] != "manifest":
        return None
    attr_start, attr_size, attr_count = struct.unpack_from("<HHH", data, body + 8)
    found: dict[str, object] = {}
    for index in range(attr_count):
        name_idx, value = _attr(data, body + attr_start + index * attr_size, strings)
        key = _key(name_idx, strings, resids)
        if key:
            found[key] = value
    return found


def _walk(data: bytes) -> Manifest:
    strings: list[str] = []
    resids: tuple[int, ...] = ()
    elements: list[tuple[int, int]] = []
    off = 8  # skip the file-level XML chunk header
    while off + 8 <= len(data):
        ctype, hsize, size = struct.unpack_from("<HHI", data, off)
        if size < 8 or off + size > len(data):
            break
        if ctype == STRING_POOL:
            strings = _strings(data, off, hsize)
        elif ctype == RESOURCE_MAP:
            resids = _resids(data, off, hsize, size)
        elif ctype == START_ELEMENT:
            elements.append((off, hsize))
        off += size
    for off, hsize in elements:
        found = _manifest_attrs(data, off, hsize, strings, resids)
        if found is None:
            continue
        code = found.get("versionCode")
        name = found.get("versionName")
        return Manifest(
            code if isinstance(code, int) else 0, name if isinstance(name, str) else ""
        )
    return Manifest()


def parse_manifest(data: bytes) -> Manifest:
    """versionCode/versionName from AndroidManifest.xml bytes, or (0, "")."""
    try:
        return _walk(data)
    except (struct.error, IndexError):
        # truncated or hostile binary XML: no version is the honest answer
        return Manifest()


def read_manifest(apk: Path) -> Manifest:
    try:
        with zipfile.ZipFile(apk) as zf:
            data = zf.read("AndroidManifest.xml")
    except (zipfile.BadZipFile, KeyError, OSError, RuntimeError):
        return Manifest()
    return parse_manifest(data)


# ---- metadata -----------------------------------------------------------
def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _int(value: object) -> int:
    return value if isinstance(value, int) else 0


def sidecar(path: Path) -> Sidecar:
    """Optional `<apk>.json` beside the build: release notes, and versions for
    synthetic files that carry no readable manifest."""
    raw = path.with_name(path.name + ".json")
    try:
        payload = json.loads(raw.read_text())
    except (OSError, ValueError):
        return Sidecar()
    if not isinstance(payload, dict):
        return Sidecar()
    return Sidecar(
        notes=str(payload.get("notes") or ""),
        version_code=_int(payload.get("version_code")),
        version_name=str(payload.get("version_name") or ""),
    )


_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple[int, int], ApkMeta]] = {}


def _build(path: Path, st) -> ApkMeta:
    manifest = read_manifest(path)
    side = sidecar(path)
    return ApkMeta(
        available=True,
        version_code=manifest.version_code or side.version_code,
        version_name=manifest.version_name or side.version_name,
        bytes=st.st_size,
        sha256=sha256(path),
        etag=pack.etag(path) or "",
        notes=side.notes,
    )


def meta(path: Path | None = None) -> ApkMeta:
    """Cached by (path, mtime, size): /v2/health costs one stat per call."""
    target = path or config.apk_path()
    try:
        st = target.stat()
    except OSError:
        return MISSING
    if not stat.S_ISREG(st.st_mode):
        return MISSING
    key = str(target.resolve())
    stamp = (st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    built = _build(target, st)
    with _CACHE_LOCK:
        _CACHE[key] = (stamp, built)
    return built


# ---- delivery -----------------------------------------------------------
def _if_range_matches(header: str | None, tag: str) -> bool:
    """A stale validator means the resume is against other bytes: serve 200."""
    return not header or header.strip() == tag


def _headers(handler, start: int, end: int, tag: str, digest: str):
    length = end - start + 1
    handler.send_header("Content-Type", APK_TYPE)
    handler.send_header("Content-Length", str(length))
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("ETag", tag)
    handler.send_header("X-Apk-Sha256", digest)
    handler.send_header("Content-Disposition", f'attachment; filename="{FILENAME}"')
    handler.send_header("Cache-Control", "no-store")
    return length


def _write_body(handler, path: Path, start: int, length: int) -> None:
    """Copy the span out. A phone that hangs up mid-download is not an error."""
    try:
        with path.open("rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                block = fh.read(min(CHUNK, left))
                if not block:
                    break
                handler.wfile.write(block)
                left -= len(block)
    except (BrokenPipeError, ConnectionResetError):
        return


def serve_apk(handler, path: Path, head_only: bool = False) -> None:
    try:
        st = path.stat()
    except OSError:
        return handler._error(404, "no apk staged")
    if not stat.S_ISREG(st.st_mode):
        return handler._error(404, "no apk staged")
    size = st.st_size
    tag = pack.etag(path) or ""
    info = meta(path)  # the digest header comes from the same cache as health
    rng = handler.headers.get("Range", "")
    span = pack.parse_range(rng, size) if rng else None
    if rng and span is None:
        handler.send_response(416)
        handler.send_header("Content-Range", f"bytes */{size}")
        handler.send_header("Content-Length", "0")
        handler.send_header("Accept-Ranges", "bytes")
        handler.end_headers()
        return
    if span and not _if_range_matches(handler.headers.get("If-Range"), tag):
        span = None  # the file changed under the resume: start again from 0
    start, end = span if span else (0, size - 1)
    handler.send_response(206 if span else 200)
    length = _headers(handler, start, end, tag, info.sha256)
    if span:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    handler.end_headers()
    if head_only or handler.command == "HEAD":
        return
    _write_body(handler, path, start, length)
