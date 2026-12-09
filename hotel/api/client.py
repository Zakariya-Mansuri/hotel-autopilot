"""Async client for the hotel API: rate limiting, typed results, safe retries for reads.

Writes (assign, clean, repair, reply) are sent exactly once per call; the executor decides
whether and how to retry them, because retrying a write safely depends on the action.
"""

from __future__ import annotations

import asyncio
import json
import ssl
import time
from collections.abc import Callable
from typing import Any

import certifi
import httpx

from hotel.api.catalog import classify
from hotel.api.results import ApiResult, ResultKind
from hotel.domain.clock import HotelClock
from hotel.settings import Settings

READ_RETRIES: int = 4  #: attempts for a GET that keeps returning TRANSIENT
READ_BACKOFF_SECONDS: float = 0.4  #: first wait between GET retries (doubles each time)

ResponseHook = Callable[[str, str, dict[str, Any] | None, ApiResult], None]
"""Called after every request with (method, path, request body, result): used for logging."""


def ssl_context() -> ssl.SSLContext:
    """Return a TLS context using certifi's CA bundle.

    The Windows certificate store on the development machine holds an expired root that breaks
    the server's Let's Encrypt chain, so the system store cannot be trusted here.
    """
    return ssl.create_default_context(cafile=certifi.where())


class RateLimiter:
    """Spaces out requests so that at most `per_second` start in any second."""

    def __init__(self, per_second: float) -> None:
        """Create a limiter allowing `per_second` request starts per second."""
        self._gap = 1.0 / per_second  # minimum seconds between two request starts
        self._next_slot = 0.0  # monotonic time the next request may start
        self._lock = asyncio.Lock()  # serialises slot booking

    async def wait(self) -> None:
        """Wait until the caller may start a request."""
        async with self._lock:
            now = time.monotonic()  # current real time
            start = max(now, self._next_slot)  # our booked start time
            self._next_slot = start + self._gap
        if start > now:
            await asyncio.sleep(start - now)


class HotelApi:
    """Typed access to every hotel API endpoint."""

    def __init__(
        self,
        settings: Settings,
        clock: HotelClock,
        on_response: ResponseHook | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the client.

        Args:
            settings: base URL, key, limits and timeout.
            clock: updated with hotel_time from every response.
            on_response: optional hook called after every request (logging).
            transport: optional httpx transport, for tests.
        """
        self._clock = clock  # shared hotel clock
        self._on_response = on_response  # logging hook
        self._limiter = RateLimiter(settings.requests_per_second)  # global request pacing
        self._in_flight = asyncio.Semaphore(settings.max_in_flight)  # concurrent request cap
        self._http = httpx.AsyncClient(  # one connection pool for the whole run
            base_url=settings.hotel_base_url,
            headers={"Authorization": f"Bearer {settings.hotel_key}"},
            timeout=settings.http_timeout,
            verify=ssl_context(),
            transport=transport,
        )

    async def close(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    # ------------------------------------------------------------------ core
    async def request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> ApiResult:
        """Send one request and classify the response. Never raises for HTTP or network errors.

        Args:
            method: "GET" or "POST".
            path: endpoint path with query, e.g. "/events?after=12".
            body: JSON body for POST.
        """
        await self._limiter.wait()
        async with self._in_flight:
            started = time.monotonic()  # for latency
            try:
                response = await self._http.request(method, path, json=body)
            except httpx.HTTPError as exc:  # timeout, reset, DNS...
                result = ApiResult(
                    kind=ResultKind.TRANSIENT,
                    status=None,
                    message=f"{type(exc).__name__}: {exc}",
                    latency_ms=int((time.monotonic() - started) * 1000),
                )
                self._notify(method, path, body, result)
                return result
        latency_ms = int((time.monotonic() - started) * 1000)  # request duration
        try:
            parsed = response.json() if response.content else {}  # JSON body
        except json.JSONDecodeError:
            parsed = {"error": response.text[:200]}
        payload: dict[str, Any] = parsed if isinstance(parsed, dict) else {"items": parsed}
        kind, message, busy_until = classify(response.status_code, payload)
        result = ApiResult(kind, response.status_code, payload, message, busy_until, latency_ms)
        if result.hotel_time:
            self._clock.observe(result.hotel_time)
        self._notify(method, path, body, result)
        return result

    async def get(self, path: str) -> ApiResult:
        """GET with retries on TRANSIENT (safe: reads change nothing)."""
        delay = READ_BACKOFF_SECONDS  # current wait between attempts
        result = await self.request("GET", path)
        for _ in range(READ_RETRIES - 1):
            if result.kind is not ResultKind.TRANSIENT:
                break
            await asyncio.sleep(delay)
            delay *= 2
            result = await self.request("GET", path)
        return result

    def _notify(
        self, method: str, path: str, body: dict[str, Any] | None, result: ApiResult
    ) -> None:
        """Pass a finished request to the logging hook, if any."""
        if self._on_response is not None:
            self._on_response(method, path, body, result)

    # ------------------------------------------------------------------ reads
    async def status(self) -> ApiResult:
        """GET /status: {finished, ends_at, hotel_time}."""
        return await self.get("/status")

    async def rooms(self) -> ApiResult:
        """GET /rooms: {rooms: [...]} (live)."""
        return await self.get("/rooms")

    async def events(self, after: int) -> ApiResult:
        """GET /events?after=N: {events: [...], next} (cursor is the seq number)."""
        return await self.get(f"/events?after={after}")

    async def bookings_all_pages(self) -> tuple[ApiResult, list[dict[str, Any]]]:
        """Read every page of GET /bookings.

        Returns:
            (result of the first page, all bookings from every page). If any page fails,
            the failing result is returned with the bookings read so far.
        """
        first = await self.get("/bookings?page=1")  # also tells us the page count
        if not first.ok:
            return first, []
        bookings: list[dict[str, Any]] = list(first.body.get("bookings", []))
        pages = int(first.body.get("pages", 1))  # total pages in this report
        for page in range(2, pages + 1):
            result = await self.get(f"/bookings?page={page}")
            if not result.ok:
                return result, bookings
            bookings.extend(result.body.get("bookings", []))
        return first, bookings

    # ------------------------------------------------------------------ writes
    async def assign(self, booking_id: str, room: int) -> ApiResult:
        """POST /assign: give a booking a room (moves the guest if already staying)."""
        return await self.request("POST", "/assign", {"booking_id": booking_id, "room": room})

    async def clean(self, room: int) -> ApiResult:
        """POST /clean: send a cleaner (30 min). Returns ready_at on success."""
        return await self.request("POST", "/clean", {"room": room})

    async def repair(self, room: int) -> ApiResult:
        """POST /repair: send the repair person (45 min). Returns ready_at on success."""
        return await self.request("POST", "/repair", {"room": room})

    async def reply(
        self, message_id: str, text: str, topics: list[str], escalate: bool
    ) -> ApiResult:
        """POST /reply: answer a guest message (once only)."""
        body = {"message_id": message_id, "text": text, "topics": topics, "escalate": escalate}
        return await self.request("POST", "/reply", body)
