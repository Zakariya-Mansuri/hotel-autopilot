"""Guards: the last check before any action is sent.

The hotel API accepts almost anything (an occupied room, a too-small room, a made-up topic),
so these checks are the program's real safety net. Every action, whether a planner or an LLM
proposed it, passes through check() right before it is sent. A non-empty result means
"do not send", with the reasons for the decision log.
"""

from __future__ import annotations

import re

from hotel.actions import (
    Action,
    AssignAction,
    CleanAction,
    MoveCause,
    RepairAction,
    ReplyAction,
)
from hotel.domain.rules import Topic, should_escalate
from hotel.planning.suitability import unfit_reason
from hotel.state.models import BookingStatus
from hotel.state.store import HotelState

MIN_REPLY_LENGTH: int = 20  #: shorter replies are refused (the API's own minimum is 2)

_MONEY_PROMISE_RE = re.compile(
    r"refund|money back|reimburs|compensat|reembols|devolver|rembours|erstatt|geld zur",
    re.IGNORECASE,
)
"""Words about giving money back. Only a manager may agree to that, so a reply never uses them."""


def check(action: Action, state: HotelState, now: float) -> list[str]:
    """Return the reasons an action must not be sent (empty list = safe to send).

    Args:
        action: the proposed action.
        state: current hotel state.
        now: current hotel minute.
    """
    if isinstance(action, AssignAction):
        return _check_assign(action, state, now)
    if isinstance(action, CleanAction):
        return _check_clean(action, state, now)
    if isinstance(action, RepairAction):
        return _check_repair(action, state, now)
    return _check_reply(action, state)


def _check_assign(action: AssignAction, state: HotelState, now: float) -> list[str]:
    """A room must exist, be free, clean, suitable, not promised to anyone else, not blocked."""
    problems: list[str] = []  # reasons to refuse
    booking = state.bookings.get(action.booking_id)  # who is being placed
    room = state.rooms.get(action.room)  # where
    if booking is None or room is None:
        return [f"unknown booking {action.booking_id} or room {action.room}"]
    if action.is_move:
        if booking.status != BookingStatus.IN_HOUSE:
            problems.append("a move needs a guest who is staying")
        problems.extend(_move_cause_problems(action, state, now))
    elif not booking.active:
        problems.append(f"booking is {booking.status}, it does not need a room")
    if room.occupied_by is not None:
        problems.append(f"room {room.number} is occupied by {room.occupied_by}")
    if not room.clean or room.cleaner_inside:
        problems.append(f"room {room.number} is not ready (dirty or being cleaned)")
    forced = action.move_cause is MoveCause.NOTICE  # a notice move may relax floor wishes
    if (reason := unfit_reason(booking, room, floor_wishes=not forced)) is not None:
        problems.append(reason)
    for other in state.bookings.values():
        if other.booking_id == booking.booking_id or not other.active:
            continue
        if action.room in (other.assigned_room, other.hold):
            problems.append(f"room {room.number} is promised to {other.booking_id}")
            break
    if action.room in state.policy.rooms_unavailable(now):
        problems.append(f"room {room.number} is blocked by the notice")
    return problems


def _move_cause_problems(action: AssignAction, state: HotelState, now: float) -> list[str]:
    """A staying guest may be moved only because a notice needs their room, or at their request.

    Faults, even unsafe ones, are not a reason: they are repaired where the guest is.
    """
    booking = state.bookings[action.booking_id]  # the guest being moved
    if not action.reason:
        return ["a guest may only be moved for a stated reason"]
    if action.move_cause is MoveCause.NOTICE:
        if booking.room not in state.policy.rooms_to_vacate(now):
            return [f"no notice requires room {booking.room} to be emptied"]
        return []
    if action.move_cause is MoveCause.GUEST_REQUEST:
        message = state.messages.get(action.message_id or "")  # the request
        if (
            message is None
            or message.booking_id != booking.booking_id
            or message.analysis is None
            or not message.analysis.move_requested
        ):
            return ["the guest did not ask to change rooms"]
        if message.message_id in state.moved_for:
            return [f"guest was already moved for {message.message_id}"]
        return []
    return ["a guest may only be moved for a notice or at their own request"]


def _check_clean(action: CleanAction, state: HotelState, now: float) -> list[str]:
    """Only free, dirty rooms with no cleaner inside, and only when a cleaner is free."""
    room = state.rooms.get(action.room)  # room to clean
    if room is None:
        return [f"unknown room {action.room}"]
    problems: list[str] = []  # reasons to refuse
    if room.occupied_by is not None:
        problems.append(f"room {room.number} has a guest staying (never clean an occupied room)")
    if room.clean:
        problems.append(f"room {room.number} is already clean")
    if room.cleaner_inside:
        problems.append(f"a cleaner is already in room {room.number}")
    busy = len(state.staff.cleaners_free_at) - state.staff.free_cleaners(now)  # cleaners at work
    if state.policy.cleaners_at(now) - busy <= 0:
        problems.append("no cleaner is free")
    return problems


def _check_repair(action: RepairAction, state: HotelState, now: float) -> list[str]:
    """Only reported faults, only when the repair person is free and repairs are allowed."""
    if action.room not in state.rooms:
        return [f"unknown room {action.room}"]
    problems: list[str] = []  # reasons to refuse
    if not any(j.room == action.room and not j.dispatched and not j.done for j in state.repairs):
        problems.append(f"no open fault reported for room {action.room}")
    if state.staff.repair_free_at > now:
        problems.append("the repair person is busy")
    if not state.policy.repair_allowed(action.room, now):
        problems.append("the notice forbids repairs there now")
    return problems


def _check_reply(action: ReplyAction, state: HotelState) -> list[str]:
    """Valid topics, escalate exactly for refund/safety, no promise of money, long enough."""
    problems: list[str] = []  # reasons to refuse
    message = state.messages.get(action.message_id)  # message being answered
    if message is None:
        return [f"unknown message {action.message_id}"]
    if message.replied:
        problems.append("message already answered")
    valid = {t.value for t in Topic}  # every allowed topic
    if not action.topics or any(t not in valid for t in action.topics):
        problems.append(f"invalid topics {list(action.topics)}")
    elif action.escalate != should_escalate({Topic(t) for t in action.topics}):
        problems.append("escalate must be true exactly for refund or safety")
    if len(action.text.strip()) < MIN_REPLY_LENGTH:
        problems.append("reply text too short")
    if _MONEY_PROMISE_RE.search(action.text):
        problems.append("reply mentions giving money back (only a manager may decide that)")
    return problems


def mentions_money_back(text: str) -> bool:
    """True when a reply text talks about refunds or compensation (used to replace LLM text)."""
    return bool(_MONEY_PROMISE_RE.search(text))
