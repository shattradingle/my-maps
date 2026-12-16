"""APK update rail: binary manifest parsing, resumed downloads, cached metadata."""

import json
import struct
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from my_maps import apk, config, server

REAL_APK = config.apk_path()

# ---- synthetic manifest --------------------------------------------------
def _pool(strings):
    offsets, blob = [], b""
    for text in strings:
        offsets.append(len(blob))
        blob += struct.pack("<H", len(text)) + text.encode("utf-16-le") + b"\x00\x00"
    hsize = 28
    start = hsize + 4 * len(strings)
    body = b"".join(struct.pack("<I", off) for off in offsets) + blob
    head = struct.pack(
        "<HHIIIIII", 0x0001, hsize, hsize + len(body), len(strings), 0, 0, start, 0
    )
    return head + body


def _resmap(ids):
    body = b"".join(struct.pack("<I", rid) for rid in ids)
    return struct.pack("<HHI", 0x0180, 8, 8 + len(body)) + body


def _element(name_idx, attrs):
    chunk = b""
    for attr_name, raw, dtype, value in attrs:
        chunk += struct.pack("<IIIHBBI", 0xFFFFFFFF, attr_name, raw, 8, 0, dtype, value)
    size = 16 + 20 + len(chunk)
    node = struct.pack("<HHIII", 0x0102, 16, size, 0xFFFFFFFF, 0xFFFFFFFF)
    ext = struct.pack("<IIHHHHHH", 0xFFFFFFFF, name_idx, 20, 20, len(attrs), 0, 0, 0)
    return node + ext + chunk


def _manifest(code=2026121201, version="0.9.1"):
    pool = _pool(["manifest", "versionCode", "versionName", version])
    body = pool + _resmap([0, 0x0101021B, 0x0101021C]) + _element(
        0,
        [(1, 0xFFFFFFFF, 0x10, code), (2, 3, 0x03, 3)],
    )
    return struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body


def _apk_file(tmp_path, name="release.apk", **kw):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("AndroidManifest.xml", _manifest(**kw))
        zf.writestr("classes.dex", b"dex\n035\x00")
    return path


# ---- parsing -------------------------------------------------------------
def test_parses_the_real_staged_apk(tmp_path):
    target = REAL_APK if REAL_APK.is_file() else _apk_file(tmp_path)
    found = apk.read_manifest(target)
    assert found.version_code >= 2026121201
    assert found.version_name != ""


def test_parses_synthetic_axml_and_falls_back_to_attribute_names(tmp_path):
    found = apk.read_manifest(_apk_file(tmp_path))
    assert (found.version_code, found.version_name) == (2026121201, "0.9.1")

    pool = _pool(["manifest", "versionCode", "versionName", "2.0.0"])
    body = pool + _element(
        0, [(1, 0xFFFFFFFF, 0x10, 7), (2, 3, 0x03, 3)]
    )  # no resource map chunk at all
    data = struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body
    assert apk.parse_manifest(data) == apk.Manifest(7, "2.0.0")


@pytest.mark.parametrize("blob", [b"", b"not a zip", b"\x03\x00\x08\x00junk"])
def test_malformed_input_is_never_fatal(tmp_path, blob):
    path = tmp_path / "broken.apk"
    path.write_bytes(blob)
    assert apk.read_manifest(path) == apk.Manifest(0, "")


def test_sidecar_supplies_notes_and_versions_for_opaque_files(tmp_path):
    path = _apk_file(tmp_path)
    (tmp_path / "release.apk.json").write_text(json.dumps({
        "notes": "first beta", "version_code": 1, "version_name": "9.9",
    }))
    assert apk.sidecar(path).notes == "first beta"
    assert apk.meta(path).notes == "first beta"
    # a real manifest wins over the sidecar's version
    assert apk.meta(path).version_name == "0.9.1"


def test_metadata_cache_rebuilds_when_the_file_changes(tmp_path):
    path = _apk_file(tmp_path)
    first = apk.meta(path)
    assert first.available and len(first.sha256) == 64
    assert apk.meta(path) is first  # unchanged stat hits the cache

    path.write_bytes(path.read_bytes() + b"more")
    second = apk.meta(path)
    assert second is not first
    assert second.bytes == first.bytes + 4
    assert second.sha256 != first.sha256


