"""Actions the program can take: one class per write endpoint.

Planners propose actions, guards check them, the executor sends them. Every action carries
a reason (why it was proposed) and a deadline (hotel minute it is due), which orders the queue.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class MoveCause(StrEnum):
    """The only two reasons a staying guest may be moved (checked again by the guards).

    Lesson from practice day 3: moving a guest because of a fault ("burning smell") was graded
    "moved for no reason". A fault is repaired where the guest is.
    """

    NOTICE = "notice"  #: a notice (inspector, authority...) needs the room empty or closed
    GUEST_REQUEST = "guest_request"  #: the guest explicitly asked to change rooms


@dataclass(frozen=True)
class AssignAction:
    """POST /assign: give a booking a room, or move a guest who is staying."""

    booking_id: str  #: the booking to place
    room: int  #: target room
    deadline: float  #: hotel minute it must be done by
    reason: str  #: why (decision log; moves must have a real reason)
    is_move: bool = False  #: True when the guest is already staying (the old room turns dirty)
    move_cause: MoveCause | None = None  #: why a staying guest is moved (required for a move)
    message_id: str | None = None  #: for a guest-request move: the message that asked for it

    @property
    def key(self) -> tuple[str, str]:
        """Identity used to avoid sending the same thing twice at once."""
        return ("assign", self.booking_id)


@dataclass(frozen=True)
class CleanAction:
    """POST /clean: send a cleaner (30 min)."""

    room: int  #: room to clean
    deadline: float  #: hotel minute the cleaner must start by
    reason: str  #: why now

    @property
    def key(self) -> tuple[str, str]:
        """Identity used to avoid sending the same thing twice at once."""
        return ("clean", str(self.room))


@dataclass(frozen=True)
class RepairAction:
    """POST /repair: send the repair person (45 min)."""

    room: int  #: room with the fault
    deadline: float  #: hotel minute the repair person must be sent by
    reason: str  #: the fault and the message that reported it

    @property
    def key(self) -> tuple[str, str]:
        """Identity used to avoid sending the same thing twice at once."""
        return ("repair", str(self.room))


@dataclass(frozen=True)
class ReplyAction:
    """POST /reply: answer a guest message (once only)."""

    message_id: str  #: message being answered
    text: str  #: reply text in the guest's language
    topics: tuple[str, ...]  #: every topic that applies (values of domain.rules.Topic)
    escalate: bool  #: computed by code: refund or safety
    deadline: float  #: hotel minute the reply is due
    reason: str  #: summary for the decision log

    @property
    def key(self) -> tuple[str, str]:
        """Identity used to avoid sending the same thing twice at once."""
        return ("reply", self.message_id)


Action = AssignAction | CleanAction | RepairAction | ReplyAction
"""Any action the executor can send."""
