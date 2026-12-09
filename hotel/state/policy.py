"""Policy overrides: time windows that change the normal rules (set by the notice).

The notice is translated into these fixed building blocks (see cognition.schemas.NoticeGoal);
planners and guards read them, so a new kind of notice needs no new planner code.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from hotel.cognition.schemas import NoticeGoal, TimeWindow
from hotel.domain.rules import CLEAN_MINUTES, CLEANERS, DAY_END
from hotel.domain.timeparse import parse_optional


@dataclass(frozen=True)
class Window:
    """A set of rooms affected between two hotel minutes."""

    rooms: frozenset[int]  #: rooms concerned
    start: float  #: window start, hotel minute
    end: float  #: window end, hotel minute
    reason: str  #: why (shown in the decision log)

    def overlaps(self, start: float, end: float) -> bool:
        """True when [start, end) overlaps this window."""
        return start < self.end and self.start < end


@dataclass(frozen=True)
class CapacityWindow:
    """Number of cleaners available between two hotel minutes."""

    cleaners: int  #: cleaners available
    start: float  #: hotel minute
    end: float  #: hotel minute


@dataclass
class Policy:
    """All active overrides."""

    empty_clean: list[Window] = field(default_factory=list)
    """Rooms that must be empty and clean during the window (e.g. a safety inspection)."""
    blocked: list[Window] = field(default_factory=list)
    """Rooms no guest may be given during the window."""
    capacity: list[CapacityWindow] = field(default_factory=list)
    """Changed cleaner numbers."""
    repair_off: list[Window] = field(default_factory=list)
    """Windows when the repair person cannot work (in the listed rooms, or anywhere if empty)."""

    def apply_goal(self, goal: NoticeGoal, reason: str) -> list[str]:
        """Add the building blocks of a notice goal.

        Args:
            goal: the notice as building blocks.
            reason: short text naming the notice, for the decision log.

        Returns:
            Problems found (unreadable times); empty when everything was applied.
        """
        problems: list[str] = []  # what could not be applied

        def window(w: TimeWindow) -> Window | None:
            """Convert a schema window to minutes, or record a problem."""
            start, end = parse_optional(w.start), parse_optional(w.end)
            if start is None or end is None:
                problems.append(f"unreadable window {w.start}-{w.end}")
                return None
            return Window(frozenset(w.rooms), float(start), float(end), reason)

        for w in goal.require_empty_clean:
            if (converted := window(w)) is not None:
                self.empty_clean.append(converted)
        for w in goal.block_rooms:
            if (converted := window(w)) is not None:
                self.blocked.append(converted)
        for w in goal.repair_unavailable:
            if (converted := window(w)) is not None:
                self.repair_off.append(converted)
        for c in goal.cleaner_capacity:
            start, end = parse_optional(c.start), parse_optional(c.end)
            if start is None or end is None:
                problems.append(f"unreadable cleaner window {c.start}-{c.end}")
                continue
            self.capacity.append(CapacityWindow(c.cleaners, float(start), float(end)))
        return problems

    def rooms_unavailable(self, start: float, end: float = DAY_END) -> set[int]:
        """Rooms a guest staying over [start, end) may not be given."""
        unavailable: set[int] = set()  # union of all overlapping windows
        for w in (*self.empty_clean, *self.blocked):
            if w.overlaps(start, end):
                unavailable |= w.rooms
        return unavailable

    def cleaners_at(self, minute: float) -> int:
        """Cleaners available at a hotel minute (the normal number unless overridden)."""
        for c in self.capacity:
            if c.start <= minute < c.end:
                return c.cleaners
        return CLEANERS

    def repair_allowed(self, room: int, minute: float) -> bool:
        """False when a window forbids repairs in that room at that minute."""
        return not any(
            (not w.rooms or room in w.rooms) and w.start <= minute < w.end for w in self.repair_off
        )

    def vacate_windows(self, now: float) -> list[tuple[Window, float]]:
        """Windows not ended yet whose rooms must have no guest, with the lead time needed.

        Empty-and-clean rooms need CLEAN_MINUTES of lead (the move leaves the room dirty);
        closed rooms only need to be empty when the window starts.
        """
        return [(w, CLEAN_MINUTES) for w in self.empty_clean if w.end > now] + [
            (w, 0.0) for w in self.blocked if w.end > now
        ]

    def rooms_to_vacate(self, now: float) -> set[int]:
        """Rooms a notice requires to be emptied (the only notice reason to move a guest)."""
        rooms: set[int] = set()  # union of the windows
        for window, _lead in self.vacate_windows(now):
            rooms |= window.rooms
        return rooms

    def empty_clean_targets(self, now: float) -> list[Window]:
        """Empty-and-clean windows that have not ended yet."""
        return [w for w in self.empty_clean if w.end > now]