# ---- endpoints -----------------------------------------------------------
def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    return urllib.request.urlopen(req, timeout=10)


def _status(url, headers=None):
    try:
        return _get(url, headers).status
    except urllib.error.HTTPError as err:
        return err.code


@pytest.fixture()
def no_apk(tmp_path, monkeypatch):
    monkeypatch.setenv("MYMAPS_APK", str(tmp_path / "absent.apk"))
    return tmp_path / "absent.apk"


@pytest.fixture()
def staged(no_apk, monkeypatch):
    path = _apk_file(no_apk.parent)
    monkeypatch.setenv("MYMAPS_APK", str(path))
    return path


@pytest.mark.usefixtures("no_apk")
def test_missing_apk_reports_unavailable_and_404(live):
    tok = server.token()
    body = json.loads(_get(f"{live}/v2/apk/meta?k={tok}").read())
    assert body["available"] is False and body["version_code"] == 0

    health = json.loads(_get(f"{live}/v2/health?k={tok}").read())
    assert health["apk_available"] is False
    assert health["apk_bytes"] == 0 and health["apk_sha256"] == ""

    assert _status(f"{live}/v2/apk?k={tok}") == 404
    assert _status(f"{live}/v2/apk") == 401


def test_full_download_headers_and_sha(live, staged):
    tok = server.token()
    raw = staged.read_bytes()
    resp = _get(f"{live}/v2/apk?k={tok}")
    assert resp.status == 200
    assert resp.headers["Content-Type"] == apk.APK_TYPE
    assert resp.headers["X-Apk-Sha256"] == apk.sha256(staged)
    assert resp.headers["Accept-Ranges"] == "bytes"
    assert resp.read() == raw

    meta = json.loads(_get(f"{live}/v2/apk/meta?k={tok}").read())
    assert meta["version_code"] == 2026121201
    assert meta["bytes"] == len(raw)
    assert meta["etag"] == resp.headers["ETag"]

    health = json.loads(_get(f"{live}/v2/health?k={tok}").read())
    assert health["apk_available"] is True
    assert health["apk_version_name"] == "0.9.1"
    assert health["apk_sha256"] == meta["sha256"]

    head = _get(f"{live}/v2/apk?k={tok}", {"Range": "bytes=0-0"})
    assert head.read() == raw[:1]


def test_range_resume_if_range_and_invalid_range(live, staged):
    tok = server.token()
    raw = staged.read_bytes()
    tag = apk.pack.etag(staged)

    resp = _get(f"{live}/v2/apk?k={tok}", {"Range": "bytes=4-"})
    assert resp.status == 206
    assert resp.headers["Content-Range"] == f"bytes 4-{len(raw) - 1}/{len(raw)}"
    assert resp.headers["ETag"] == tag
    assert resp.read() == raw[4:]

    resp = _get(f"{live}/v2/apk?k={tok}", {"Range": "bytes=-5"})
    assert resp.status == 206
    assert resp.read() == raw[-5:]

    resp = _get(
        f"{live}/v2/apk?k={tok}", {"Range": "bytes=4-", "If-Range": tag}
    )
    assert resp.status == 206

    resp = _get(
        f"{live}/v2/apk?k={tok}", {"Range": "bytes=4-", "If-Range": '"stale"'}
    )
    assert resp.status == 200
    assert resp.read() == raw

    assert _status(f"{live}/v2/apk?k={tok}", {"Range": "bytes=999999-"}) == 416


@pytest.mark.usefixtures("staged")
def test_bearer_auth_also_opens_the_apk(live):
    tok = server.token()
    assert _status(f"{live}/v2/apk/meta", {"Authorization": f"Bearer {tok}"}) == 200
    assert _status(f"{live}/v2/apk", {"Authorization": f"Bearer {tok}"}) == 200
    assert _status(f"{live}/v2/apk/meta", {"Authorization": "Bearer wrong"}) == 401


def test_apk_path_override_is_read_per_call(monkeypatch, tmp_path):
    monkeypatch.setenv("MYMAPS_APK", str(tmp_path / "one.apk"))
    assert config.apk_path() == tmp_path / "one.apk"
    monkeypatch.setenv("MYMAPS_APK", str(tmp_path / "two.apk"))
    assert config.apk_path() == tmp_path / "two.apk"
