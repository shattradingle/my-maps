"""One way to read a stored timestamp.

Every stamp this app keeps is UTC. `time.mktime` reads a naive stamp as local
time, so for the length of British Summer Time every age and sync revision came
out an hour off. Parsing with an explicit UTC zone removes that class of bug.
"""

from __future__ import annotations

from datetime import UTC, datetime


def epoch(stamp: str | None) -> float | None:
    """Seconds since 1970 for an ISO-8601 stamp, or None if it is not one."""
    if not stamp:
        return None
    text = stamp.strip()
    if len(text) < 10:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
