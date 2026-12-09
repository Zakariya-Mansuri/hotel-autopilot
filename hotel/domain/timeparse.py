"""Parse and format hotel times.

The API mixes formats in the same report: "14:20" (24 h) and "2:20pm" (12 h).
Inside the program every time is an int: minutes since midnight of the hotel day.
"""

from __future__ import annotations

import re

_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*([ap]\.?m\.?)?\s*$", re.IGNORECASE)
"""hours, minutes and an optional am/pm suffix ("2:20pm", "14:20", "9:05 a.m.")."""


def parse_hotel_time(text: str) -> int:
    """Convert "14:20" or "2:20pm" to minutes since midnight (860).

    Args:
        text: time as the API writes it.

    Returns:
        Minutes since midnight.

    Raises:
        ValueError: the text is not a recognisable time.
    """
    match = _TIME_RE.match(text)
    if match is None:
        raise ValueError(f"not a hotel time: {text!r}")
    hours = int(match.group(1))  # clock hours as written
    minutes = int(match.group(2))  # clock minutes as written
    suffix = (match.group(3) or "").lower().replace(".", "")  # "am", "pm" or ""
    if minutes > 59 or hours > 23 or (suffix and not 1 <= hours <= 12):
        raise ValueError(f"not a hotel time: {text!r}")
    if suffix == "pm" and hours != 12:
        hours += 12  # 2pm -> 14
    elif suffix == "am" and hours == 12:
        hours = 0  # 12am -> midnight
    return hours * 60 + minutes


def parse_optional(text: str | None) -> int | None:
    """Like parse_hotel_time, but returns None for a missing or unreadable value."""
    if not text:
        return None
    try:
        return parse_hotel_time(text)
    except ValueError:
        return None


def format_minutes(minutes: float) -> str:
    """Format minutes since midnight as "HH:MM" (860 -> "14:20")."""
    whole = int(minutes)  # drop fractions of a minute
    return f"{whole // 60:02d}:{whole % 60:02d}"
