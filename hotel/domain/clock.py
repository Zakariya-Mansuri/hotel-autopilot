"""The hotel clock: estimates the current hotel time between API responses.

Every API response carries hotel_time ("HH:MM"). The clock records (hotel minute, real moment)
pairs and learns how many real seconds one hotel minute takes (about 0.75 s in a 12-minute
practice day, 3.75 s in the 60-minute final run). now() then interpolates.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from hotel.domain.rules import DAY_END, DAY_START
from hotel.domain.timeparse import parse_hotel_time

DEFAULT_SECONDS_PER_MINUTE: float = 0.75  #: initial guess (practice speed) until measured


class HotelClock:
    """Tracks hotel time from observed hotel_time values.

    Attributes:
        seconds_per_minute: learned real seconds per hotel minute.
    """

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        """Create a clock.

        Args:
            monotonic: source of real time in seconds; injectable for tests.
        """
        self._monotonic = monotonic  # real-time source
        self._anchor_minute: float | None = None  # hotel minute at the latest observation
        self._anchor_real: float = 0.0  # real time at the latest observation
        self._first: tuple[float, float] | None = None  # (real, minute) of the first observation
        self.seconds_per_minute: float = DEFAULT_SECONDS_PER_MINUTE

    @property
    def started(self) -> bool:
        """True once at least one hotel_time has been observed."""
        return self._anchor_minute is not None

    def observe(self, hotel_time: str) -> None:
        """Record a hotel_time from an API response and refine the speed estimate.

        Args:
            hotel_time: "HH:MM" from any response body.
        """
        try:
            minute = float(parse_hotel_time(hotel_time))  # observed hotel minute
        except ValueError:
            return
        real = self._monotonic()  # when we saw it
        if self._first is None:
            self._first = (real, minute)
        else:
            elapsed_real = real - self._first[0]  # real seconds since the first observation
            elapsed_hotel = minute - self._first[1]  # hotel minutes since the first observation
            if elapsed_hotel >= 5 and elapsed_real > 0:  # enough data for a stable estimate
                self.seconds_per_minute = elapsed_real / elapsed_hotel
        # "07:42" means the true time is in [07:42, 07:43): keep the estimate inside that range
        if self._anchor_minute is None:
            self._set_anchor(minute, real)
            return
        estimate = self.now()  # where the clock thinks it is
        if estimate < minute:
            self._set_anchor(minute, real)  # we were behind: jump forward
        elif estimate > minute + 1:
            self._set_anchor(minute + 1, real)  # we ran ahead: pull back to the upper bound

    def _set_anchor(self, minute: float, real: float) -> None:
        """Pin the clock: hotel minute `minute` happened at real time `real`."""
        self._anchor_minute = minute
        self._anchor_real = real

    def now(self) -> float:
        """Return the estimated current hotel time in minutes since midnight."""
        if self._anchor_minute is None:
            return float(DAY_START)
        elapsed = (self._monotonic() - self._anchor_real) / self.seconds_per_minute
        return min(self._anchor_minute + elapsed, float(DAY_END))

    def real_seconds(self, hotel_minutes: float) -> float:
        """Convert a hotel duration to real seconds (for timeouts and sleeps)."""
        return hotel_minutes * self.seconds_per_minute
