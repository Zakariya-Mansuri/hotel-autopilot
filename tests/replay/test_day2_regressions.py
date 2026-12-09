"""Regressions from practice day 2 (score 80/100), replayed on the real data at 13:49.

What went wrong that day:
    16:48  "At the deadline, 1 of 2 rooms were not ready."  The guest in 105 (family booking)
           was never moved: 205 and 405 were free, but tentatively planned for later arrivals.
    19:50  "Will Murphy waited 30 minutes without a usable room and left."  His comment
           ("My father uses a wheelchair.") needs floor 1, but the notice move had put the
           301 guest into 101, a floor-1 room they did not need.
"""

from __future__ import annotations

from typing import Any

from conftest import load_fixture

from hotel.actions import AssignAction
from hotel.cognition.fallbacks import read_comment, read_notice
from hotel.guards import check
from hotel.planning.assign import plan_assignments
from hotel.planning.notice import plan_moves
from hotel.state.store import HotelState

NOTICE_SEEN = 13 * 60 + 50  #: the tick right after the notice was read
WILL = "B7268"  #: Will Murphy, single booking, "My father uses a wheelchair."


def day2_state() -> HotelState:
    """The hotel as the program saw it at 13:49 on day 2, comments and notice already read."""
    state = HotelState()
    rooms: dict[str, Any] = load_fixture("day2/rooms_1349.json")
    report: dict[str, Any] = load_fixture("day2/bookings_1300.json")
    events: list[dict[str, Any]] = load_fixture("day2/events_to_notice.json")
    state.apply_bookings_report(report["report_time"], report["bookings"])
    state.apply_events(events, max(e["seq"] for e in events))
    state.apply_rooms(rooms["rooms"], now=NOTICE_SEEN)
    for booking in state.bookings.values():
        if booking.needs_reading:
            booking.needs = read_comment(booking.comment, booking.room_type)
    state.policy.apply_goal(read_notice(state.notices[0].text), "inspection")
    # last tick before the notice had already planned rooms for arrivals (the bug's trigger)
    previous = plan_assignments(state, NOTICE_SEEN - 1)
    for booking_id, room in previous.holds.items():
        state.bookings[booking_id].hold = room
    # the real run had built these plans tick by tick since 10:01 (kept by the stability bonus):
    # both free family rooms were planned for later arrivals, so the 105 guest had nowhere to go
    for booking_id, room in {"B7219": 405, "B7257": 205}.items():
        for other in state.bookings.values():
            if other.hold == room:
                other.hold = None
        state.bookings[booking_id].hold = room
    return state


def apply_move(state: HotelState, move: AssignAction, now: float) -> None:
    """Apply a successful move the way the executor does: old room free and dirty."""
    guest = state.bookings[move.booking_id]
    old = state.rooms[guest.room or 0]
    old.occupied_by, old.clean, old.dirty_since = None, False, now
    state.rooms[move.room].occupied_by = guest.booking_id
    guest.room = move.room


def test_both_notice_rooms_get_emptied() -> None:
    state = day2_state()
    assert state.rooms[105].occupied_by == "B7162"  # family booking, staying on
    assert state.rooms[301].occupied_by == "B7160"  # single booking
    moves = plan_moves(state, NOTICE_SEEN)
    moved = {m.booking_id: m.room for m in moves.actions}
    assert set(moved) == {"B7162", "B7160"}, moves.stuck
    assert state.rooms[moved["B7162"]].type.name == "FAMILY"  # 205 or 405
    assert not moves.stuck


def test_moved_guests_do_not_take_floor_1() -> None:
    state = day2_state()
    moves = plan_moves(state, NOTICE_SEEN)
    for move in moves.actions:
        assert state.rooms[move.room].floor != 1, f"{move.booking_id} -> {move.room}"


def test_moves_pass_guards_after_arrivals_replan() -> None:
    state = day2_state()
    moves = plan_moves(state, NOTICE_SEEN)
    plan = plan_assignments(state, NOTICE_SEEN, reserved=moves.targets)
    for booking in state.bookings.values():
        booking.hold = plan.holds.get(booking.booking_id, booking.assigned_room)
    assert not set(plan.holds.values()) & moves.targets  # arrivals planned around the moves
    for move in moves.actions:
        assert check(move, state, NOTICE_SEEN) == [], move


def test_every_arrival_keeps_a_room_after_the_moves() -> None:
    state = day2_state()
    moves = plan_moves(state, NOTICE_SEEN)
    moved = {m.booking_id: m.room for m in moves.actions}
    # 205's arrival (B7257, 18:45, floor <= 2) can use 105 after the 16:48-17:48 inspection;
    # 405's arrival (B7219, 17:05, family) has no plan B: so the 105 guest takes 205
    assert moved["B7162"] == 205
    for move in moves.actions:
        apply_move(state, move, NOTICE_SEEN)
    state.rooms[105].clean = True  # housekeeping cleans it for the inspection
    plan = plan_assignments(state, NOTICE_SEEN + 30)
    assert plan.holds["B7219"] == 405
    assert plan.holds["B7257"] == 105
    assert not plan.unplaced


def test_will_murphy_gets_a_floor_1_room() -> None:
    state = day2_state()
    for move in plan_moves(state, NOTICE_SEEN).actions:
        apply_move(state, move, NOTICE_SEEN)
    will: dict[str, Any] = {**load_fixture("day2/will_murphy.json"), "status": "expected"}
    state.apply_bookings_report("15:00", [will])  # his booking appeared in the 15:00 report
    booking = state.bookings[WILL]
    booking.needs = read_comment(booking.comment, booking.room_type)
    assert booking.needs.step_free
    plan = plan_assignments(state, 15 * 60 + 3)
    assert WILL in plan.holds, f"unplaced: {plan.unplaced}"
    assert state.rooms[plan.holds[WILL]].floor == 1
