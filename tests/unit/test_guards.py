"""Guards refuse everything the API would wrongly accept (the "OK-but-wrong" responses)."""

from __future__ import annotations

from conftest import add_booking, occupy

from hotel.actions import AssignAction, CleanAction, RepairAction, ReplyAction
from hotel.cognition.schemas import NoticeGoal, RoomNeeds, TimeWindow
from hotel.domain.rules import RoomType
from hotel.guards import check
from hotel.state.models import BookingStatus, Message, RepairJob
from hotel.state.store import HotelState

NOW = 12 * 60  #: noon


def assign(booking_id: str, room: int, **kw: object) -> AssignAction:
    """Build an assign action with defaults."""
    return AssignAction(booking_id=booking_id, room=room, deadline=NOW, reason="test", **kw)  # type: ignore[arg-type]


def test_valid_assign_passes(state: HotelState) -> None:
    add_booking(state, "B1", RoomType.DOUBLE)
    assert check(assign("B1", 303), state, NOW) == []


def test_assign_refuses_occupied_small_dirty(state: HotelState) -> None:
    add_booking(state, "B1", RoomType.DOUBLE)
    occupy(state, 303, "B2")
    state.rooms[304].clean = False
    assert any("occupied" in p for p in check(assign("B1", 303), state, NOW))
    assert any("not ready" in p for p in check(assign("B1", 304), state, NOW))
    assert any("guest needs double" in p for p in check(assign("B1", 301), state, NOW))


def test_assign_refuses_wrong_floor_for_step_free_and_comment(state: HotelState) -> None:
    add_booking(state, "B1", step_free=True)
    add_booking(state, "B2", needs=RoomNeeds(step_free=True))  # "My father uses a wheelchair."
    add_booking(state, "B3", needs=RoomNeeds(floor_max=2))
    assert check(assign("B1", 201), state, NOW)
    assert check(assign("B2", 201), state, NOW)
    assert check(assign("B3", 301), state, NOW)
    assert check(assign("B2", 101), state, NOW) == []


def test_assign_refuses_room_promised_to_another(state: HotelState) -> None:
    add_booking(state, "B1").hold = 101
    add_booking(state, "B2")
    assert any("promised" in p for p in check(assign("B2", 101), state, NOW))


def test_assign_refuses_cancelled_and_blocked(state: HotelState) -> None:
    add_booking(state, "B1", status=BookingStatus.CANCELLED)
    add_booking(state, "B2")
    state.policy.apply_goal(
        NoticeGoal(require_empty_clean=[TimeWindow(rooms=[101], start="11:00", end="13:00")]), "t"
    )
    assert check(assign("B1", 102), state, NOW)
    assert any("notice" in p for p in check(assign("B2", 101), state, NOW))


def test_move_needs_reason(state: HotelState) -> None:
    occupy(state, 201, "B1")
    no_reason = AssignAction(booking_id="B1", room=202, deadline=NOW, reason="", is_move=True)
    assert any("reason" in p for p in check(no_reason, state, NOW))
    no_cause = AssignAction(booking_id="B1", room=202, deadline=NOW, reason="x", is_move=True)
    assert any("notice or at their own request" in p for p in check(no_cause, state, NOW))


def test_never_clean_occupied_or_clean_room(state: HotelState) -> None:
    occupy(state, 103, "B1")
    state.rooms[103].clean = False
    assert any("occupied" in p for p in check(CleanAction(103, NOW, "t"), state, NOW))
    assert any("already clean" in p for p in check(CleanAction(102, NOW, "t"), state, NOW))
    state.rooms[104].clean = False
    assert check(CleanAction(104, NOW, "t"), state, NOW) == []


def test_repair_only_reported_faults(state: HotelState) -> None:
    assert check(RepairAction(402, NOW, "t"), state, NOW)
    state.repairs.append(RepairJob(402, NOW, False, "M1"))
    assert check(RepairAction(402, NOW, "t"), state, NOW) == []


def reply(topics: tuple[str, ...], escalate: bool, text: str = "") -> ReplyAction:
    """Build a reply to message M1."""
    body = text or "Thank you, our team is looking into this for you right away."
    return ReplyAction("M1", body, topics, escalate, NOW, "t")


def test_reply_checks(state: HotelState) -> None:
    state.messages["M1"] = Message("M1", "B1", "text", NOW)
    assert check(reply(("room_problem",), False), state, NOW) == []
    assert check(reply(("bogus",), False), state, NOW)  # API would accept this
    assert check(reply(("refund",), False), state, NOW)  # escalate must be true
    assert check(reply(("question",), True), state, NOW)  # escalate must be false
    promise = "Your full refund has been approved and will be paid today."
    assert check(reply(("refund",), True, promise), state, NOW)
    state.messages["M1"].replied = True
    assert check(reply(("question",), False), state, NOW)
