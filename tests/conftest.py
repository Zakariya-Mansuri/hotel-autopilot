"""Shared test helpers: build small hotel states without the API."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hotel.cognition.schemas import RoomNeeds
from hotel.domain.rules import RoomType
from hotel.state.models import Booking, BookingStatus
from hotel.state.store import HotelState

FIXTURES = Path(__file__).parent / "fixtures"  #: recorded API data from practice day 1


def load_fixture(name: str) -> Any:
    """Load a JSON fixture by relative path, e.g. "day1/events.json"."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def add_booking(
    state: HotelState,
    booking_id: str,
    room_type: RoomType = RoomType.SINGLE,
    arrival: int | None = 14 * 60,
    status: str = BookingStatus.EXPECTED,
    step_free: bool = False,
    needs: RoomNeeds | None = None,
) -> Booking:
    """Add a booking to the state and return it."""
    booking = Booking(
        booking_id=booking_id,
        room_type=room_type,
        arrival=arrival,
        status=status,
        step_free=step_free,
        needs=needs,
    )
    state.bookings[booking_id] = booking
    return booking


def occupy(state: HotelState, room: int, booking_id: str, checkout_due: int | None = None) -> None:
    """Put an in-house guest into a room."""
    booking = add_booking(state, booking_id, status=BookingStatus.IN_HOUSE, arrival=None)
    booking.room = room
    booking.room_type = state.rooms[room].type
    booking.checkout_due = checkout_due
    state.rooms[room].occupied_by = booking_id


@pytest.fixture
def state() -> HotelState:
    """An empty hotel: 20 free, clean rooms, rooms snapshot already seen."""
    hotel = HotelState()
    hotel.rooms_seen = True
    return hotel
