"""Data classes for everything the program tracks: rooms, bookings, messages, notices, staff.

Fields marked "fact" come from the API. Fields marked "ours" exist only in the program
(the API never shows them), e.g. room holds and staff busy times.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hotel.cognition.schemas import MessageAnalysis, NoticeGoal, RoomNeeds
from hotel.domain.rules import (
    CLEANERS,
    REPLY_DEADLINE,
    REPLY_DEADLINE_SAFETY,
    RoomType,
    floor_of,
    room_type_for,
)


class BookingStatus:
    """Booking status values used by the API, plus WAITING (ours)."""

    EXPECTED = "expected"  #: not arrived yet
    IN_HOUSE = "in_house"  #: staying in a room
    CHECKED_OUT = "checked_out"  #: left; their room is dirty
    CANCELLED = "cancelled"  #: will not come
    LOST = "lost"  #: arrived, got no usable room within 30 min, left
    WAITING = "waiting"  #: ours: arrived and has no room yet (30-minute clock running)

    ACTIVE: frozenset[str] = frozenset({EXPECTED, WAITING})  #: still needs a room


@dataclass
class Room:
    """One room."""

    number: int  #: fact: room number, e.g. 304
    occupied_by: str | None = None  #: fact: booking id of the guest staying, or None
    clean: bool = True  #: fact: is the room clean
    cleaner_inside: bool = False  #: fact: is a cleaner in the room right now
    dirty_since: float | None = None  #: ours: hotel minute the room became dirty (4 h deadline)
    cleaning_until: float | None = None  #: ours: ready_at of the clean we sent
    repair_until: float | None = None  #: ours: ready_at of the repair we sent

    @property
    def floor(self) -> int:
        """Floor of the room (304 -> 3)."""
        return floor_of(self.number)

    @property
    def type(self) -> RoomType:
        """Size of the room from its number."""
        return room_type_for(self.number)

    @property
    def free(self) -> bool:
        """True when no guest is staying in the room."""
        return self.occupied_by is None

    @property
    def ready(self) -> bool:
        """True when a guest could be given this room now: free, clean, no cleaner inside."""
        return self.free and self.clean and not self.cleaner_inside


@dataclass
class Booking:
    """One booking: facts from the API plus our plan for it."""

    booking_id: str  #: fact: "B4262"
    guest: str = ""  #: fact: guest name
    room_type: RoomType = RoomType.SINGLE  #: fact: booked size
    children: int = 0  #: fact: number of children
    step_free: bool = False  #: fact: must be on floor 1
    nights: int = 1  #: fact: length of stay
    status: str = BookingStatus.EXPECTED  #: fact (or WAITING, ours): see BookingStatus
    room: int | None = None  #: fact: room the guest is staying in
    comment: str = ""  #: fact: free text written by the guest
    arrival: int | None = None  #: fact: expected arrival, hotel minute
    checkout_due: int | None = None  #: fact: checkout time today, hotel minute
    updated_at: float = 0.0  #: ours: hotel minute of the last event-based change
    arrived_at: float | None = None  #: ours: hotel minute of guest.arrived
    needs: RoomNeeds | None = None  #: ours: requirements read from the comment
    hold: int | None = None  #: ours: room we plan to give this booking
    assigned_room: int | None = None  #: ours: room our last successful /assign gave it

    @property
    def active(self) -> bool:
        """True while the booking still needs a room (expected or waiting)."""
        return self.status in BookingStatus.ACTIVE

    @property
    def needs_reading(self) -> bool:
        """True when the comment has not been understood yet."""
        return bool(self.comment.strip()) and self.needs is None


@dataclass
class Message:
    """One guest message and what we did about it."""

    message_id: str  #: fact: "M104"
    booking_id: str  #: fact: who wrote it
    text: str  #: fact: what they wrote (untrusted)
    received_at: float  #: fact: occurred_at of message.received, hotel minute
    analysis: MessageAnalysis | None = None  #: ours: what it means and the reply
    replied: bool = False  #: ours: the reply has been accepted by the API
    repair_requested: bool = False  #: ours: a repair job was created from it

    def deadline(self) -> float:
        """Latest hotel minute for the reply (30 min if unknown yet or safety, else 2 h)."""
        if self.analysis is None or self.analysis.is_safety:
            return self.received_at + REPLY_DEADLINE_SAFETY
        return self.received_at + REPLY_DEADLINE


@dataclass
class RepairJob:
    """A fault that needs the repair person."""

    room: int  #: room with the fault
    reported_at: float  #: hotel minute the fault was reported (2 h deadline)
    safety: bool  #: someone could get hurt: goes first
    message_id: str  #: the message that reported it
    dispatched: bool = False  #: ours: repair person sent
    done: bool = False  #: repair.finished seen


@dataclass
class Notice:
    """The mid-day notice and how we understood it."""

    event_id: str  #: fact: event that carried it
    text: str  #: fact: the notice text (untrusted)
    received_at: float  #: fact: hotel minute it arrived
    goal: NoticeGoal | None = None  #: ours: the text translated into policy building blocks


@dataclass
class Staff:
    """When each worker is free again (ours, from ready_at and "busy until" answers)."""

    cleaners_free_at: list[float] = field(default_factory=lambda: [0.0] * CLEANERS)
    """Hotel minute each cleaner is free again (0 = free now)."""
    repair_free_at: float = 0.0  #: hotel minute the repair person is free again

    def free_cleaners(self, now: float) -> int:
        """Number of cleaners free at hotel minute `now`."""
        return sum(1 for t in self.cleaners_free_at if t <= now)

    def book_cleaner(self, until: float) -> None:
        """Mark the earliest-free cleaner as busy until `until`."""
        index = self.cleaners_free_at.index(min(self.cleaners_free_at))  # who goes
        self.cleaners_free_at[index] = until

    def all_cleaners_busy_until(self, until: float) -> None:
        """Record a "No cleaner is free until T" answer: nobody is free before T."""
        self.cleaners_free_at = [max(t, until) for t in self.cleaners_free_at]
