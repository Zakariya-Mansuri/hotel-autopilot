"""Cleaning schedule: who gets the next free cleaner, and which rooms will miss the 4-hour limit.

Every dirty, free room with no cleaner inside (never an occupied room) gets a latest start:
    - its 4-hour limit after becoming dirty, minus the 30 minutes the clean takes,
    - when a held guest needs it (arrival minus 30 minutes; now if they are already waiting),
    - when the notice needs it empty and clean (window start minus 30 minutes).

Order (most urgent first):
    1. rooms a waiting guest is held for: a guest leaves after 30 minutes of waiting;
    2. every other room by latest start (Earliest Deadline First);
    3. rooms that already missed their 4-hour limit and nobody needs: the penalty is taken, so
       they must not push another room past its limit too.

A forecast runs the cleaners forward over today's dirty rooms. A room needed only for the
4-hour limit that would start too late goes behind the rooms that can still make it (the
Moore-Hodgson idea: lose as few rooms as possible), and is reported so the log warns early.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hotel.actions import CleanAction
from hotel.domain.rules import CLEAN_DEADLINE, CLEAN_MINUTES
from hotel.domain.timeparse import format_minutes
from hotel.planning.assign import due_at
from hotel.state.models import BookingStatus
from hotel.state.store import HotelState

WAITING, NORMAL, LATE = 0, 1, 2  #: priority tiers, most urgent first


@dataclass
class CleaningPlan:
    """Result of one cleaning pass."""

    actions: list[CleanAction] = field(default_factory=list)  #: cleans to start now
    missed: dict[int, float] = field(default_factory=dict)  #: room -> 4-hour limit already passed
    will_miss: dict[int, float] = field(default_factory=dict)  #: room -> limit it will miss


@dataclass
class _Need:
    """Why one dirty room must be cleaned, and by when."""

    room: int  #: room number
    limit_start: float  #: latest start to meet the 4-hour limit
    other_start: float | None = None  #: latest start for a guest or the notice, if any
    why: str = "4-hour cleaning limit"  #: reason of the earliest deadline (decision log)
    waiting: bool = False  #: a waiting guest is held for this room

    @property
    def start_by(self) -> float:
        """The earliest of the deadlines."""
        if self.other_start is None:
            return self.limit_start
        return min(self.limit_start, self.other_start)

    def tier(self, now: float) -> int:
        """WAITING, NORMAL or LATE (4-hour limit already missed and nobody needs the room)."""
        if self.waiting:
            return WAITING
        if self.limit_start < now and self.other_start is None:
            return LATE
        return NORMAL

    def key(self, now: float) -> float:
        """Sort time within the tier: a missed limit no longer counts if a guest needs the room."""
        if self.limit_start < now and self.other_start is not None:
            return self.other_start
        return self.start_by


def plan_cleaning(state: HotelState, now: float, holds: dict[str, int]) -> CleaningPlan:
    """Return the cleans to start now, plus rooms past or forecast past the 4-hour limit.

    Args:
        state: current hotel state (not modified).
        now: current hotel minute.
        holds: booking id -> planned room, from the assign planner.
    """
    needs: dict[int, _Need] = {}  # room -> why and by when
    for room in state.rooms.values():
        if room.clean or not room.free or room.cleaner_inside:
            continue  # nothing to do, or not allowed (guest inside / cleaner already there)
        dirty_since = room.dirty_since if room.dirty_since is not None else now
        needs[room.number] = _Need(room.number, dirty_since + CLEAN_DEADLINE - CLEAN_MINUTES)

    def need(room: int, start_by: float, why: str) -> None:
        """Record a guest or notice deadline for a dirty room, keeping the earliest."""
        entry = needs.get(room)  # only dirty rooms we may clean
        if entry is None:
            return
        if entry.other_start is None or start_by < entry.other_start:
            entry.other_start = start_by
        if start_by <= entry.start_by:
            entry.why = why

    for booking_id, room_number in holds.items():
        booking = state.bookings[booking_id]  # guest the room is planned for
        due = due_at(booking, now)  # when they need the room
        need(room_number, due - CLEAN_MINUTES, f"needed for {booking_id} at {format_minutes(due)}")
        if booking.status == BookingStatus.WAITING and room_number in needs:
            needs[room_number].waiting = True
            needs[room_number].why = f"{booking_id} is waiting for it"

    for window in state.policy.empty_clean_targets(now):
        for room_number in window.rooms:
            need(room_number, window.start - CLEAN_MINUTES, f"notice: {window.reason}")

    plan = CleaningPlan()
    ordered = sorted(needs.values(), key=lambda n: (n.tier(now), n.key(now), n.room))
    for entry in ordered:
        if entry.limit_start < now:  # cannot be clean within 4 hours any more
            plan.missed[entry.room] = entry.limit_start + CLEAN_MINUTES
    order = _forecast(state, now, ordered, plan)  # final order after the forecast

    busy = len(state.staff.cleaners_free_at) - state.staff.free_cleaners(now)  # cleaners at work
    available = max(0, state.policy.cleaners_at(now) - busy)  # cleaners we may send now
    plan.actions = [
        CleanAction(room=entry.room, deadline=entry.start_by, reason=entry.why)
        for entry in order[:available]
    ]
    return plan


def _forecast(
    state: HotelState, now: float, ordered: list[_Need], plan: CleaningPlan
) -> list[_Need]:
    """Run the cleaners forward; rooms that would miss only the 4-hour limit go last.

    Records those rooms in plan.will_miss. Uses the cleaner count at `now` (a later capacity
    change is seen when it starts, as the plan is rebuilt every tick).
    """
    capacity = state.policy.cleaners_at(now)  # cleaners allowed to work now
    free_at = sorted(max(now, t) for t in state.staff.cleaners_free_at)  # when each is free
    free_at = (free_at + [now] * capacity)[:capacity] if capacity else []
    kept: list[_Need] = []  # rooms in the order they will be cleaned
    behind: list[_Need] = []  # rooms that will miss their limit anyway
    for entry in ordered:
        if not free_at or entry.tier(now) == LATE:
            behind.append(entry)
            continue
        start = min(free_at)  # next cleaner to be free
        if entry.other_start is None and entry.tier(now) == NORMAL and start > entry.limit_start:
            plan.will_miss[entry.room] = entry.limit_start + CLEAN_MINUTES
            behind.append(entry)
            continue
        free_at[free_at.index(start)] = start + CLEAN_MINUTES
        kept.append(entry)
    return kept + behind
