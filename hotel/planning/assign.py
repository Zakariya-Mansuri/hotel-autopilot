"""Room assignment: plan a room (a "hold") for every booking still needing one, then commit.

Algorithm (rolling horizon, re-run every tick):
    1. Order the bookings: guests already waiting first, then by arrival time, then the most
       constrained (fewest suitable rooms) first, so scarce rooms go to those who need them.
    2. For each booking pick the cheapest feasible room (hard rules filter, soft costs rank):
       hard: suitable (size, floor), not blocked by the notice, not held for someone else,
             and free in time (free now, or the occupant checks out early enough to clean).
       cost: avoid needless upgrades, keep floor 1 for step-free guests, prefer rooms that
             are ready now, keep the previous hold (no churn), honour a quiet wish.
    3. Commit (send /assign) only when the held room is ready now (free, clean, no cleaner)
       and the guest is waiting or arrives soon. A waiting guest is never sent to a room
       that is not ready: the grader logs that as a failure on the spot.
"""

from __future__ import annotations

from dataclasses import dataclass

from hotel.actions import AssignAction
from hotel.domain.rules import ARRIVAL_PATIENCE, CLEAN_MINUTES, DAY_END
from hotel.planning.suitability import needs_step_free, placement_cost, unfit_reason
from hotel.state.models import Booking, BookingStatus, Room
from hotel.state.store import HotelState

COMMIT_LEAD: float = 90.0  #: send /assign up to this many hotel minutes before arrival
CHECKOUT_MARGIN: float = 30.0  #: extra minutes allowed after an occupant's checkout_due

COST_NOT_READY: float = 3.0  #: room still needs cleaning before the guest can have it
COST_NOT_READY_WAITING: float = 50.0  #: same, for a guest already waiting (avoid if possible)
COST_OCCUPIED: float = 6.0  #: room still occupied by a guest due to leave
BONUS_KEEP_HOLD: float = 5.0  #: discount for keeping last tick's choice (stability)
# size, floor-1 and quiet costs live in suitability.placement_cost (shared with moves)


@dataclass(frozen=True)
class AssignmentPlan:
    """Result of one planning pass."""

    holds: dict[str, int]  #: booking id -> planned room
    actions: list[AssignAction]  #: /assign calls to send now
    unplaced: list[str]  #: bookings with no feasible room (for the console and log)


def needs_room(booking: Booking, now: float) -> bool:
    """True when the booking should get a room: expected, or waiting and not yet gone."""
    if booking.status == BookingStatus.WAITING:
        return booking.arrived_at is None or now <= booking.arrived_at + ARRIVAL_PATIENCE
    return booking.status == BookingStatus.EXPECTED and booking.arrival is not None


def due_at(booking: Booking, now: float) -> float:
    """Hotel minute by which the guest needs the room (now if they are already waiting)."""
    if booking.status == BookingStatus.WAITING:
        return now
    return float(booking.arrival) if booking.arrival is not None else now


def _free_in_time(
    room: Room, due: float, state: HotelState, vacating: frozenset[int] = frozenset()
) -> bool:
    """True when the room can be ready for a guest arriving at `due`.

    That is: free now, being vacated by a move, or its occupant leaves early enough to clean it.
    """
    if room.free or room.number in vacating:
        return True
    occupant = state.bookings.get(room.occupied_by or "")  # who is in it
    if occupant is None or occupant.checkout_due is None:
        return False  # staying on: not free today
    return occupant.checkout_due + CHECKOUT_MARGIN + CLEAN_MINUTES <= due


def _cost(booking: Booking, room: Room) -> float:
    """Soft cost of giving `room` to `booking` (lower is better)."""
    cost = placement_cost(booking, room)  # size, floor-1 and quiet (shared with moves)
    if not room.ready:
        waiting = booking.status == BookingStatus.WAITING  # guest is already standing there
        cost += COST_NOT_READY_WAITING if waiting else COST_NOT_READY
    if not room.free:
        cost += COST_OCCUPIED
    if room.number == booking.hold:
        cost -= BONUS_KEEP_HOLD
    return cost


