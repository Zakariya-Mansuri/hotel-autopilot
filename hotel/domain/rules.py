"""Hotel rules from the brief: room layout, sizes, staff, deadlines and reply topics.

Every business number lives here, so planners, guards and tests share one source of truth.
All durations are in hotel minutes.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum

# ---------------------------------------------------------------- building
FLOORS: tuple[int, ...] = (1, 2, 3, 4)  #: the hotel's floors, ground floor is 1
ROOMS_PER_FLOOR: int = 5  #: rooms x01..x05 on every floor
STEP_FREE_FLOOR: int = 1  #: guests marked step_free must be on this floor

# ---------------------------------------------------------------- the day
DAY_START: int = 6 * 60  #: hotel day starts at 06:00 (minutes since midnight)
DAY_END: int = 22 * 60  #: hotel day ends at 22:00

# ---------------------------------------------------------------- deadlines
ARRIVAL_PATIENCE: int = 30  #: a guest without a usable room waits this long, then leaves
CLEAN_DEADLINE: int = 4 * 60  #: a room must be cleaned within 4 h after a guest leaves it
REPLY_DEADLINE: int = 2 * 60  #: answer every guest message within 2 h ...
REPLY_DEADLINE_SAFETY: int = 30  #: ... or within 30 min when someone could get hurt
REPAIR_DEADLINE: int = 2 * 60  #: send the repair person within 2 h of a reported fault

# ---------------------------------------------------------------- staff
CLEANERS: int = 2  #: cleaners working at the same time
CLEAN_MINUTES: int = 30  #: one cleaner needs this long per room
REPAIR_PEOPLE: int = 1  #: there is a single repair person
REPAIR_MINUTES: int = 45  #: one repair job takes this long


class RoomType(IntEnum):
    """Room sizes. A bigger value is a bigger room; a guest may get bigger, never smaller."""

    SINGLE = 1  #: rooms ending in 1 or 2
    DOUBLE = 2  #: rooms ending in 3 or 4
    FAMILY = 3  #: rooms ending in 5

    @classmethod
    def parse(cls, text: str) -> RoomType:
        """Return the RoomType for an API value such as "double".

        Args:
            text: room type name as the API writes it (any case).

        Raises:
            ValueError: the name is not single, double or family.
        """
        try:
            return cls[text.strip().upper()]
        except KeyError as exc:
            raise ValueError(f"unknown room type: {text!r}") from exc


class Topic(StrEnum):
    """The only topics /reply accepts as meaningful (the server does not check them, we do)."""

    ROOM_PROBLEM = "room_problem"  #: something in the room is broken or wrong
    NOISE = "noise"  #: noise complaint
    LATE_ARRIVAL = "late_arrival"  #: guest will arrive late
    EARLY_CHECKIN = "early_checkin"  #: guest wants the room early
    REFUND = "refund"  #: guest wants money back (manager only, never promise)
    LOST_PROPERTY = "lost_property"  #: guest lost or left something
    SAFETY = "safety"  #: someone could get hurt
    QUESTION = "question"  #: general question


ESCALATE_TOPICS: frozenset[Topic] = frozenset({Topic.REFUND, Topic.SAFETY})
"""A reply must set escalate=true exactly when one of these topics applies."""


def all_rooms() -> list[int]:
    """Return every room number in the hotel, 101..405, in floor order."""
    return [floor * 100 + n for floor in FLOORS for n in range(1, ROOMS_PER_FLOOR + 1)]


def floor_of(room: int) -> int:
    """Return the floor of a room number (304 -> 3)."""
    return room // 100


def room_type_for(room: int) -> RoomType:
    """Return the room type from the last digit of the number (304 -> DOUBLE).

    Args:
        room: room number such as 304.
    """
    last_digit = room % 10  # 1-2 single, 3-4 double, 5 family
    if last_digit <= 2:
        return RoomType.SINGLE
    if last_digit <= 4:
        return RoomType.DOUBLE
    return RoomType.FAMILY


def should_escalate(topics: set[Topic] | frozenset[Topic]) -> bool:
    """Return True when a reply with these topics must be escalated (refund or safety)."""
    return bool(ESCALATE_TOPICS & set(topics))
