"""Replay practice day 1 (recorded events, rooms and bookings) through the store and planners.

Checks that the real data applies cleanly and that every planned action passes the guards.
"""

from __future__ import annotations

from typing import Any

from conftest import load_fixture

from hotel.cognition.fallbacks import read_comment, read_message, read_notice
from hotel.guards import check
from hotel.planning.assign import plan_assignments
from hotel.planning.housekeeping import plan_cleaning
from hotel.planning.notice import plan_moves
from hotel.planning.replies import plan_replies
from hotel.state.models import BookingStatus
from hotel.state.store import HotelState


def build_state() -> HotelState:
    """Apply the recorded start-of-day rooms, all bookings and every event."""
    state = HotelState()
    rooms: dict[str, Any] = load_fixture("day1/rooms_start.json")
    state.apply_rooms(rooms["rooms"], now=6 * 60 + 50)
    state.apply_bookings_report("06:00", load_fixture("day1/bookings_all.json"))
    events: list[dict[str, Any]] = load_fixture("day1/events.json")
    state.apply_events(events, max(e["seq"] for e in events))
    return state


def test_replay_applies_cleanly() -> None:
    state = build_state()
    assert not state.alerts
    assert len(state.seen_events) == len({e["event_id"] for e in load_fixture("day1/events.json")})
    assert len(state.messages) == 11 and len(state.notices) == 1  # M109 came twice
    assert state.bookings["B4262"].status == BookingStatus.CANCELLED or "B4262" in state.cancelled


def test_every_planned_action_passes_guards() -> None:
    state = build_state()
    for booking in state.bookings.values():
        if booking.needs_reading:
            booking.needs = read_comment(booking.comment, booking.room_type)
    for message in state.messages.values():
        message.analysis = read_message(message.text)
    goal = read_notice(state.notices[0].text)
    assert goal.understood
    state.policy.apply_goal(goal, "inspection")
    now = 14 * 60 + 10  # just after the notice
    moves = plan_moves(state, now)  # same order as HotelRunner.tick: moves first
    plan = plan_assignments(state, now, reserved=moves.targets)
    for booking in state.bookings.values():
        booking.hold = plan.holds.get(booking.booking_id, booking.assigned_room)
    actions = [
        *moves.actions,
        *plan.actions,
        *plan_cleaning(state, now, plan.holds).actions,
        *plan_replies(state, now, moves),
    ]
    assert actions, "a real day should produce work"
    for action in actions:
        assert check(action, state, now) == [], action
