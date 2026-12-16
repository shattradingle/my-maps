"""End-to-end fictional demo checks."""
from __future__ import annotations

import json
from pathlib import Path

from my_maps import config, demo


def test_demo_builds_fictional_summary_and_fog(tmp_path):
    summary = demo.build_summary(tmp_path)
    assert summary["town"].startswith("Alderwick")
    assert summary["counts"] == {
        "pins": 4,
        "fresh_pins": 3,
        "sure_pins": 3,
        "spots": 2,
        "walk_points": 60,
    }
    assert Path(summary["fog_png"]).is_file()
    assert summary["fog_bytes"] > 500
    assert json.dumps(summary).find("london") == -1
    assert json.dumps(summary).find("instagram") == -1


def test_demo_cli_text_and_json(tmp_path, capsys):
    assert demo.main(["--data-dir", str(tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["pins"] == 4
    assert demo.main(["--data-dir", str(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "fictional" in text.lower()
    assert "Alderwick" in text
    assert "fog png" in text
    assert "no microphone" not in text


def test_demo_data_stays_under_requested_directory(tmp_path, home):
    demo.main(["--data-dir", str(tmp_path / "demo-data")])
    files = {p.name for p in (tmp_path / "demo-data").iterdir()}
    assert {"mymaps.db", "pins.db", "fog.png"} <= files
    assert config.HOME.is_relative_to(tmp_path)
