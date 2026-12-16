"""Parse common OSM opening_hours strings into live London open/closed state.

Pure Python, zero external dependencies. Handles 24/7, day ranges (Mo-Fr, Sa-Su),
comma lists (Mo,We,Fr), overnight spans (18:00-02:00), and "off" rules. Unparseable
strings fail honestly (open_now=None) instead of guessing.
"""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

__all__ = ["evaluate_hours"]

LONDON = ZoneInfo("Europe/London")
DAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
DAY_INDEX = {d.lower(): i for i, d in enumerate(DAYS)}
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")
DAY_SPAN_RE = re.compile(r"\b(Mo|Tu|We|Th|Fr|Sa|Su)(?:\s*-\s*(Mo|Tu|We|Th|Fr|Sa|Su))?\b", re.I)


def _expand_days(head: str) -> set[int]:
    if not head.strip():
        return set(range(7))
    out: set[int] = set()
    for a, b in DAY_SPAN_RE.findall(head):
        ia = DAY_INDEX[a.lower()]
        if not b:
            out.add(ia)
            continue
        ib = DAY_INDEX[b.lower()]
        cur = ia
        for _ in range(7):
            out.add(cur)
            if cur == ib:
                break
            cur = (cur + 1) % 7
    return out


def _mins(h: str, m: str) -> int:
    hi, mi = int(h), int(m)
    if hi == 24 and mi == 0:
        return 1440
    if not (0 <= hi <= 23 and 0 <= mi <= 59):
        return -1
    return hi * 60 + mi


def _fmt_min(minutes: int) -> str:
    m = minutes % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def _parse_rules(raw: str) -> list[tuple[set[int], list[tuple[int, int]], bool]]:
    rules: list[tuple[set[int], list[tuple[int, int]], bool]] = []
    for chunk in raw.split(";"):
        part = chunk.strip()
        if not part:
            continue
        low = part.lower()
        if re.search(r"\b(?:off|closed)\b", low):
            days = _expand_days(part)
            if days:
                rules.append((days, [], True))
            continue
        spans: list[tuple[int, int]] = []
        first_time = None
        for m in TIME_RE.finditer(part):
            if first_time is None:
                first_time = m.start()
            s = _mins(m.group(1), m.group(2))
            e = _mins(m.group(3), m.group(4))
            if s >= 0 and e >= 0:
                if e == 0:
                    e = 1440
                spans.append((s, e))
        if not spans:
            continue
        head = part[:first_time].strip() if first_time is not None else ""
        days = _expand_days(head)
        if days:
            rules.append((days, spans, False))
    return rules


def evaluate_hours(raw: str | None, now: datetime | None = None) -> dict:
    """Return {open_now, status_label, today_hours} for an OSM opening_hours string."""
    text = (raw or "").strip()
    if not text:
        return {"open_now": None, "status_label": "", "today_hours": ""}
    if text.lower().replace(" ", "") == "24/7":
        return {"open_now": True, "status_label": "Open 24 hours", "today_hours": "Open 24 hours"}

    rules = _parse_rules(text)
    if not rules:
        return {"open_now": None, "status_label": "", "today_hours": text[:80]}

    dt = (now or datetime.now(LONDON)).astimezone(LONDON)
    dow = dt.weekday()
    prev_dow = (dow - 1) % 7
    minute = dt.hour * 60 + dt.minute

    today_spans: list[tuple[int, int]] = []
    yesterday_overnight: list[tuple[int, int]] = []
    closed_today = False

    for days, spans, is_off in rules:
        if dow in days:
            if is_off:
                closed_today = True
                today_spans = []
            else:
                closed_today = False
                today_spans = spans
        if prev_dow in days:
            yesterday_overnight = [] if is_off else [(s, e) for s, e in spans if e < s]

    today_str = (
        "Closed today"
        if closed_today
        else ", ".join(f"{_fmt_min(s)}–{_fmt_min(e)}" for s, e in today_spans)
    )

    for _, end in yesterday_overnight:
        if minute < end:
            return {
                "open_now": True,
                "status_label": f"Open now · closes {_fmt_min(end)}",
                "today_hours": today_str or f"Closes {_fmt_min(end)}",
            }

    for start, end in today_spans:
        if end > start and start <= minute < end:
            return {
                "open_now": True,
                "status_label": f"Open now · closes {_fmt_min(end)}",
                "today_hours": today_str,
            }
        if end < start and minute >= start:
            return {
                "open_now": True,
                "status_label": f"Open now · closes {_fmt_min(end)}",
                "today_hours": today_str,
            }

    upcoming = sorted(s for s, _ in today_spans if s > minute)
    if upcoming:
        return {
            "open_now": False,
            "status_label": f"Closed · opens {_fmt_min(upcoming[0])}",
            "today_hours": today_str,
        }
    return {
        "open_now": False,
        "status_label": "Closed now",
        "today_hours": today_str,
    }
