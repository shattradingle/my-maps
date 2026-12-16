"""The canonical motion vocabulary every friend client's word collapses onto."""

from __future__ import annotations

__all__ = ["MOTIONS", "clean_motion"]

MOTIONS = ("still", "walk", "run", "bike", "drive", "transit", "")

_MOTION_WORDS = {
    "still": "still",
    "stationary": "still",
    "idle": "still",
    "walk": "walk",
    "walking": "walk",
    "run": "run",
    "running": "run",
    "jog": "run",
    "jogging": "run",
    "bike": "bike",
    "biking": "bike",
    "cycle": "bike",
    "cycling": "bike",
    "drive": "drive",
    "driving": "drive",
    "car": "drive",
    "transit": "transit",
    "bus": "transit",
    "train": "transit",
    "tube": "transit",
    "public_transport": "transit",
}


def clean_motion(value) -> str:
    """Any client motion word collapses onto the six the map understands."""
    if value is None:
        return ""
    return _MOTION_WORDS.get(" ".join(str(value).split()).lower(), "")
