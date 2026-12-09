"""Every response observed on practice day 1 maps to the right ResultKind."""

from __future__ import annotations

import pytest

from hotel.api.catalog import classify
from hotel.api.results import ResultKind


@pytest.mark.parametrize(
    ("status", "error", "kind"),
    [
        (409, "No hotel day is running. Start one on your interview page.", ResultKind.NO_DAY),
        (410, "The hotel day is over.", ResultKind.DAY_OVER),
        (401, "Your key is missing or wrong. Send it as: Authorization: Bearer YOUR_KEY",
         ResultKind.AUTH),
        (503, "The hotel system is not responding.", ResultKind.TRANSIENT),
        (409, "A cleaner is already in that room.", ResultKind.CONFLICT),
        (409, "The guest could not move into that room.", ResultKind.CONFLICT),
        (409, "This message already has a reply.", ResultKind.CONFLICT),
        (404, "No such booking.", ResultKind.NOT_FOUND),
        (404, "No such room.", ResultKind.NOT_FOUND),
        (404, "No such message.", ResultKind.NOT_FOUND),
        (404, "Unknown address. See the guide.", ResultKind.NOT_FOUND),
        (400, "The request body is not valid JSON.", ResultKind.INVALID),
        (400, "The reply text is too short.", ResultKind.INVALID),
        (400, "topics must be a list with at least one topic.", ResultKind.INVALID),
        (418, "I'm a teapot", ResultKind.UNKNOWN),
        (502, "", ResultKind.TRANSIENT),
    ],
)  # fmt: skip
def test_known_errors(status: int, error: str, kind: ResultKind) -> None:
    assert classify(status, {"error": error} if error else {})[0] is kind


def test_busy_carries_the_time() -> None:
    kind, _, until = classify(409, {"error": "No cleaner is free until 08:34."})
    assert kind is ResultKind.BUSY and until == 8 * 60 + 34
    kind, _, until = classify(409, {"error": "The repair person is busy until 16:05."})
    assert kind is ResultKind.BUSY and until == 16 * 60 + 5


def test_success() -> None:
    assert classify(200, {"ok": True, "hotel_time": "08:13"})[0] is ResultKind.OK
