"""Typed outputs of text understanding. Rules and LLM agents both return these models.

They are pydantic models so the same class validates LLM JSON and documents the schema
sent to the model. Topic and RoomType come from hotel.domain.rules (one source of truth).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from hotel.domain.rules import RoomType, Topic

Source = Literal["rules", "llm"]
"""Which implementation produced a result (shown in the decision log)."""


class RoomNeeds(BaseModel):
    """Room requirements read from a booking comment (in addition to the booking's fields)."""

    min_type: RoomType | None = None  #: smallest acceptable room type, if the comment raises it
    floor_min: int | None = None  #: lowest acceptable floor ("floor 3 or higher" -> 3)
    floor_max: int | None = None  #: highest acceptable floor ("nothing above the second" -> 2)
    step_free: bool = False  #: comment implies no stairs (wheelchair, crutches...) -> floor 1
    quiet: bool = False  #: soft wish for a quiet room
    note: str = ""  #: one-line explanation for the decision log
    source: Source = "rules"  #: who produced this
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)  #: how sure the reader is

    def is_empty(self) -> bool:
        """True when the comment changes nothing about the room."""
        return (
            self.min_type is None
            and self.floor_min is None
            and self.floor_max is None
            and not self.step_free
            and not self.quiet
        )


class MessageAnalysis(BaseModel):
    """What a guest message means and how to answer it."""

    topics: list[Topic]  #: every topic that applies (at least one)
    needs_repair: bool = False  #: something in the guest's room is broken -> send repair
    move_requested: bool = False  #: the guest explicitly asked to change rooms
    language: str = "en"  #: ISO code of the guest's language; the reply is written in it
    reply_text: str  #: the reply to send, in the guest's language
    source: Source = "rules"  #: who produced this
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)  #: how sure the reader is

    @property
    def is_safety(self) -> bool:
        """True when someone could get hurt (30-minute reply deadline, escalate)."""
        return Topic.SAFETY in self.topics


class TimeWindow(BaseModel):
    """Rooms affected between two hotel times ("HH:MM")."""

    rooms: list[int]  #: room numbers concerned
    start: str  #: start of the window, "HH:MM"
    end: str  #: end of the window, "HH:MM"


class CleanerWindow(BaseModel):
    """Cleaner capacity different from normal between two hotel times."""

    cleaners: int = Field(ge=0)  #: cleaners available in the window
    start: str  #: "HH:MM"
    end: str  #: "HH:MM"


class NoticeGoal(BaseModel):
    """A notice translated into fixed policy building blocks the planners understand."""

    require_empty_clean: list[TimeWindow] = []  #: rooms that must be empty AND clean in a window
    block_rooms: list[TimeWindow] = []  #: rooms no guest may be given in a window
    cleaner_capacity: list[CleanerWindow] = []  #: changed cleaner numbers in a window
    repair_unavailable: list[TimeWindow] = []  #: no repairs in these rooms (empty list = anywhere)
    deadline: str | None = None  #: the notice's deadline, "HH:MM"
    summary: str = ""  #: one-line explanation for the decision log
    understood: bool = True  #: False when the text fits none of the building blocks
    source: Source = "rules"  #: who produced this
