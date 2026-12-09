"""The 4-hour cleaning limit: priorities, late rooms and the early warning."""

from __future__ import annotations

from conftest import add_booking

from hotel.cognition.schemas import CleanerWindow, NoticeGoal
from hotel.domain.rules import RoomType
from hotel.planning.housekeeping import plan_cleaning
from hotel.state.models import BookingStatus
from hotel.state.store import HotelState

NOW = 12 * 60  #: noon


def _dirty(state: HotelState, room: int, since: float) -> None:
    """Make a free room dirty since a hotel minute (limit = since + 240)."""
    state.rooms[room].clean = False
    state.rooms[room].dirty_since = since


def _one_cleaner(state: HotelState) -> None:
    """Only one cleaner works all afternoon (as a notice could say)."""
    state.policy.apply_goal(
        NoticeGoal(cleaner_capacity=[CleanerWindow(cleaners=1, start="08:00", end="22:00")]), "t"
    )


def test_waiting_guest_room_comes_first(state: HotelState) -> None:
    """A guest leaves after 30 minutes of waiting: their room beats an older dirty room."""
    _one_cleaner(state)
    _dirty(state, 201, NOW - 300)  # overdue: plain EDF would clean it first
    _dirty(state, 203, NOW - 10)
    guest = add_booking(state, "G", RoomType.DOUBLE, arrival=NOW - 5, status=BookingStatus.WAITING)
    plan = plan_cleaning(state, NOW, {guest.booking_id: 203})
    assert [c.room for c in plan.actions] == [203]
    assert "waiting" in plan.actions[0].reason


def test_already_late_room_does_not_push_others_late(state: HotelState) -> None:
    """A room past its limit is cleaned after the rooms that can still make it."""
    _one_cleaner(state)
    _dirty(state, 201, NOW - 300)  # limit 08:00 + ... already passed at 11:00
    _dirty(state, 202, NOW - 205)  # must start by NOW + 5
    plan = plan_cleaning(state, NOW, {})
    assert [c.room for c in plan.actions] == [202]
    assert plan.missed == {201: NOW - 60}


def test_forecast_warns_before_a_room_misses(state: HotelState) -> None:
    """With one cleaner, the third room cannot start in time: warned now, cleaned last."""
    _one_cleaner(state)
    _dirty(state, 201, NOW - 205)  # start by NOW + 5  -> cleaned NOW
    _dirty(state, 202, NOW - 170)  # start by NOW + 40 -> cleaned NOW + 30
    _dirty(state, 203, NOW - 165)  # start by NOW + 45 -> would start NOW + 60: misses
    plan = plan_cleaning(state, NOW, {})
    assert [c.room for c in plan.actions] == [201]
    assert plan.will_miss == {203: NOW + 75} and plan.missed == {}


def test_late_room_still_needed_by_a_guest_keeps_its_place(state: HotelState) -> None:
    """Past its limit but held for an arrival: the arrival decides the order; still reported."""
    _one_cleaner(state)
    _dirty(state, 203, NOW - 300)  # limit passed
    _dirty(state, 204, NOW - 200)  # start by NOW + 10
    guest = add_booking(state, "G", RoomType.DOUBLE, arrival=NOW + 30)  # start by NOW
    plan = plan_cleaning(state, NOW, {guest.booking_id: 203})
    assert [c.room for c in plan.actions] == [203]
    assert 203 in plan.missed


def test_two_cleaners_clean_everything_that_fits(state: HotelState) -> None:
    """Normal capacity: no warning when every room can make its limit."""
    for room, since in ((201, NOW - 200), (202, NOW - 190), (203, NOW - 100)):
        _dirty(state, room, since)
    plan = plan_cleaning(state, NOW, {})
    assert [c.room for c in plan.actions] == [201, 202]
    assert plan.will_miss == {} and plan.missed == {}
