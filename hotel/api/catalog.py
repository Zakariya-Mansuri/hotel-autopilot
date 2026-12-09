"""The catalog of known API responses: maps (status, error sentence) to a ResultKind.

Built from practice day 1 (docs/03-response-clusters.md). Any response that matches nothing
here is UNKNOWN, which the executor reports loudly instead of guessing.
"""

from __future__ import annotations

import re
from typing import Any

from hotel.api.results import ResultKind
from hotel.domain.timeparse import parse_optional

_UNTIL_RE = re.compile(r"until (\d{1,2}:\d{2})")
"""Extracts the time from "No cleaner is free until 08:34." and "busy until 16:05."."""

KNOWN_ERRORS: dict[tuple[int, str], ResultKind] = {
    (409, "No hotel day is running"): ResultKind.NO_DAY,
    (410, "The hotel day is over"): ResultKind.DAY_OVER,
    (401, "Your key is missing or wrong"): ResultKind.AUTH,
    (503, "The hotel system is not responding"): ResultKind.TRANSIENT,
    (409, "No cleaner is free until"): ResultKind.BUSY,
    (409, "The repair person is busy until"): ResultKind.BUSY,
    (409, "A cleaner is already in that room"): ResultKind.CONFLICT,
    (409, "The guest could not move into that room"): ResultKind.CONFLICT,
    (409, "This message already has a reply"): ResultKind.CONFLICT,
    (404, "No such booking"): ResultKind.NOT_FOUND,
    (404, "No such room"): ResultKind.NOT_FOUND,
    (404, "No such message"): ResultKind.NOT_FOUND,
    (404, "Unknown address"): ResultKind.NOT_FOUND,
    (400, "The request body is not valid JSON"): ResultKind.INVALID,
    (400, "The reply text is too short"): ResultKind.INVALID,
    (400, "topics must be a list"): ResultKind.INVALID,
}
"""(HTTP status, start of the error sentence) -> kind. Order does not matter: prefixes differ."""

# Error sentences the executor reacts to specifically (kept here so the wording lives in one place)
CLEANER_ALREADY_IN_ROOM: str = "A cleaner is already in that room"  #: our earlier clean landed
ALREADY_REPLIED: str = "This message already has a reply"  #: our earlier reply landed
COULD_NOT_MOVE: str = "The guest could not move into that room"  #: move into a dirty room


def classify(status: int, body: dict[str, Any]) -> tuple[ResultKind, str, int | None]:
    """Classify a response.

    Args:
        status: HTTP status code.
        body: parsed JSON body ({} if there was none).

    Returns:
        (kind, error message or "", busy_until minute or None).
    """
    message = str(body.get("error", ""))  # the server's error sentence, if any
    if 200 <= status < 300 and not message:
        return ResultKind.OK, "", None
    for (known_status, prefix), kind in KNOWN_ERRORS.items():
        if status == known_status and message.startswith(prefix):
            busy_until = None  # only BUSY responses carry a time
            if kind is ResultKind.BUSY:
                match = _UNTIL_RE.search(message)
                busy_until = parse_optional(match.group(1)) if match else None
            return kind, message, busy_until
    if status in (502, 503, 504):
        return ResultKind.TRANSIENT, message, None  # same meaning, different wording
    return ResultKind.UNKNOWN, message or f"HTTP {status}", None
