"""Moves: the only two reasons a staying guest is ever moved.

1. A notice needs the room: it must be empty and clean in a window (an inspection), or it is
   closed. The guest is moved out early (leaving time to clean), unless they check out before
   the window anyway. A forced move may relax the guest's floor wishes when no room meets
   them, but never size or step-free access.
2. The guest explicitly asked to change rooms, and a suitable room is ready now that nobody
   else is planned into. Otherwise they stay, and the reply says no room is free.

Faults, even unsafe ones, are repaired where the guest is: practice day 3 graded a move after
a "burning smell" message as "moved for no reason". The guards refuse any other move.

Moves are planned BEFORE arrivals each tick (see main.HotelRunner.tick): a notice move has a
deadline now, while an arriving guest's tentative plan can change. Only rooms already given
away with a real /assign are off limits; rooms merely planned for future arrivals are allowed,
with a cost. A planned room is preferably taken from an arriving guest who still has another
option (counting the room the moved guest leaves, once the notice no longer blocks it).
Lesson from practice day 2: 205 and 405 were free all afternoon but tentatively planned for
later arrivals, so the guest in 105 was never moved and the inspection failed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hotel.actions import AssignAction, MoveCause
from hotel.domain.rules import DAY_END
from hotel.planning.assign import feasible_rooms
from hotel.planning.suitability import placement_cost, unfit_reason
from hotel.state.models import Booking, Room
from hotel.state.store import HotelState

CHECKOUT_MARGIN: float = 15.0  #: a guest due out this long before (window - clean) is not moved
COST_PLANNED_FOR_OTHER: float = 8.0  #: target is planned for an arrival who has other options
COST_LAST_OPTION: float = 40.0  #: target is the only room left for the arrival who planned it


@dataclass
class MovePlan:
    """Result of one move-planning pass."""

    actions: list[AssignAction] = field(default_factory=list)  #: moves to send now
    targets: frozenset[int] = frozenset()  #: rooms those moves go to (arrivals plan around)
    stuck: list[str] = field(default_factory=list)  #: notice moves with nowhere to go (alert)
    no_room_for: set[str] = field(default_factory=set)  #: move requests no room is free for


def plan_moves(state: HotelState, now: float) -> MovePlan:
    """Return the moves to make now, each with its cause and reason.

    Args:
        state: current hotel state (not modified).
        now: current hotel minute.
    """
    committed = {  # rooms already given to arriving guests with a real /assign
        b.assigned_room for b in state.bookings.values() if b.active and b.assigned_room
    }
    planned = {  # room -> arrival it is tentatively planned for (allowed, but costs more)
        b.hold: b for b in state.bookings.values() if b.active and b.hold is not None
    }
    blocked = state.policy.rooms_unavailable(now, DAY_END)  # rooms nobody may move into
    plan = MovePlan()
    used: set[int] = set()  # targets chosen in this pass
    moving: set[str] = set()  # guests already given a move in this pass

    def record(guest: Booking, target: Room, deadline: float, reason: str,
               cause: MoveCause, message_id: str | None) -> None:  # fmt: skip
        """Record the move of `guest` to `target`."""
        used.add(target.number)
        moving.add(guest.booking_id)
        plan.actions.append(
            AssignAction(
                booking_id=guest.booking_id,
                room=target.number,
                deadline=deadline,
                reason=reason,
                is_move=True,
                move_cause=cause,
                message_id=message_id,
            )
        )

    # 1. notice: guests in rooms that must be empty (inspection) or are closed
    for window, lead in state.policy.vacate_windows(now):
        for room_number in sorted(window.rooms):
            room = state.rooms.get(room_number)  # room that must be emptied
            guest = state.bookings.get(room.occupied_by or "") if room else None
            if guest is None or guest.booking_id in moving:
                continue
            leaves_by = guest.checkout_due  # guest may leave on their own in time
            if leaves_by is not None and leaves_by + lead + CHECKOUT_MARGIN <= window.start:
                continue
            reason = f"notice: room {room_number} must be empty ({window.reason})"
            excluded = committed | blocked | used  # rooms the guest cannot go to
            target = _best_target(state, now, guest, excluded, planned)
            if target is None:  # forced move: relax floor wishes before giving up
                target = _best_target(state, now, guest, excluded, planned, floor_wishes=False)
                reason += "; floor wish relaxed, no other room"
            if target is None:
                plan.stuck.append(f"{guest.booking_id} in {guest.room}: no suitable ready room")
                continue
            record(guest, target, window.start - lead, reason, MoveCause.NOTICE, None)

    # 2. guest asked to change rooms: only into a room nobody else needs
    for message in state.messages.values():
        analysis = message.analysis  # what the message meant
        guest = state.bookings.get(message.booking_id)  # who wrote it
        if analysis is None or not analysis.move_requested or message.replied:
            continue
        if guest is None or guest.room is None or guest.booking_id in moving:
            continue
        if message.message_id in state.moved_for:
            continue
        excluded = committed | blocked | used | set(planned)  # spare rooms only
        target = _best_target(state, now, guest, excluded, planned)
        if target is None:
            plan.no_room_for.add(message.message_id)
            continue
        reason = f"guest asked to change rooms ({message.message_id})"
        record(guest, target, message.deadline(), reason, MoveCause.GUEST_REQUEST,
               message.message_id)  # fmt: skip

    plan.targets = frozenset(used)
    return plan


def _best_target(
    state: HotelState,
    now: float,
    guest: Booking,
    excluded: set[int],
    planned: dict[int, Booking],
    floor_wishes: bool = True,
) -> Room | None:
    """Cheapest ready room that suits the guest and is not excluded.

    Uses the same placement cost as arrivals (no needless upgrade, keep floor 1 for step-free
    guests) plus a cost for taking a room tentatively planned for an arriving guest: small if
    that guest has another suitable room, large if it was their last option.
    """
    options = [
        room
        for room in state.rooms.values()
        if room.ready
        and room.number not in excluded
        and unfit_reason(guest, room, floor_wishes=floor_wishes) is None
    ]  # where the guest could go
    if not options:
        return None

    def cost(room: Room) -> float:
        """Placement cost, plus a penalty for disturbing an arrival's plan."""
        holder = planned.get(room.number)  # arrival this room is planned for, if any
        if holder is None:
            return placement_cost(guest, room)
        # plan B for the holder: any other suitable room nobody else has planned, including the
        # room the moving guest leaves (usable once the notice window no longer blocks it)
        vacated = frozenset({guest.room}) if guest.room is not None else frozenset()
        taken = (excluded | set(planned) | {room.number}) - vacated  # holder cannot use these;
        # the vacated room stays in: feasible_rooms checks the notice window at the holder's arrival
        others = feasible_rooms(state, holder, now, taken, vacated)
        penalty = COST_PLANNED_FOR_OTHER if others else COST_LAST_OPTION  # does it have a plan B
        return placement_cost(guest, room) + penalty

    return min(options, key=lambda r: (cost(r), r.number))
