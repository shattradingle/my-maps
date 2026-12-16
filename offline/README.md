# my-maps (fictional map demo)

A small local map app: a read-only pin feed, personal spots/notes, imported
walks, a heatmap, and a fog-of-war overlay rendered as a PNG. This edition uses
**only invented data** — fictional town "Alderwick", fictional people, places
and coordinates around `(0.03, 0.03)`. It does **not** include any real map
tiles, basemap archive, real people store, or real location history.

## Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
my-maps-demo                     # seed ./mymaps-data, print summary + fog.png
python -m my_maps.demo --json
python -m my_maps.demo --serve   # local UI at http://127.0.0.1:8840
python -m pytest -q
```

The demo seeds four placed fictional pins (three fresh, one stale; three sure,
one guess), two spots and a 60-point walk, then writes a blurred fog PNG:

```text
counts   : 4 pins (3 fresh, 3 sure), 2 spots, 60 walk points
pin      : alder @ Alderwick Green (fresh, sure)
pin      : cedar @ Foglight Park (fresh, guess)
pin      : alder @ Larkspur Market (stale, sure)
spot     : Alderwick bench
fog png  : .../fog.png (17371 bytes)
```

Open `--serve` to see the canvas UI: grid (no tiles), walk line, spots as
diamonds, sure pins filled / guesses hollow, fresh pins green, stale grey, fog
overlay, filter buttons (`all`, `last 30d`, `sure only`), and an add-spot form.

## Design choices

- **No coordinate, no pin.** The read-only pin reader (`pins.py`) drops rows
  without finite lat/lon and never crashes if the store is missing.
- **Staleness is a display filter, not deletion.** Pins older than 45 days fade
  (`fresh=false`); `sure` uses a 0.6 confidence threshold.
- **Read-only source store:** the fixture pins database is opened with SQLite
  `mode=ro`; user spots/notes/walks live in a separate writable database.
- **Fog as a raster:** a transparent PNG with blurred circular holes around walk
  points avoids thousands of polygon vertices while staying deterministic.
- **Stdlib server + canvas UI:** no framework, no MapLibre, no external tiles or
  font/glyph assets; the web page is plain HTML/CSS/JS and all labels use
  `textContent` (no `innerHTML`).

## Failures and limitations

- **Fictional only:** there is no real basemap, geocoding, routing, transit,
  place hours, sync, phone APK, or friend-room feature in this edition. The
  original working app's extra integrations were intentionally excluded.
- **Local loopback demo, no authentication:** the server binds `127.0.0.1` by
  default and has no token gate; do not expose it to a network as-is.
- **Canvas projection is linear in lat/lon** for the small fictional box while
  the fog PNG uses Web Mercator; at toy-town scale the difference is sub-pixel,
  but this is not a general-purpose map renderer.
- **Fog rebuilds per request** (no viewport cache) and the pin walk uses a
  seeded RNG, so the demo file is deterministic but not a real GPS trace.
- **Flat-file scale:** SQLite WAL, simple dedupe keys, no concurrent writer
  coordination beyond a lock in the HTTP handler.

## Tests

`python -m pytest -q` runs 37 tests offline (~4 s): spot/walk round trips and
soft delete, coordinate validation, pin placement/confidence/freshness/heat/
people rollup, missing store handling, fog alpha holes, real-socket server
endpoints (state/pins/spots/delete/fog/static traversal), and demo CLI output.
The server tests bind `127.0.0.1:0`.

## Human vs AI contribution

- **Human (original author):** map app concept, privacy stance (read-only
  third-party store, no-coordinate-no-pin rule, stale fading), fog raster idea,
  and the original prototype modules/server/UI.
- **AI-assisted:** refactoring into a standalone fictional-data edition, clean
  config/server/UI rewrite, synthetic dataset, tests, and documentation. The
  AI-written code was executed and tested here; no independent human review of
  this edition is claimed.

## License

MIT — see `LICENSE`. Dependency: Pillow (HPND) and pytest (MIT, dev only).
