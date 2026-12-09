"""The decision log: one JSON line per decision, for debugging and for explaining the run.

Two files per run in logs/<run-id>/:
    decisions.jsonl  what the program decided and why (events, readings, actions, refusals)
    api.jsonl        every API request and its classified result
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from hotel.api.results import ApiResult
from hotel.domain.clock import HotelClock
from hotel.domain.timeparse import format_minutes

log = logging.getLogger("hotel")  #: console logger for the important lines

LOUD_KINDS: frozenset[str] = frozenset(
    {"sent", "failed", "notice", "reading", "alert", "day", "unplaced"}
)
"""Decision kinds also printed on the console (the rest only go to the file)."""


class DecisionLog:
    """Appends decisions and API calls to JSONL files."""

    def __init__(self, folder: Path, clock: HotelClock) -> None:
        """Create the run folder and open both files.

        Args:
            folder: parent folder for runs (e.g. logs/).
            clock: hotel clock, to stamp every line with hotel time.
        """
        self.run_dir = folder / datetime.now().strftime("%Y%m%d-%H%M%S")  #: this run's folder
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock  # for hotel timestamps
        self._decisions = (self.run_dir / "decisions.jsonl").open("a", encoding="utf-8")
        self._api = (self.run_dir / "api.jsonl").open("a", encoding="utf-8")

    def write(self, kind: str, message: str, **fields: Any) -> None:
        """Record one decision.

        Args:
            kind: category, e.g. "sent", "refused", "reading", "event", "alert".
            message: one human-readable line.
            **fields: structured details (must be JSON-serialisable or str()-able).
        """
        hotel = format_minutes(self._clock.now())  # hotel time of the decision
        line = {"at": datetime.now().isoformat(timespec="milliseconds"), "hotel": hotel,
                "kind": kind, "message": message, **fields}  # fmt: skip
        self._decisions.write(json.dumps(line, default=str, ensure_ascii=False) + "\n")
        self._decisions.flush()
        if kind in LOUD_KINDS:
            log.info("%s %-8s %s", hotel, kind, message)

    def api_call(
        self, method: str, path: str, body: dict[str, Any] | None, result: ApiResult
    ) -> None:
        """Record one API call (used as the HotelApi response hook)."""
        line = {
            "at": datetime.now().isoformat(timespec="milliseconds"),
            "method": method, "path": path, "body": body,
            "status": result.status, "kind": result.kind.value, "ms": result.latency_ms,
            "message": result.message, "response": result.body,
        }  # fmt: skip
        self._api.write(json.dumps(line, default=str, ensure_ascii=False) + "\n")
        self._api.flush()

    def close(self) -> None:
        """Close both files."""
        self._decisions.close()
        self._api.close()
