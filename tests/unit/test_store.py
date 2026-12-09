"""The state store: idempotent events, out-of-order events, snapshots and stale reports."""

from __future__ import annotations

from typing import Any

from hotel.domain.rules import RoomType
from hotel.state.models import BookingStatus
from hotel.state.store import HotelState


def event(seq: int, event_id: str, kind: str, at: str, **data: Any) -> dict[str, Any]:
    """Build an event as the API sends it."""
    return {"seq": seq, "event_id": event_id, "type": kind, "occurred_at": at, "data": data}


def created(seq: int, event_id: str, booking_id: str, at: str = "10:00") -> dict[str, Any]:
    """A booking.created event for a single room arriving at 18:10."""
    return event(seq, event_id, "booking.created", at, booking_id=booking_id, guest="Zoe",
                 room_type="single", children=0, step_free=False, nights=2, status="expected",
                 room=None, comment="", arrival_time="6:10pm")  # fmt: skip


def test_duplicate_events_applied_once(state: HotelState) -> None:
    checkout = event(1, "E1", "guest.checked_out", "08:04", booking_id="B1", room=204)
    state.apply_events([checkout], 1)
    state.rooms[204].clean = True  # cleaned since
    state.apply_events([{**checkout, "seq": 23}], 23)  # re-delivered later with a new seq
    assert state.rooms[204].clean is True
    assert state.events_after == 23


def test_cancel_before_create_wins(state: HotelState) -> None:
    state.apply_events([event(12, "E12", "booking.cancelled", "10:27", booking_id="B9")], 12)
    state.apply_events([created(13, "E11", "B9")], 13)
    assert state.bookings["B9"].status == BookingStatus.CANCELLED


def test_created_parses_12h_time(state: HotelState) -> None:
    state.apply_events([created(1, "E1", "B5")], 1)
    assert state.bookings["B5"].arrival == 18 * 60 + 10
    assert state.bookings["B5"].room_type is RoomType.SINGLE


def test_checkout_makes_room_dirty(state: HotelState) -> None:
    state.rooms[204].occupied_by = "B1"
    state.apply_events([event(1, "E1", "guest.checked_out", "08:04", booking_id="B1", room=204)], 1)
    room = state.rooms[204]
    assert room.free and not room.clean and room.dirty_since == 8 * 60 + 4


def test_arrival_without_room_starts_waiting(state: HotelState) -> None:
    state.apply_events([created(1, "E1", "B5")], 1)
    state.apply_events([event(2, "E2", "guest.arrived", "18:12", booking_id="B5")], 2)
    assert state.bookings["B5"].status == BookingStatus.WAITING
    assert state.bookings["B5"].arrived_at == 18 * 60 + 12


def test_changed_comment_is_read_again(state: HotelState) -> None:
    state.apply_events([created(1, "E1", "B5")], 1)
    state.apply_events(
        [event(2, "E2", "booking.changed", "11:00", booking_id="B5", comment="wheelchair user")], 2
    )
    assert state.bookings["B5"].needs_reading


def test_rooms_snapshot_marks_guest_in_house(state: HotelState) -> None:
    rooms = [{"room": 103, "floor": 1, "type": "double", "occupied_by": "B7", "clean": True,
              "cleaner_inside": False}]  # fmt: skip
    state.apply_rooms(rooms, now=600)
    assert state.bookings["B7"].status == BookingStatus.IN_HOUSE
    assert state.bookings["B7"].room == 103
    assert state.bookings["B7"].room_type is RoomType.DOUBLE  # assumed from the room


def test_stale_report_does_not_undo_events(state: HotelState) -> None:
    state.apply_events([created(1, "E1", "B5", at="10:00")], 1)
    state.apply_events([event(2, "E2", "guest.arrived", "12:30", booking_id="B5")], 2)
    report = [{"booking_id": "B5", "status": "expected", "room": None, "arrival_time": "18:10"}]
    state.apply_bookings_report("12:00", report)  # made before the arrival
    assert state.bookings["B5"].status == BookingStatus.WAITING


def test_unknown_event_type_becomes_alert(state: HotelState) -> None:
    state.apply_events([event(1, "E1", "fire.alarm", "12:00")], 1)
    assert state.alerts and "fire.alarm" in state.alerts[0]
