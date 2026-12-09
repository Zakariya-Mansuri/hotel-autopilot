"""Typed API results: every raw HTTP response becomes one ApiResult with a ResultKind.

The rest of the program reasons about kinds (OK, BUSY, TRANSIENT...), never about raw HTTP.
See docs/03-response-clusters.md for every observed response behind these kinds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ResultKind(StrEnum):
    """What a response means for the program."""

    OK = "ok"  #: worked
    BUSY = "busy"  #: 409 with a time: the cleaner / repair person is free at busy_until
    CONFLICT = "conflict"  #: 409 without a time: not possible in the current state
    NOT_FOUND = "not_found"  #: 404: unknown id or address (our bug)
    INVALID = "invalid"  #: 400: malformed request, nothing changed
    TRANSIENT = "transient"  #: 503, timeout or connection error: try again
    NO_DAY = "no_day"  #: 409: no hotel day is running yet
    DAY_OVER = "day_over"  #: 410: the hotel day has ended
    AUTH = "auth"  #: 401: key missing or wrong
    UNKNOWN = "unknown"  #: anything not in the catalog: log loudly, do not retry


@dataclass(frozen=True)
class ApiResult:
    """One classified API response."""

    kind: ResultKind  #: what the response means
    status: int | None  #: HTTP status, None for transport failures
    body: dict[str, Any] = field(default_factory=dict)  #: parsed JSON body ({} if none)
    message: str = ""  #: the "error" sentence, or the transport error text
    busy_until: int | None = None  #: for BUSY: hotel minute the resource is free again
    latency_ms: int = 0  #: how long the call took

    @property
    def ok(self) -> bool:
        """True when the call worked."""
        return self.kind is ResultKind.OK

    @property
    def hotel_time(self) -> str | None:
        """The hotel_time carried by the body, if any."""
        value = self.body.get("hotel_time")
        return value if isinstance(value, str) else None
