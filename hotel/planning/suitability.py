"""Whether a room suits a booking: size, step-free floor and comment requirements.

Used by the assign planner (to choose) and by the guards (to refuse), so both always agree.
"""

from __future__ import annotations

from hotel.domain.rules import STEP_FREE_FLOOR, RoomType
from hotel.state.models import Booking, Room


def required_type(booking: Booking) -> RoomType:
    """Smallest room type the guest may get: the booked type, raised by the comment if needed."""
    if booking.needs is not None and booking.needs.min_type is not None:
        return max(booking.room_type, booking.needs.min_type)
    return booking.room_type


def needs_step_free(booking: Booking) -> bool:
    """True when the guest must be on floor 1 (booking flag or what the comment says)."""
    return booking.step_free or (booking.needs is not None and booking.needs.step_free)


COST_UPGRADE: float = 10.0  #: per size step bigger than needed (bigger rooms are scarce)
COST_FLOOR1_WASTED: float = 4.0  #: floor-1 room given to a guest who does not need it
COST_NOT_QUIET: float = 1.0  #: per floor below the top for a guest who wants quiet
TOP_FLOOR: int = 4  #: quietest floor (furthest from the street)


def placement_cost(booking: Booking, room: Room) -> float:
    """Long-term cost of putting this guest in this room (lower is better).

    Shared by the assign planner and the move planner so both protect scarce rooms the same
    way: no needless upgrades (family rooms are few) and floor-1 rooms kept for guests who
    need step-free access. Only call it for rooms where unfit_reason() is None.
    """
    cost = COST_UPGRADE * (room.type - required_type(booking))  # needless extra size
    if room.floor == STEP_FREE_FLOOR and not needs_step_free(booking):
        cost += COST_FLOOR1_WASTED
    if booking.needs is not None and booking.needs.quiet:
        cost += COST_NOT_QUIET * (TOP_FLOOR - room.floor)
    return cost


def unfit_reason(booking: Booking, room: Room, *, floor_wishes: bool = True) -> str | None:
    """Why the room does not suit the booking, or None when it does.

    Checks only the guest's requirements; availability (free, clean, held) is checked elsewhere.
    Size and step-free access are hard rules. The floor limits from a comment ("nothing above
    the second floor") are wishes: a forced notice move may pass floor_wishes=False to relax
    them when no room meets them.
    """
    needed = required_type(booking)  # smallest acceptable size
    if room.type < needed:
        return f"room {room.number} is {room.type.name.lower()}, guest needs {needed.name.lower()}"
    if needs_step_free(booking) and room.floor != STEP_FREE_FLOOR:
        return (
            f"guest needs step-free access (floor 1), room {room.number} is on floor {room.floor}"
        )
    needs = booking.needs  # comment requirements, if read
    if needs is not None and floor_wishes:
        if needs.floor_max is not None and room.floor > needs.floor_max:
            return f"guest asked for floor {needs.floor_max} or lower, room is on {room.floor}"
        if needs.floor_min is not None and room.floor < needs.floor_min:
            return f"guest asked for floor {needs.floor_min} or higher, room is on {room.floor}"
    return None