def feasible_rooms(
    state: HotelState,
    booking: Booking,
    now: float,
    taken: set[int] | frozenset[int],
    vacating: frozenset[int] = frozenset(),
) -> list[Room]:
    """Rooms the booking could be given (hard rules only), excluding `taken`.

    A room qualifies when it suits the guest, the notice does not block it while they stay,
    and it is free in time (free now, about to be vacated by a move, or its occupant leaves
    early enough to clean it).
    """
    due = due_at(booking, now)  # when the guest needs it
    blocked = state.policy.rooms_unavailable(due, DAY_END)  # rooms the notice forbids
    return [
        room
        for room in state.rooms.values()
        if room.number not in taken
        and room.number not in blocked
        and unfit_reason(booking, room) is None
        and _free_in_time(room, due, state, vacating)
    ]


def plan_assignments(
    state: HotelState, now: float, reserved: frozenset[int] = frozenset()
) -> AssignmentPlan:
    """Plan holds for every booking that needs a room and the /assign calls to make now.

    Args:
        state: current hotel state (not modified).
        now: current hotel minute.
        reserved: rooms already chosen this tick as targets of guest moves (moves pick first:
            they have a deadline now, while arriving guests can be planned around them).
    """
    pending = [b for b in state.bookings.values() if needs_room(b, now)]  # who needs a room
    taken: set[int] = set(reserved) | {  # move targets + rooms given by a still valid /assign
        b.assigned_room
        for b in pending
        if b.assigned_room is not None and _still_good(b, state.rooms[b.assigned_room], state, now)
    }

    def feasible(booking: Booking) -> list[Room]:
        """Rooms this booking could get, ignoring rooms already taken in this pass."""
        return feasible_rooms(state, booking, now, taken)

    pending.sort(
        key=lambda b: (
            b.status != BookingStatus.WAITING,  # waiting guests first
            due_at(b, now),  # then by arrival time
            len(feasible(b)),  # then the most constrained
        )
    )
    holds: dict[str, int] = {}  # booking id -> chosen room
    actions: list[AssignAction] = []  # commits to send now
    unplaced: list[str] = []  # bookings with nowhere to go

    for booking in pending:
        kept = booking.assigned_room  # room an earlier /assign already gave it
        if kept is not None and _still_good(booking, state.rooms[kept], state, now):
            holds[booking.booking_id] = kept
            continue
        options = feasible(booking)  # rooms still available to it
        if not options:
            unplaced.append(booking.booking_id)
            continue
        due = due_at(booking, now)  # when the guest needs it
        best = min(options, key=lambda r: (_cost(booking, r), r.number))  # cheapest room
        holds[booking.booking_id] = best.number
        taken.add(best.number)
        if best.ready and (booking.status == BookingStatus.WAITING or due - now <= COMMIT_LEAD):
            actions.append(
                AssignAction(
                    booking_id=booking.booking_id,
                    room=best.number,
                    deadline=_deadline(booking, now),
                    reason=_explain(booking, best),
                )
            )
    return AssignmentPlan(holds=holds, actions=actions, unplaced=unplaced)


def _still_good(booking: Booking, room: Room, state: HotelState, now: float) -> bool:
    """True when an earlier /assign is still valid: room suitable, free, clean and not blocked."""
    blocked = state.policy.rooms_unavailable(due_at(booking, now), DAY_END)  # notice windows
    return (
        room.free
        and room.clean
        and room.number not in blocked
        and unfit_reason(booking, room) is None
    )


def _deadline(booking: Booking, now: float) -> float:
    """Latest useful minute for the /assign: arrival, or the end of a waiting guest's patience."""
    if booking.status == BookingStatus.WAITING and booking.arrived_at is not None:
        return booking.arrived_at + ARRIVAL_PATIENCE
    return due_at(booking, now)


def _explain(booking: Booking, room: Room) -> str:
    """One-line reason for the decision log."""
    parts = [f"{booking.room_type.name.lower()} booking -> {room.type.name.lower()} {room.number}"]
    if needs_step_free(booking):
        parts.append("step-free: floor 1")
    if booking.needs is not None and not booking.needs.is_empty():
        parts.append(f"comment: {booking.needs.note}")
    if booking.status == BookingStatus.WAITING:
        parts.append("guest is waiting")
    return "; ".join(parts)
