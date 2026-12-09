"""The orchestrator: runs the pollers, the text readers, the planning tick and the executor.

One asyncio process. Only the state store's methods and this module's callbacks change the
state, always on the event loop thread, so no locks are needed.

    poll events   every EVENTS_EVERY s    -> state.apply_events
    poll rooms    every ROOMS_EVERY s     -> state.apply_rooms
    poll bookings once per hotel hour     -> state.apply_bookings_report
    poll status   every STATUS_EVERY s    -> stop when the day is over
    tick          every TICK_EVERY s      -> read new text, plan, guard, send
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from hotel.actions import Action
from hotel.api.client import HotelApi
from hotel.api.results import ApiResult, ResultKind
from hotel.cognition.reader import RuleReader, TextReader
from hotel.decision_log import DecisionLog
from hotel.domain.clock import HotelClock
from hotel.domain.timeparse import format_minutes
from hotel.executor import Executor
from hotel.planning.assign import plan_assignments
from hotel.planning.housekeeping import CleaningPlan, plan_cleaning
from hotel.planning.notice import plan_moves
from hotel.planning.repairs import plan_repairs
from hotel.planning.replies import plan_replies
from hotel.settings import Settings
from hotel.state.models import Booking, Message, Notice, RepairJob
from hotel.state.store import HotelState

log = logging.getLogger("hotel")  #: console logger

TICK_EVERY: float = 0.5  #: real seconds between planning ticks
EVENTS_EVERY: float = 1.0  #: real seconds between event polls
ROOMS_EVERY: float = 2.0  #: real seconds between room snapshots
STATUS_EVERY: float = 15.0  #: real seconds between status checks
SUMMARY_EVERY: float = 20.0  #: real seconds between console summaries
WAIT_FOR_DAY_EVERY: float = 3.0  #: real seconds between "is a day running?" checks
EVENTS_PAGE: int = 50  #: the API returns at most this many events per call
MAX_READINGS: int = 4  #: text readings (LLM calls) running at the same time


class HotelRunner:
    """Runs the hotel for one day."""

    def __init__(self, settings: Settings, reader: TextReader | None = None) -> None:
        """Wire every component together.

        Args:
            settings: configuration from .env.
            reader: text understanding; RuleReader when None.
        """
        self.clock = HotelClock()  #: hotel time
        self.state = HotelState()  #: the program's model of the hotel
        self.decisions = DecisionLog(settings.log_dir, self.clock)  #: decision log
        self.api = HotelApi(settings, self.clock, on_response=self.decisions.api_call)  #: API
        self.reader: TextReader = reader or RuleReader()  #: text understanding
        self.fallback_reader = RuleReader()  #: used when the main reader fails
        self.executor = Executor(self.api, self.state, self.clock, self.decisions)  #: sender
        self._reading: set[str] = set()  # ids of texts being read right now
        self._reading_slots = asyncio.Semaphore(MAX_READINGS)  # cap on parallel readings
        self._tasks: set[asyncio.Task[None]] = set()  # running reading tasks
        self._last_bookings_hour = -1  # hotel hour of the last /bookings read
        self._unplaced: list[str] = []  # bookings with no feasible room last tick
        self._stuck: list[str] = []  # guests who had to move but had nowhere to go last tick
        self._cleaning_logged: set[tuple[str, int, float]] = set()  # (kind, room, limit) logged

    # ================================================================== lifecycle
    async def run(self) -> None:
        """Wait for a day to start, run it until it ends, then close everything."""
        try:
            await self._wait_for_day()
            await self._initial_sync()
            loops = [self._events_loop(), self._rooms_loop(), self._status_loop(),
                     self._tick_loop(), self._summary_loop()]  # fmt: skip
            await asyncio.gather(*loops)
            await self.executor.drain()
            self.decisions.write("day", f"day over. alerts: {len(self.state.alerts)}",
                                 alerts=self.state.alerts)  # fmt: skip
        finally:
            await self.api.close()
            self.decisions.close()

    async def _wait_for_day(self) -> None:
        """Poll /status until a hotel day is running."""
        while True:
            result = await self.api.status()
            if result.ok and not result.body.get("finished"):
                self.decisions.write("day", f"day running, hotel time {result.hotel_time}")
                return
            if result.ok:  # /status still answers 200 for the day that already ended
                log.info("the last day has finished; waiting for a new day to start")
                await asyncio.sleep(WAIT_FOR_DAY_EVERY)
                continue
            if result.kind is ResultKind.AUTH:
                raise RuntimeError("hotel API key refused")
            log.info("waiting for a hotel day to start (%s)", result.message)
            await asyncio.sleep(WAIT_FOR_DAY_EVERY)

    async def _initial_sync(self) -> None:
        """Read rooms, all booking pages and every event so far before the first tick."""
        await self._poll_rooms()
        await self._poll_bookings()
        await self._poll_events()

    # ================================================================== pollers
    async def _events_loop(self) -> None:
        """Poll new events until the day ends."""
        while not self.state.day_over:
            await self._poll_events()
            await asyncio.sleep(EVENTS_EVERY)

    async def _poll_events(self) -> None:
        """Read every new event (several pages if needed) and apply them."""
        while True:
            result = await self.api.events(self.state.events_after)
            if not self._usable(result):
                return
            events: list[dict[str, Any]] = result.body.get("events", [])  # this page
            next_after = result.body.get("next")  # cursor for the next call
            for event_id in self.state.apply_events(
                events, next_after if isinstance(next_after, int) else None
            ):
                event = next(e for e in events if e.get("event_id") == event_id)
                self.decisions.write("event", f"{event.get('type')} {event.get('data')}",
                                     event=event)  # fmt: skip
                if event.get("type") == "notice":
                    self.decisions.write("notice", str(event.get("data", {}).get("text", "")))
            if len(events) < EVENTS_PAGE:
                return

    async def _rooms_loop(self) -> None:
        """Poll the room snapshot and, once per hotel hour, the booking report."""
        while not self.state.day_over:
            await self._poll_rooms()
            hour = int(self.clock.now() // 60)  # current hotel hour
            if hour != self._last_bookings_hour:
                await self._poll_bookings()
            await asyncio.sleep(ROOMS_EVERY)

    async def _poll_rooms(self) -> None:
        """Apply a fresh /rooms snapshot."""
        result = await self.api.rooms()
        if self._usable(result):
            self.state.apply_rooms(result.body.get("rooms", []), self.clock.now())

    async def _poll_bookings(self) -> None:
        """Apply every page of the /bookings report."""
        first, bookings = await self.api.bookings_all_pages()
        if self._usable(first):
            self.state.apply_bookings_report(first.body.get("report_time"), bookings)
            self._last_bookings_hour = int(self.clock.now() // 60)

    async def _status_loop(self) -> None:
        """Stop the run when /status says the day has finished."""
        while not self.state.day_over:
            await asyncio.sleep(STATUS_EVERY)
            result = await self.api.status()
            if result.ok and result.body.get("finished"):
                self.state.day_over = True

    def _usable(self, result: ApiResult) -> bool:
        """True for an OK result; marks the day over on 410 and logs other failures."""
        if result.kind is ResultKind.DAY_OVER:
            self.state.day_over = True
        elif not result.ok and result.kind is not ResultKind.TRANSIENT:
            self.decisions.write("alert", f"read failed: {result.kind.value} {result.message}")
        return result.ok

    # ================================================================== the tick
    async def _tick_loop(self) -> None:
        """Run a planning tick every TICK_EVERY seconds until the day ends."""
        while not self.state.day_over:
            try:
                self.tick()
            except Exception:  # one bad tick must not stop the hotel
                log.exception("tick failed")
                self.decisions.write("alert", "tick failed (see console)")
            await asyncio.sleep(TICK_EVERY)

    def tick(self) -> None:
        """Start readings for new text, plan every action, then guard and send them."""
        if not self.state.rooms_seen:
            return
        now = self.clock.now()  # hotel minute for this tick
        self._start_readings()
        moves = plan_moves(self.state, now)  # first: moves have a deadline now
        plan = plan_assignments(self.state, now, reserved=moves.targets)  # arrivals plan around
        for booking in self.state.bookings.values():
            booking.hold = plan.holds.get(booking.booking_id, booking.assigned_room)
        if plan.unplaced != self._unplaced:
            self._unplaced = plan.unplaced
            if plan.unplaced:
                self.decisions.write("unplaced", f"no suitable room yet for {plan.unplaced}")
        if moves.stuck != self._stuck:
            self._stuck = moves.stuck
            for problem in moves.stuck:
                self.decisions.write("alert", f"notice move impossible: {problem}")
        cleaning = plan_cleaning(self.state, now, plan.holds)
        self._log_cleaning_limits(cleaning)
        actions: list[Action] = [
            *moves.actions,
            *plan.actions,
            *cleaning.actions,
            *plan_repairs(self.state, now),
            *plan_replies(self.state, now, moves),
        ]
        self.executor.dispatch(actions)

    def _log_cleaning_limits(self, cleaning: CleaningPlan) -> None:
        """Warn once when a room is forecast to miss the 4-hour limit; alert once when it has."""
        for kind, rooms in (("warning", cleaning.will_miss), ("alert", cleaning.missed)):
            for room, limit in rooms.items():
                if (kind, room, limit) in self._cleaning_logged:
                    continue
                self._cleaning_logged.add((kind, room, limit))
                verb = "will miss" if kind == "warning" else "missed"
                self.decisions.write(
                    kind,
                    f"room {room} {verb} its 4-hour cleaning limit ({format_minutes(limit)}); "
                    "rooms that can still make it are cleaned first",
                )

    # ================================================================== readings
    def _start_readings(self) -> None:
        """Start a reading task for every comment, message and notice not read yet."""
        for booking in self.state.bookings.values():
            if (
                booking.needs_reading
                and booking.active
                and f"c:{booking.booking_id}" not in self._reading
            ):
                self._spawn(f"c:{booking.booking_id}", self._read_comment(booking))
        for message in self.state.messages.values():
            if message.analysis is None and f"m:{message.message_id}" not in self._reading:
                self._spawn(f"m:{message.message_id}", self._read_message(message))
        for notice in self.state.notices:
            if notice.goal is None and f"n:{notice.event_id}" not in self._reading:
                self._spawn(f"n:{notice.event_id}", self._read_notice(notice))

    def _spawn(self, reading_id: str, work: Any) -> None:
        """Run a reading coroutine in the background, tracked by id."""
        self._reading.add(reading_id)

        async def guarded() -> None:
            """Run the reading within the concurrency cap and always release its id."""
            try:
                async with self._reading_slots:
                    await work
            except Exception:
                log.exception("reading %s failed", reading_id)
            finally:
                self._reading.discard(reading_id)

        task = asyncio.create_task(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _read_comment(self, booking: Booking) -> None:
        """Read a booking comment into room needs."""
        comment = booking.comment  # the text being read (may change meanwhile)
        try:
            needs = await self.reader.read_comment(booking)
        except Exception as exc:
            log.warning("comment reader failed (%s); using rules", exc)
            needs = await self.fallback_reader.read_comment(booking)
        if booking.comment == comment:  # ignore the result if the comment changed meanwhile
            booking.needs = needs
            self.decisions.write(
                "reading",
                f"comment {booking.booking_id} {comment!r} -> {needs.note}",
                needs=needs.model_dump(mode="json"),
            )

    async def _read_message(self, message: Message) -> None:
        """Read a guest message; create a repair job if something is broken."""
        booking = self.state.bookings.get(message.booking_id)  # who wrote it
        try:
            analysis = await self.reader.read_message(message, booking, self.state)
        except Exception as exc:
            log.warning("message reader failed (%s); using rules", exc)
            analysis = await self.fallback_reader.read_message(message, booking, self.state)
        message.analysis = analysis
        topics = ", ".join(t.value for t in analysis.topics)  # for the log
        self.decisions.write(
            "reading",
            f"message {message.message_id} -> [{topics}] "
            f"repair={analysis.needs_repair} lang={analysis.language}",
            text=message.text,
            analysis=analysis.model_dump(mode="json"),
        )
        room = booking.room if booking is not None else None  # where the fault is
        if (
            analysis.needs_repair
            and room is not None
            and not any(job.room == room and not job.done for job in self.state.repairs)
        ):
            self.state.repairs.append(RepairJob(room, message.received_at, analysis.is_safety,
                                                message.message_id))  # fmt: skip

    async def _read_notice(self, notice: Notice) -> None:
        """Read the notice into policy building blocks and apply them."""
        try:
            goal = await self.reader.read_notice(notice, self.state)
        except Exception as exc:
            log.warning("notice reader failed (%s); using rules", exc)
            goal = await self.fallback_reader.read_notice(notice, self.state)
        if not goal.understood:
            rule_goal = await self.fallback_reader.read_notice(notice, self.state)
            goal = rule_goal if rule_goal.understood else goal
        notice.goal = goal
        problems = self.state.policy.apply_goal(
            goal, reason=f"notice at {format_minutes(notice.received_at)}"
        )
        self.decisions.write("reading", f"notice -> {goal.summary}",
                             goal=goal.model_dump(mode="json"), problems=problems)  # fmt: skip
        if not goal.understood or problems:
            self.state.alerts.append(f"notice not fully understood: {notice.text}")
            self.decisions.write("alert", f"notice not fully understood: {goal.summary} {problems}")

    # ================================================================== console
    async def _summary_loop(self) -> None:
        """Print a one-line summary of the hotel every SUMMARY_EVERY seconds."""
        while not self.state.day_over:
            await asyncio.sleep(SUMMARY_EVERY)
            rooms = self.state.rooms.values()  # all rooms
            waiting = [b.booking_id for b in self.state.bookings.values() if b.status == "waiting"]
            open_msgs = [m.message_id for m in self.state.messages.values() if not m.replied]
            log.info(
                "%s | occupied %d, dirty %d, cleaning %d | waiting %s | open messages %s | "
                "repairs open %d | in flight %d",
                format_minutes(self.clock.now()),
                sum(not r.free for r in rooms),
                sum(not r.clean for r in rooms),
                sum(r.cleaner_inside for r in rooms),
                waiting or "-",
                open_msgs or "-",
                sum(not j.dispatched for j in self.state.repairs),
                self.executor.busy,
            )
