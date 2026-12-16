# My Maps

Keep spots, notes and GPX walks in a local SQLite database. The browser shows your walks, heatmap and explored areas. A separate server runs shared rooms with their own database.

## Start on Linux

Use Python 3.13 from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install pillow pytest
python -m my_maps.cli spot 51.5074 -0.1278 "London"
python -m my_maps.cli state
python -m my_maps.cli serve
```

Open `http://127.0.0.1:8840/?k=YOUR_TOKEN` locally. Replace YOUR_TOKEN with the contents of `~/.local/share/my-maps/token`. Keep this link private. Set MYMAPS_HOME before running any commands to change the data directory.

## Add a basemap and search

The street layer needs [go-pmtiles](https://github.com/protomaps/go-pmtiles) on PATH and a London OpenStreetMap vector archive using the Protomaps layer schema. Save the archive as `tiles/london15.pmtiles` under the data directory or set MYMAPS_TILES to its parent directory. Check it with `python -m my_maps.cli tiles`. For a small map with fictional data and no downloads see [the offline demo](offline/README.md).

To index addresses and places locally, install osmium with pip and run `python scripts/build_search_index.py London.osm.pbf` with an OSM extract. Import a walk with `python -m my_maps.cli import-gpx walk.gpx`.

## Other clients and tests

Start the separate rooms service with `python -m my_maps.friends_cli serve` on loopback port 8845. Run `python -m my_maps.friends_cli --help` for room management. To use the desktop window, start the personal server first, then run `cd studio && npm ci && npm start`.

Run `python -m pytest -q tests` from the root with Node.js installed. Private databases, native app installers and map archives are external inputs. Optional data paths are listed in [config.py](my_maps/config.py). Third-party browser libraries and fonts have their own licenses in web/vendor.
