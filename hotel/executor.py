"""The executor: checks and sends actions, then updates the state from each result.

Level-triggered design: planners re-propose everything that still needs doing on every tick,
so a failed call is simply proposed again next tick. The executor only has to
    - run the guards right before sending (the state may have changed),
    - never send the same action twice at once (in-flight keys),
    - pause an action briefly after a failure (cooldown), and give up after repeated bugs,
    - apply what a result means to the state immediately (so the next tick sees it).

A 409 after a 503 often proves our earlier call worked: "A cleaner is already in that room"
or "This message already has a reply" are treated as success.
"""

from __future__ import annotations

import asyncio
import time

from hotel import guards
from hotel.actions import Action, AssignAction, CleanAction, RepairAction, ReplyAction
from hotel.api.catalog import ALREADY_REPLIED, CLEANER_ALREADY_IN_ROOM, COULD_NOT_MOVE
from hotel.api.client import HotelApi
from hotel.api.results import ApiResult, ResultKind
from hotel.cognition.fallbacks import safe_reply
from hotel.decision_log import DecisionLog
from hotel.domain.clock import HotelClock
from hotel.domain.rules import CLEAN_MINUTES, REPAIR_MINUTES, Topic
from hotel.domain.timeparse import parse_optional
from hotel.state.models import BookingStatus
from hotel.state.store import HotelState

COOLDOWN_TRANSIENT: float = 1.0  #: real seconds before retrying after a 503 / timeout
COOLDOWN_ERROR: float = 5.0  #: real seconds before retrying after an unexpected answer
MAX_ERRORS: int = 3  #: unexpected answers for one action before giving up on it
MAX_TASKS: int = 8  #: most actions being sent at the same time


