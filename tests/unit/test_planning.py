"""Planners: assignment, cleaning, repairs, replies and notice moves."""

from __future__ import annotations

from conftest import add_booking, occupy

from hotel.cognition.fallbacks import read_message
from hotel.cognition.schemas import NoticeGoal, RoomNeeds, TimeWindow
from hotel.domain.rules import RoomType
from hotel.guards import check
from hotel.planning.assign import plan_assignments
from hotel.planning.housekeeping import plan_cleaning
from hotel.planning.notice import plan_moves
from hotel.planning.repairs import plan_repairs
from hotel.planning.replies import plan_replies
from hotel.state.models import BookingStatus, Message, RepairJob
from hotel.state.store import HotelState

NOW = 12 * 60  #: noon


def test_wheelchair_comment_gets_floor_1(state: HotelState) -> None:
    add_booking(state, "B1", RoomType.DOUBLE, arrival=NOW + 30, needs=RoomNeeds(step_free=True))
    plan = plan_assignments(state, NOW)
    assert state.rooms[plan.holds["B1"]].floor == 1


def test_no_needless_upgrade_and_floor1_kept(state: HotelState) -> None:
    add_booking(state, "B1", RoomType.SINGLE, arrival=NOW + 30)
    plan = plan_assignments(state, NOW)
    assert plan.holds["B1"] in (201, 202, 301, 302, 401, 402)


def test_commit_only_when_ready_and_soon(state: HotelState) -> None:
    add_booking(state, "B1", arrival=NOW + 30)
    add_booking(state, "B2", arrival=NOW + 300)  # far away: hold only
    plan = plan_assignments(state, NOW)
    committed = {a.booking_id for a in plan.actions}
    assert committed == {"B1"}
    assert all(check(a, state, NOW) == [] for a in plan.actions)


def test_waiting_guest_never_sent_to_dirty_room(state: HotelState) -> None:
    for room in state.rooms.values():
        room.clean = False  # everything dirty
    booking = add_booking(state, "B1", status=BookingStatus.WAITING)
    booking.arrived_at = NOW - 5
    plan = plan_assignments(state, NOW)
    assert plan.actions == []  # wait for a clean room instead
    assert "B1" in plan.holds  # but a room is planned, so it gets cleaned first
    cleans = plan_cleaning(state, NOW, plan.holds).actions
    assert cleans[0].room == plan.holds["B1"]


def test_lost_guest_no_longer_planned(state: HotelState) -> None:
    booking = add_booking(state, "B1", status=BookingStatus.WAITING)
    booking.arrived_at = NOW - 40  # waited more than 30 minutes: gone
    assert "B1" not in plan_assignments(state, NOW).holds


def test_scarce_family_room_goes_to_family(state: HotelState) -> None:
    for number in (105, 205, 305):
        occupy(state, number, f"X{number}")
    add_booking(state, "SINGLE", RoomType.SINGLE, arrival=NOW + 10)
    add_booking(state, "FAMILY", RoomType.FAMILY, arrival=NOW + 20)
    plan = plan_assignments(state, NOW)
    assert plan.holds["FAMILY"] == 405
    assert plan.holds["SINGLE"] != 405


def test_room_freed_by_checkout_counts(state: HotelState) -> None:
    for number in (105, 205, 305):
        occupy(state, number, f"X{number}")
    occupy(state, 405, "LEAVING", checkout_due=NOW)
    add_booking(state, "FAMILY", RoomType.FAMILY, arrival=NOW + 120)
    assert plan_assignments(state, NOW).holds["FAMILY"] == 405


def test_cleaning_is_edf_and_capped(state: HotelState) -> None:
    for number, since in ((201, NOW - 200), (202, NOW - 10), (203, NOW - 100)):
        state.rooms[number].clean = False
        state.rooms[number].dirty_since = since
    occupy(state, 204, "B9")
    state.rooms[204].clean = False  # occupied: never proposed
    cleans = plan_cleaning(state, NOW, {}).actions
    assert [c.room for c in cleans] == [201, 203]  # 2 cleaners, oldest deadlines first


def test_repairs_safety_first(state: HotelState) -> None:
    state.repairs += [RepairJob(201, NOW - 60, False, "M1"), RepairJob(301, NOW, True, "M2")]
    assert plan_repairs(state, NOW)[0].room == 301
    state.staff.repair_free_at = NOW + 10
    assert plan_repairs(state, NOW) == []


def test_reply_escalate_computed_by_code(state: HotelState) -> None:
    message = Message("M1", "B1", "I want my money back.", NOW)
    message.analysis = read_message(message.text)
    state.messages["M1"] = message
    action = plan_replies(state, NOW)[0]
    assert action.escalate is True and "refund" in action.topics
    assert check(action, state, NOW) == []


def test_notice_moves_guest_out_early(state: HotelState) -> None:
    occupy(state, 303, "B1")
    occupy(state, 403, "B2", checkout_due=NOW + 10)  # leaves in time anyway
    state.policy.apply_goal(
        NoticeGoal(require_empty_clean=[TimeWindow(rooms=[303, 403], start="17:08", end="18:08")]),
        "inspection",
    )
    moves = plan_moves(state, NOW).actions
    assert [m.booking_id for m in moves] == ["B1"]
    move = moves[0]
    assert move.is_move and move.room not in (303, 403)
    assert state.rooms[move.room].type >= RoomType.DOUBLE
    assert check(move, state, NOW) == []
    # nobody new may be given 303 / 403 during the window
    add_booking(state, "B3", RoomType.DOUBLE, arrival=17 * 60)
    assert plan_assignments(state, NOW).holds["B3"] not in (303, 403)
