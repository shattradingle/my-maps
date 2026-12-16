"""Regression tests for v5 tile 204s, story thumbnails, and style bounds."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest import mock

from my_maps import config, friends_web, pins, routes_v2, tiles


class _FakeHandler:
    def __init__(self) -> None:
        self.command = "GET"
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.errors: list[tuple[int, str]] = []
        self.wfile = io.BytesIO()
        self.sent: list[tuple[int, bytes, str, dict]] = []

    def send_response(self, code: int) -> None:
        self.status = code

    def send_header(self, k: str, v: str) -> None:
        self.headers[k] = v

    def end_headers(self) -> None:
        pass

    def send_error(self, code: int, msg: str = "") -> None:
        self.errors.append((code, msg))

    def _error(self, code: int, msg: str) -> None:
        self.errors.append((code, msg))

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.sent.append((code, body, ctype, extra or {}))


def test_tiles_proxy_returns_clean_204_without_error_body() -> None:
    fake_resp = mock.Mock()
    fake_resp.status = 204
    fake_resp.read.return_value = b""
    fake_conn = mock.Mock()
    fake_conn.getresponse.return_value = fake_resp
    h = _FakeHandler()

    with mock.patch("my_maps.tiles.http.client.HTTPConnection", return_value=fake_conn):
        assert tiles.proxy(h, "9/254/170.mvt") is True

    assert h.status == 204
    assert h.errors == []
    assert h.headers.get("Content-Length") == "0"
    assert h.wfile.getvalue() == b""


def test_tiles_proxy_turns_404_into_clean_204() -> None:
    fake_resp = mock.Mock()
    fake_resp.status = 404
    fake_resp.read.return_value = b"not found"
    fake_conn = mock.Mock()
    fake_conn.getresponse.return_value = fake_resp
    h = _FakeHandler()

    with mock.patch("my_maps.tiles.http.client.HTTPConnection", return_value=fake_conn):
        assert tiles.proxy(h, "16/32754/21768.mvt") is True

    assert h.status == 204
    assert h.errors == []
    assert h.wfile.getvalue() == b""


def test_thumb_serves_story_runs_and_blocks_traversal(tmp_path: Path, monkeypatch) -> None:
    insta_root = tmp_path / "insta_thumbs"
    story_dir = tmp_path / "story_radar"
    runs_dir = story_dir / "runs" / "abc123"
    insta_root.mkdir(parents=True)
    runs_dir.mkdir(parents=True)
    proof = runs_dir / "proof.png"
    proof.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    outside = tmp_path / "secret.txt"
    outside.write_text("nope")

    monkeypatch.setattr(config, "INSTA_THUMBS", insta_root)
    monkeypatch.setattr(config, "STORY_DIR", story_dir)

    assert pins._thumb_url(str(proof)) == "/story-media/abc123/proof.png"
    assert pins._thumb_url(str(outside)) == ""

    h_ok = _FakeHandler()
    with mock.patch("my_maps.routes_v2.sync.thumb_path", return_value=proof):
        routes_v2._thumb(h_ok, "/v2/thumb/story_1")
    assert len(h_ok.sent) == 1
    assert h_ok.sent[0][0] == 200
    assert h_ok.sent[0][1] == b"\x89PNG\r\n\x1a\nfake"

    h_bad = _FakeHandler()
    with mock.patch("my_maps.routes_v2.sync.thumb_path", return_value=outside):
        routes_v2._thumb(h_bad, "/v2/thumb/bad_1")
    assert h_bad.sent == []
    assert h_bad.errors and h_bad.errors[0][0] == 404


def test_friends_style_json_includes_london_bounds() -> None:
    style = friends_web._style_doc()
    basemap = style["sources"]["basemap"]
    assert basemap["tiles"] == ["/f/tiles/{z}/{x}/{y}.mvt"]
    assert basemap["bounds"] == [-0.51, 51.28, 0.33, 51.7]


def test_kind_only_search_accepts_both_chip_and_literal_kind(search_db) -> None:
    from my_maps import places

    near = (51.5245, -0.0716)
    chip_hits = places.search("", limit=5, near=near, kind="coffee", db=search_db)
    literal_hits = places.search("", limit=5, near=near, kind="cafe", db=search_db)
    assert [hit["name"] for hit in chip_hits] == ["HOKO Cafe"]
    assert [hit["name"] for hit in literal_hits] == ["HOKO Cafe"]