class Executor:
    """Sends actions and turns results into state changes."""

    def __init__(
        self, api: HotelApi, state: HotelState, clock: HotelClock, decisions: DecisionLog
    ) -> None:
        """Create an executor working on the given state."""
        self._api = api  # the hotel API
        self._state = state  # the shared hotel state
        self._clock = clock  # hotel time
        self._log = decisions  # decision log
        self._in_flight: set[tuple[str, str]] = set()  # actions being sent right now
        self._cooldown: dict[tuple[str, str], float] = {}  # key -> real time it may retry
        self._errors: dict[tuple[str, str], int] = {}  # key -> unexpected answers so far
        self._given_up: set[tuple[str, str]] = set()  # actions abandoned after repeated bugs
        self._last_refusal: dict[tuple[str, str], str] = {}  # key -> last logged refusal
        self._tasks: set[asyncio.Task[None]] = set()  # running send tasks (kept referenced)

    @property
    def busy(self) -> int:
        """Number of actions being sent right now."""
        return len(self._in_flight)

    def dispatch(self, actions: list[Action]) -> None:
        """Check and start sending the given actions, most urgent first.

        Args:
            actions: everything the planners propose this tick.
        """
        now = self._clock.now()  # hotel minute
        real = time.monotonic()  # for cooldowns
        for action in sorted(actions, key=lambda a: a.deadline):
            key = action.key  # identity of the action
            if key in self._in_flight or key in self._given_up or self._cooldown.get(key, 0) > real:
                continue
            if len(self._in_flight) >= MAX_TASKS:
                break
            problems = guards.check(action, self._state, now)  # last check before sending
            if problems:
                self._refused(action, problems)
                continue
            self._last_refusal.pop(key, None)
            self._in_flight.add(key)
            task = asyncio.create_task(self._send(action))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """Wait for every send in progress to finish."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def _refused(self, action: Action, problems: list[str]) -> None:
        """Log a guard refusal once per distinct reason (planners re-propose every tick)."""
        text = "; ".join(problems)  # all reasons together
        if self._last_refusal.get(action.key) != text:
            self._last_refusal[action.key] = text
            self._log.write("refused", f"{_describe(action)}: {text}", action=action)

    # ------------------------------------------------------------------ sending
    async def _send(self, action: Action) -> None:
        """Send one action and apply its result."""
        try:
            result = await self._call(action)
            self._apply(action, result)
        finally:
            self._in_flight.discard(action.key)

    async def _call(self, action: Action) -> ApiResult:
        """Make the API call for an action."""
        if isinstance(action, AssignAction):
            return await self._api.assign(action.booking_id, action.room)
        if isinstance(action, CleanAction):
            return await self._api.clean(action.room)
        if isinstance(action, RepairAction):
            return await self._api.repair(action.room)
        return await self._api.reply(
            action.message_id, action.text, list(action.topics), action.escalate
        )

    # ------------------------------------------------------------------ results
    def _apply(self, action: Action, result: ApiResult) -> None:
        """Update state from a result and log it."""
        key = action.key  # identity of the action
        kind = result.kind  # what the answer means
        description = _describe(action)  # for the log
        if kind is ResultKind.OK:
            self._on_success(action, result)
            self._errors.pop(key, None)
            self._log.write("sent", f"{description} ({action.reason})", result=result.body)
            return
        if kind is ResultKind.TRANSIENT:
            self._cooldown[key] = time.monotonic() + COOLDOWN_TRANSIENT
            self._log.write("retry", f"{description}: {result.message}")
            return
        if kind is ResultKind.BUSY and result.busy_until is not None:
            if isinstance(action, CleanAction):
                self._state.staff.all_cleaners_busy_until(result.busy_until)
            elif isinstance(action, RepairAction):
                self._state.staff.repair_free_at = float(result.busy_until)
            self._log.write("busy", f"{description}: {result.message}")
            return
        if kind is ResultKind.CONFLICT and self._conflict_means_done(action, result):
            self._log.write("sent", f"{description} (earlier call had worked: {result.message})")
            return
        if kind is ResultKind.DAY_OVER:
            self._state.day_over = True
            return
        if kind is ResultKind.AUTH:
            self._state.alerts.append("hotel API key refused")
            self._state.day_over = True
            self._log.write("alert", "hotel API key refused: stopping")
            return
        self._on_error(action, result)

    def _on_success(self, action: Action, result: ApiResult) -> None:
        """Apply the effect of a successful action to the state right away."""
        state = self._state  # shorthand
        now = self._clock.now()  # hotel minute
        ready_at = parse_optional(result.body.get("ready_at"))  # for clean / repair
        if isinstance(action, AssignAction):
            booking = state.bookings[action.booking_id]
            booking.assigned_room = action.room
            booking.hold = action.room
            if action.is_move and booking.room is not None:
                old = state.rooms[booking.room]  # room the guest leaves
                old.occupied_by, old.clean, old.dirty_since = None, False, now
            if action.is_move or booking.status == BookingStatus.WAITING:
                state.rooms[action.room].occupied_by = booking.booking_id
                booking.room = action.room
                booking.status = BookingStatus.IN_HOUSE
            if action.message_id:
                state.moved_for.add(action.message_id)
        elif isinstance(action, CleanAction):
            until = float(ready_at) if ready_at is not None else now + CLEAN_MINUTES
            room = state.rooms[action.room]
            room.cleaner_inside, room.cleaning_until = True, until
            state.staff.book_cleaner(until)
        elif isinstance(action, RepairAction):
            until = float(ready_at) if ready_at is not None else now + REPAIR_MINUTES
            for job in state.repairs:
                if job.room == action.room and not job.done:
                    job.dispatched = True
            state.staff.repair_free_at = until
            state.rooms[action.room].repair_until = until
        else:
            state.messages[action.message_id].replied = True

    def _conflict_means_done(self, action: Action, result: ApiResult) -> bool:
        """Handle 409s that prove the goal is already reached. Returns True if handled."""
        message = result.message  # the server's sentence
        if isinstance(action, ReplyAction) and message.startswith(ALREADY_REPLIED):
            self._state.messages[action.message_id].replied = True
            return True
        if isinstance(action, CleanAction) and message.startswith(CLEANER_ALREADY_IN_ROOM):
            room = self._state.rooms[action.room]
            room.cleaner_inside = True
            room.cleaning_until = self._clock.now() + CLEAN_MINUTES
            return True
        if isinstance(action, AssignAction) and message.startswith(COULD_NOT_MOVE):
            self._state.rooms[action.room].clean = False  # our view was wrong: it is dirty
            self._cooldown[action.key] = time.monotonic() + COOLDOWN_TRANSIENT
            self._log.write("failed", f"{_describe(action)}: {message}")
            return True
        return False

    def _on_error(self, action: Action, result: ApiResult) -> None:
        """Unexpected answer (our bug or an unknown response): cool down, give up after 3."""
        key = action.key  # identity of the action
        self._errors[key] = self._errors.get(key, 0) + 1
        self._cooldown[key] = time.monotonic() + COOLDOWN_ERROR
        detail = f"{_describe(action)}: {result.kind.value} {result.status} {result.message}"
        self._log.write("failed", detail, body=result.body)
        if isinstance(action, ReplyAction) and result.kind is ResultKind.INVALID:
            analysis = self._state.messages[action.message_id].analysis  # fix the reply text
            if analysis is not None:
                topics = {Topic(t) for t in action.topics}  # keep the topics
                analysis.reply_text = safe_reply(
                    topics, analysis.language, repair=analysis.needs_repair
                )
        if self._errors[key] >= MAX_ERRORS:
            self._given_up.add(key)
            self._state.alerts.append(f"gave up on {detail}")
            self._log.write("alert", f"gave up after {MAX_ERRORS} errors: {detail}")


def _describe(action: Action) -> str:
    """Short text naming an action, e.g. "assign B4262 -> 405"."""
    if isinstance(action, AssignAction):
        verb = "move" if action.is_move else "assign"
        return f"{verb} {action.booking_id} -> {action.room}"
    if isinstance(action, CleanAction):
        return f"clean {action.room}"
    if isinstance(action, RepairAction):
        return f"repair {action.room}"
    return f"reply {action.message_id} [{', '.join(action.topics)}] escalate={action.escalate}"
