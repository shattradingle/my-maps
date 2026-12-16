"""Where everything lives. One place, so nothing hard-codes a path twice."""

from __future__ import annotations

import os
from pathlib import Path

HOME = Path(os.environ.get("MYMAPS_HOME", Path.home() / ".local/share/my-maps"))

#: my own map data: spots I drop, notes, walks
DB_PATH = HOME / "mymaps.db"
TOKEN_PATH = HOME / "token"

#: the basemap archive made from OpenStreetMap by go-pmtiles
TILES_DIR = Path(os.environ.get("MYMAPS_TILES", HOME / "tiles"))
TILES_NAME = "london15.pmtiles"

#: someone else's store, read-only. never written by this app
INSTA_STORE = Path(
    os.environ.get("MYMAPS_INSTA_STORE", str(HOME / "insta_map/store.db"))
)
INSTA_THUMBS = Path(
    os.environ.get("MYMAPS_INSTA_THUMBS", str(HOME / "insta_map/thumbs"))
)

#: story_radar's live outputs, read-only: the ledger, watchlist, hotspot alerts
STORY_DIR = Path(
    os.environ.get("MYMAPS_STORY_DIR", str(HOME / "story_radar"))
)

#: the research dossiers. a matching handle gets its first paragraph excerpted
VAULT_DOSSIERS = Path(
    os.environ.get(
        "MYMAPS_DOSSIERS",
        str(HOME / "dossiers"),
    )
)

#: zero_loc's phone GPS history, read-only. empty until the phone app is installed
LOC_STORE = Path(os.environ.get("MYMAPS_LOC_STORE", HOME / "loc.db"))

#: pins older than this many days are "stale" and fade out
FRESH_DAYS = 45

#: the staged release build the app downloads to update itself
DEFAULT_APK = HOME / "mymaps-release.apk"


def apk_path() -> Path:
    """Re-read the env var on every call so a test can retarget one file."""
    override = os.environ.get("MYMAPS_APK")
    return Path(override) if override else DEFAULT_APK


#: what counts as a confident pin. below it, the pin is drawn as a guess
CONF_SURE = 0.6
