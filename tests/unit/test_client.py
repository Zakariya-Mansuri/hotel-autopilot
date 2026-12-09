"""HotelApi: typed results, read retries, single-shot writes, clock updates."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx

from hotel.api.client import HotelApi
from hotel.api.results import ResultKind
from hotel.domain.clock import HotelClock
from hotel.settings import Settings

BASE = "https://hotel.test/api/hotel/v1"  #: fake base URL


def make_api(clock: HotelClock | None = None) -> HotelApi:
    """An API client pointed at the fake base URL, with no rate-limit delay worth noticing."""
    settings = Settings(BASE, "key", "", "", "fast", "big", 1000.0, 4, 2.0, Path("logs"))
    return HotelApi(settings, clock or HotelClock())


@respx.mock
async def test_get_retries_transient_then_succeeds() -> None:
    route = respx.get(f"{BASE}/rooms").mock(
        side_effect=[
            httpx.Response(503, json={"error": "The hotel system is not responding."}),
            httpx.Response(200, json={"rooms": [], "hotel_time": "08:00"}),
        ]
    )
    api = make_api()
    result = await api.rooms()
    await api.close()
    assert result.ok and route.call_count == 2


@respx.mock
async def test_post_is_sent_once_even_on_503() -> None:
    route = respx.post(f"{BASE}/reply").mock(
        return_value=httpx.Response(503, json={"error": "The hotel system is not responding."})
    )
    api = make_api()
    result = await api.reply("M1", "Thank you for your message.", ["question"], False)
    await api.close()
    assert result.kind is ResultKind.TRANSIENT and route.call_count == 1


@respx.mock
async def test_busy_and_clock() -> None:
    respx.post(f"{BASE}/clean").mock(
        return_value=httpx.Response(
            409, json={"error": "No cleaner is free until 08:34.", "hotel_time": "08:10"}
        )
    )
    clock = HotelClock()
    api = make_api(clock)
    result = await api.clean(101)
    await api.close()
    assert result.kind is ResultKind.BUSY and result.busy_until == 8 * 60 + 34
    assert clock.started and 8 * 60 + 10 <= clock.now() < 8 * 60 + 11


@respx.mock
async def test_network_error_is_transient_not_exception() -> None:
    respx.get(f"{BASE}/status").mock(side_effect=httpx.ConnectTimeout("slow"))
    api = make_api()
    result = await api.request("GET", "/status")
    await api.close()
    assert result.kind is ResultKind.TRANSIENT and result.status is None


@respx.mock
async def test_bookings_reads_every_page() -> None:
    for page, ids in ((1, ["B1", "B2"]), (2, ["B3"])):
        respx.get(f"{BASE}/bookings", params={"page": str(page)}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "report_time": "06:00",
                    "page": page,
                    "pages": 2,
                    "bookings": [{"booking_id": i} for i in ids],
                    "hotel_time": "06:30",
                },
            )  # fmt: skip
        )
    api = make_api()
    first, bookings = await api.bookings_all_pages()
    await api.close()
    assert first.ok and [b["booking_id"] for b in bookings] == ["B1", "B2", "B3"]
