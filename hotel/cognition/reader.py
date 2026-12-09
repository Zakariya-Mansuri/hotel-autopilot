"""The TextReader interface and its rule-based implementation.

The orchestrator only talks to a TextReader. RuleReader (keyword rules) is always available;
the LLM reader added later implements the same three methods and falls back to RuleReader
when the model is slow, down or returns something invalid.
"""

from __future__ import annotations

from typing import Protocol

from hotel.cognition import fallbacks
from hotel.cognition.schemas import MessageAnalysis, NoticeGoal, RoomNeeds
from hotel.state.models import Booking, Message, Notice
from hotel.state.store import HotelState


class TextReader(Protocol):
    """Turns the three kinds of free text into typed results."""

    async def read_comment(self, booking: Booking) -> RoomNeeds:
        """Read a booking comment into room requirements."""
        ...

    async def read_message(
        self, message: Message, booking: Booking | None, state: HotelState
    ) -> MessageAnalysis:
        """Read a guest message into topics, actions and a reply in the guest's language."""
        ...

    async def read_notice(self, notice: Notice, state: HotelState) -> NoticeGoal:
        """Read the notice into policy building blocks."""
        ...


class RuleReader:
    """TextReader built on keyword rules and reply templates (no network, instant)."""

    async def read_comment(self, booking: Booking) -> RoomNeeds:
        """Read a booking comment with keyword rules."""
        return fallbacks.read_comment(booking.comment, booking.room_type)

    async def read_message(
        self, message: Message, booking: Booking | None, state: HotelState
    ) -> MessageAnalysis:
        """Classify a message with keyword rules and a templated reply."""
        return fallbacks.read_message(message.text)

    async def read_notice(self, notice: Notice, state: HotelState) -> NoticeGoal:
        """Match the notice against known patterns."""
        return fallbacks.read_notice(notice.text)
