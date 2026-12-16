"""The studio is part of the product: its style and script wiring get checked too."""

import json
import re
from pathlib import Path

from my_maps import fog

WEB = Path(__file__).resolve().parent.parent / "web"


def test_style_labels_the_city_and_the_streets():
    style = json.loads((WEB / "style.json").read_text())
    layers = {layer["id"]: layer for layer in style["layers"]}
    for layer_id, kind in (
        ("places-city-label", "city"),
        ("places-town-label", "town"),
        ("places-village-label", "village"),
    ):
        layer = layers[layer_id]
        assert kind in json.dumps(layer["filter"])
        assert 6 <= layer["minzoom"] <= 12
    assert layers["road-labels-major"]["minzoom"] == 14
    assert layers["buildings"]["minzoom"] == 14.5
    assert "station" in json.dumps(layers["station-label"]["filter"])
    assert "park" in json.dumps(layers["park-label"]["filter"])


def test_index_loads_every_local_script_it_names():
    html = (WEB / "index.html").read_text()
    scripts = re.findall(r'<script src="(/[^"]+)"', html)
    assert scripts, "the studio shell names no scripts"
    for src in scripts:
        assert (WEB / src.lstrip("/")).is_file(), src


def test_every_studio_file_stays_readable():
    for name in ("index.html", "studio.css", "net.js", "studio.js", "cards.js",
                 "route.js", "fog.js", "search.js", "style.json"):
        lines = (WEB / name).read_text().count("\n") + 1
        assert lines <= 350, f"{name} is {lines} lines"


def test_fog_aligns_in_web_mercator_not_a_linear_stretch():
    bbox = (-10.0, 0.0, 10.0, 60.0)
    x, y = fog._xy(30.0, 0.0, bbox, 100, 100)
    assert x == 50
    # Mercator pushes 30°N well below the middle of a 0–60° image (58.3%);
    # a linear stretch would put it at exactly 50%.
    assert 57 < y < 60
    assert fog._xy(60.0, 0.0, bbox, 100, 100)[1] == 0
    assert fog._xy(0.0, 0.0, bbox, 100, 100)[1] == 100
