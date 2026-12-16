"""Paths and thresholds for the fictional-map edition. No machine-specific paths."""
from __future__ import annotations

import os
from pathlib import Path

HOME = Path(os.environ.get("MYMAPS_HOME", "mymaps-data")).resolve()
DB_PATH = HOME / "mymaps.db"
PIN_STORE = HOME / "pins.db"
FOG_PATH = HOME / "fog.png"

#: synthetic dataset bounds (fictional town "Alderwick"; no real basemap)
BBOX = (0.010, 0.010, 0.090, 0.090)

#: pins older than this many days are stale and fade out
FRESH_DAYS = 45

#: a pin at or above this confidence is drawn as sure, below as a guess
CONF_SURE = 0.6
