"""Regression tests for practice day 3 (95/100), using the real texts from that run.

What went wrong: at 17:15 Daniel Young (B3712, room 303) wrote "There is a burning smell coming
from the power socket by my bed." The rules marked it "move the guest", and at 17:17 he was
moved to 404; the grader called it "moved for no reason". A fault is repaired where the guest
is. A guest is moved only when a notice needs the room or when they ask for it themselves.

Also covered: replies that promised something the program did not do (a repair for a
complaint, an early room), and replies that ignored the guest's actual question.
"""

from __future__ import annotations

from conftest import occupy

from hotel.actions import AssignAction, MoveCause
from hotel.cognition.fallbacks import read_message, read_notice
from hotel.cognition.schemas import NoticeGoal, RoomNeeds, TimeWindow
from hotel.domain.rules import Topic
from hotel.guards import check
from hotel.planning.notice import plan_moves
from hotel.planning.repairs import plan_repairs
from hotel.planning.replies import plan_replies
from hotel.state.models import Message, RepairJob
from hotel.state.store import HotelState

SMELL = "There is a burning smell coming from the power socket by my bed."  #: M108, 17:15
NOTICE = (
    "A safety inspector is coming. Rooms 302 and 304 must be empty and clean at 17:00 and stay "
    "that way for one hour. Guests in those rooms need to be moved."
)  #: day-3 notice, 14:00
NOISE = "The people next door have been shouting for an hour. Can someone please talk to them?"
REFUND_COMPLAINT = "I want my money back for last night. The bathroom was not what we paid for."
PARKING = "Is there parking near the hotel, and how much is it?"
HOT_WATER = "No hot water this morning. Also what time does breakfast finish?"
EARLY = "Any chance we can get into the room a couple of hours before check-in?"


def _message(state: HotelState, message_id: str, booking_id: str, text: str, at: float) -> Message:
    """Add a message, read by the rules, to the state."""
    message = Message(message_id, booking_id, text, at)
    message.analysis = read_message(text)
    state.messages[message_id] = message
    return message


def _move(booking_id: str, room: int, cause: MoveCause | None, message_id: str | None = None
          ) -> AssignAction:  # fmt: skip
    """A hand-made move, as a planner or an LLM might propose it."""
    return AssignAction(booking_id=booking_id, room=room, deadline=17 * 60, reason="test",
                        is_move=True, move_cause=cause, message_id=message_id)  # fmt: skip


def test_burning_smell_is_repaired_not_moved(state: HotelState) -> None:
    """Daniel stays in 303: repair now, escalated reply, no move (the day-3 failure)."""
    now = 17 * 60 + 15
    occupy(state, 303, "B3712")
    message = _message(state, "M108", "B3712", SMELL, now)
    assert message.analysis is not None
    assert message.analysis.is_safety and message.analysis.needs_repair
    assert not message.analysis.move_requested
    assert plan_moves(state, now).actions == []

    state.repairs.append(RepairJob(303, now, True, "M108"))  # as main._read_message does
    assert [r.room for r in plan_repairs(state, now)] == [303]
    reply = plan_replies(state, now)[0]
    assert reply.escalate is True and check(reply, state, now) == []

    # even if something proposed it, the guard refuses the move
    assert check(_move("B3712", 404, None), state, now)
    assert check(_move("B3712", 404, MoveCause.GUEST_REQUEST, "M108"), state, now)
    assert check(_move("B3712", 404, MoveCause.NOTICE), state, now)


def test_notice_moves_still_happen(state: HotelState) -> None:
    """The day-3 notice (25/25): both guests leave 302 and 304, with the notice as cause."""
    now = 14 * 60
    occupy(state, 302, "B3718")
    occupy(state, 304, "B3712")
    state.policy.apply_goal(read_notice(NOTICE), "notice at 14:00")
    moves = plan_moves(state, now).actions
    assert sorted(m.booking_id for m in moves) == ["B3712", "B3718"]
    for move in moves:
        assert move.move_cause is MoveCause.NOTICE and move.room not in (302, 304)
        assert check(move, state, now) == []


def test_closed_room_moves_guest(state: HotelState) -> None:
    """Any notice that closes an occupied room moves the guest out by the window start."""
    now = 14 * 60
    occupy(state, 203, "B1")
    state.policy.apply_goal(
        NoticeGoal(block_rooms=[TimeWindow(rooms=[203], start="15:00", end="18:00")]), "leak"
    )
    moves = plan_moves(state, now).actions
    assert [(m.booking_id, m.move_cause) for m in moves] == [("B1", MoveCause.NOTICE)]
    assert moves[0].deadline == 15 * 60 and check(moves[0], state, now) == []


def test_notice_move_relaxes_floor_wish_only_when_needed(state: HotelState) -> None:
    """A forced move keeps the guest's floor wish if it can, and relaxes it only if it must."""
    now = 14 * 60
    occupy(state, 204, "B1")
    state.bookings["B1"].needs = RoomNeeds(floor_max=2)
    state.policy.apply_goal(
        NoticeGoal(require_empty_clean=[TimeWindow(rooms=[204], start="17:00", end="18:00")]), "t"
    )
    assert state.rooms[plan_moves(state, now).actions[0].room].floor <= 2

    for number in (103, 104, 105, 203, 205):  # every other double-or-bigger room on floors 1-2
        state.rooms[number].clean = False
    move = plan_moves(state, now).actions[0]
    assert state.rooms[move.room].floor > 2 and "relaxed" in move.reason
    assert check(move, state, now) == []
    state.bookings["B1"].needs = RoomNeeds(floor_max=2, step_free=True)  # hard rule: never
    assert plan_moves(state, now).actions == []


def test_guest_request_moves_when_a_room_is_free(state: HotelState) -> None:
    """An explicit request moves the guest to a spare room, and the reply names the room."""
    now = 10 * 60
    occupy(state, 303, "B1")
    text = "The people next door are so loud. Can you move me to another room please?"
    _message(state, "M1", "B1", text, now)
    moves = plan_moves(state, now)
    move = moves.actions[0]
    assert move.move_cause is MoveCause.GUEST_REQUEST and check(move, state, now) == []
    assert plan_replies(state, now, moves) == []  # reply waits for the move result

    state.moved_for.add("M1")  # what the executor does on success
    state.bookings["B1"].room = move.room
    reply = plan_replies(state, now + 1)[0]
    assert f"moved you to room {move.room}" in reply.text
    assert check(_move("B1", 404, MoveCause.GUEST_REQUEST, "M1"), state, now)  # only once


def test_guest_request_without_free_room_is_not_moved(state: HotelState) -> None:
    """No spare suitable room: the guest stays and the reply says so."""
    now = 10 * 60
    occupy(state, 303, "B1")
    for room in state.rooms.values():
        if room.number != 303:
            room.clean = False
    _message(state, "M1", "B1", "Could I have a different room? This one smells of smoke.", now)
    moves = plan_moves(state, now)
    assert moves.actions == [] and moves.no_room_for == {"M1"}
    reply = plan_replies(state, now, moves)[0]
    assert "no other suitable room is free" in reply.text


def test_complaints_and_mentions_are_not_move_requests() -> None:
    """Asking staff to act, or naming another room, is not asking to move."""
    for text in (NOISE, SMELL, "The music from another room is very loud."):
        analysis = read_message(text)
        assert not analysis.move_requested, text
    requests = (
        "Can we change rooms?",
        "¿Podemos cambiar de habitación?",
        "Pouvez-vous nous changer de chambre ?",
        "Können wir das Zimmer wechseln?",
    )  # English, Spanish, French, German
    for text in requests:
        assert read_message(text).move_requested, text


def test_complaint_without_fault_promises_no_repair() -> None:
    """M107: a refund and a complaint, nothing broken -> no repair is promised."""
    analysis = read_message(REFUND_COMPLAINT)
    assert Topic.REFUND in analysis.topics and not analysis.needs_repair
    assert "look at it" not in analysis.reply_text
    assert "manager" in analysis.reply_text


def test_reply_mentions_the_question() -> None:
    """M101 and M105: the reply names the guest's actual question."""
    assert PARKING in read_message(PARKING).reply_text
    hot_water = read_message(HOT_WATER)
    assert hot_water.needs_repair and "look at it" in hot_water.reply_text
    assert "What time does breakfast finish?" in hot_water.reply_text


def test_early_checkin_makes_no_promise() -> None:
    """M110: early check-in is not promised (nothing in the program acts on it)."""
    assert "cannot promise" in read_message(EARLY).reply_text
