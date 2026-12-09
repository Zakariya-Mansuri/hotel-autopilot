"""The hotel state store: the single place where the program's model of the hotel changes.

Three inputs, three freshness levels:
    events     live, incremental, but re-delivered and out of order   -> apply_event
    /rooms     live snapshot of physical facts                        -> apply_rooms
    /bookings  report rebuilt about once per hotel hour (stale)       -> apply_bookings_report
Every apply method is idempotent: applying the same input twice changes nothing.
The state can always be rebuilt by replaying /events from 0, so it is not saved to disk.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from hotel.domain.rules import RoomType, all_rooms
from hotel.domain.timeparse import parse_optional
from hotel.state.models import (
    Booking,
    BookingStatus,
    Message,
    Notice,
    RepairJob,
    Room,
    Staff,
)
from hotel.state.policy import Policy

log = logging.getLogger(__name__)  #: module logger


@dataclass
class HotelState:
    """Everything the program knows about the hotel right now."""

    rooms: dict[int, Room] = field(default_factory=lambda: {n: Room(n) for n in all_rooms()})
    """Room number -> Room, all 20 rooms."""
    bookings: dict[str, Booking] = field(default_factory=dict)  #: booking id -> Booking
    messages: dict[str, Message] = field(default_factory=dict)  #: message id -> Message
    notices: list[Notice] = field(default_factory=list)  #: notices in arrival order
    repairs: list[RepairJob] = field(default_factory=list)  #: faults reported by guests
    staff: Staff = field(default_factory=Staff)  #: when cleaners / repair person are free
    policy: Policy = field(default_factory=Policy)  #: overrides from the notice
    seen_events: set[str] = field(default_factory=set)  #: event ids already applied
    cancelled: set[str] = field(default_factory=set)  #: booking ids cancelled (tombstones)
    moved_for: set[str] = field(
        default_factory=set
    )  #: message ids that already caused a safety move
    events_after: int = 0  #: cursor for GET /events (a seq number)
    report_time: float = -1.0  #: report_time of the newest /bookings report applied
    rooms_seen: bool = False  #: at least one /rooms snapshot applied
    day_over: bool = False  #: the API said the hotel day ended
    alerts: list[str] = field(default_factory=list)  #: things a human should look at later

    # ------------------------------------------------------------------ events
    def apply_events(self, events: list[dict[str, Any]], next_after: int | None) -> list[str]:
        """Apply a page of events and advance the cursor.

        Args:
            events: the "events" list from GET /events.
            next_after: the "next" value from the same response.

        Returns:
            Ids of the events that were new (not seen before).
        """
        new_ids: list[str] = []  # events applied for the first time
        for event in events:
            event_id = str(event.get("event_id", ""))  # stable id across re-deliveries
            if not event_id or event_id in self.seen_events:
                continue  # re-delivery: already applied
            self.seen_events.add(event_id)
            self.apply_event(event)
            new_ids.append(event_id)
        if next_after is not None and next_after > self.events_after:
            self.events_after = next_after
        return new_ids

    def apply_event(self, event: dict[str, Any]) -> None:
        """Apply one event (no duplicate check here; use apply_events)."""
        kind = str(event.get("type", ""))  # event type, e.g. "guest.arrived"
        data: dict[str, Any] = event.get("data") or {}  # event payload
        at = float(parse_optional(event.get("occurred_at")) or 0)  # hotel minute it happened
        handler = _EVENT_HANDLERS.get(kind)  # function for this event type
        if handler is None:
            self.alerts.append(f"unknown event type {kind!r}: {event}")
            log.warning("unknown event type %s", kind)
            return
        handler(self, data, at, str(event.get("event_id", "")))

    def _on_created(self, data: dict[str, Any], at: float, _event_id: str) -> None:
        """booking.created: a new booking (ignored if already cancelled: events can be late)."""
        booking_id = str(data.get("booking_id", ""))  # id of the new booking
        if booking_id in self.cancelled:
            return
        booking = self.bookings.get(booking_id) or Booking(booking_id)  # existing or new
        _fill_booking(booking, data)
        booking.updated_at = max(booking.updated_at, at)
        self.bookings[booking_id] = booking

    def _on_changed(self, data: dict[str, Any], at: float, _event_id: str) -> None:
        """booking.changed: update only the fields that changed."""
        booking_id = str(data.get("booking_id", ""))  # id of the changed booking
        booking = self.bookings.setdefault(booking_id, Booking(booking_id))
        _fill_booking(booking, data)
        booking.updated_at = max(booking.updated_at, at)

    def _on_cancelled(self, data: dict[str, Any], at: float, _event_id: str) -> None:
        """booking.cancelled: remember it, release any room we planned for it."""
        booking_id = str(data.get("booking_id", ""))  # id of the cancelled booking
        self.cancelled.add(booking_id)
        booking = self.bookings.setdefault(booking_id, Booking(booking_id))
        booking.status = BookingStatus.CANCELLED
        booking.hold = None
        booking.updated_at = max(booking.updated_at, at)

    def _on_arrived(self, data: dict[str, Any], at: float, _event_id: str) -> None:
        """guest.arrived: the 30-minute clock starts unless the guest already has a room."""
        booking_id = str(data.get("booking_id", ""))  # who arrived
        booking = self.bookings.setdefault(booking_id, Booking(booking_id))
        booking.arrived_at = at
        if booking.status in (BookingStatus.EXPECTED, BookingStatus.WAITING):
            occupied = any(r.occupied_by == booking_id for r in self.rooms.values())
            booking.status = BookingStatus.IN_HOUSE if occupied else BookingStatus.WAITING
        booking.updated_at = max(booking.updated_at, at)

    def _on_checked_out(self, data: dict[str, Any], at: float, _event_id: str) -> None:
        """guest.checked_out: the guest left; the room is free and dirty."""
        booking_id = str(data.get("booking_id", ""))  # who left
        room_number = data.get("room")  # which room they left
        booking = self.bookings.setdefault(booking_id, Booking(booking_id))
        booking.status = BookingStatus.CHECKED_OUT
        booking.hold = None
        booking.updated_at = max(booking.updated_at, at)
        if isinstance(room_number, int) and room_number in self.rooms:
            room = self.rooms[room_number]
            if room.occupied_by in (booking_id, None):
                room.occupied_by = None
                room.clean = False
                room.dirty_since = at if room.dirty_since is None else min(room.dirty_since, at)

    def _on_cleaning_finished(self, data: dict[str, Any], _at: float, _event_id: str) -> None:
        """cleaning.finished: the room is clean and the cleaner has left."""
        room = self.rooms.get(int(data.get("room", 0)))  # room that was cleaned
        if room is not None:
            room.clean = True
            room.cleaner_inside = False
            room.dirty_since = None
            room.cleaning_until = None

    def _on_repair_finished(self, data: dict[str, Any], _at: float, _event_id: str) -> None:
        """repair.finished: close every repair job for that room."""
        room_number = int(data.get("room", 0))  # room that was repaired
        for job in self.repairs:
            if job.room == room_number and job.dispatched:
                job.done = True
        room = self.rooms.get(room_number)
        if room is not None:
            room.repair_until = None

    def _on_message(self, data: dict[str, Any], at: float, _event_id: str) -> None:
        """message.received: store it; cognition reads it and drafts the reply."""
        message_id = str(data.get("message_id", ""))  # id used by /reply
        if message_id and message_id not in self.messages:
            self.messages[message_id] = Message(
                message_id=message_id,
                booking_id=str(data.get("booking_id", "")),
                text=str(data.get("text", "")),
                received_at=at,
            )

    def _on_notice(self, data: dict[str, Any], at: float, event_id: str) -> None:
        """notice: store it; cognition translates it into policy building blocks."""
        self.notices.append(
            Notice(event_id=event_id, text=str(data.get("text", "")), received_at=at)
        )

    # ------------------------------------------------------------------ snapshots
    def apply_rooms(self, rooms: list[dict[str, Any]], now: float) -> None:
        """Apply a live /rooms snapshot: physical facts overwrite ours.

        Args:
            rooms: the "rooms" list from GET /rooms.
            now: current hotel minute (used when a room turned dirty without an event yet).
        """
        self.rooms_seen = True
        for item in rooms:
            number = item.get("room")  # room number
            if not isinstance(number, int) or number not in self.rooms:
                continue
            room = self.rooms[number]
            occupant = item.get("occupied_by")  # booking id or None
            room.occupied_by = str(occupant) if occupant else None
            room.clean = bool(item.get("clean"))
            room.cleaner_inside = bool(item.get("cleaner_inside"))
            if room.clean:
                room.dirty_since = None
            elif room.dirty_since is None:
                room.dirty_since = now  # dirty but no checkout event yet: start the 4 h clock now
            if room.occupied_by:
                self._mark_in_house(room.occupied_by, number, now)

    def _mark_in_house(self, booking_id: str, room_number: int, now: float) -> None:
        """Record that a booking is staying in a room (seen in /rooms)."""
        if booking_id not in self.bookings:
            # not in any report yet: assume the booked size is the room they are in
            self.bookings[booking_id] = Booking(booking_id, room_type=self.rooms[room_number].type)
        booking = self.bookings[booking_id]
        if booking.room != room_number or booking.status != BookingStatus.IN_HOUSE:
            booking.room = room_number
            booking.status = BookingStatus.IN_HOUSE
            booking.hold = None
            booking.updated_at = max(booking.updated_at, now)

    def apply_bookings_report(
        self, report_time: str | None, bookings: list[dict[str, Any]]
    ) -> None:
        """Apply a (stale) /bookings report: it only fills gaps and fixes older facts.

        A booking's facts are taken from the report only if the report is newer than our last
        event-based change to that booking; our own fields (hold, needs...) are never touched.

        Args:
            report_time: "report_time" of the report ("HH:MM").
            bookings: bookings from every page.
        """
        made_at = float(parse_optional(report_time) or 0)  # when the report was built
        self.report_time = max(self.report_time, made_at)
        for item in bookings:
            booking_id = str(item.get("booking_id", ""))  # id of the reported booking
            if not booking_id:
                continue
            if booking_id in self.cancelled and item.get("status") != BookingStatus.CANCELLED:
                continue  # we know better: it was cancelled after the report
            booking = self.bookings.get(booking_id)
            if booking is None:
                booking = Booking(booking_id)
                self.bookings[booking_id] = booking
            elif made_at < booking.updated_at:
                continue  # our event-based knowledge is newer
            _fill_booking(booking, item)
            if booking.status == BookingStatus.CANCELLED:
                self.cancelled.add(booking_id)
                booking.hold = None


def _fill_booking(booking: Booking, data: dict[str, Any]) -> None:
    """Copy the API fields present in `data` into a Booking (missing fields are left alone).

    A changed comment clears the understood needs, so the comment is read again.
    """
    if "guest" in data:
        booking.guest = str(data["guest"])
    if "room_type" in data:
        try:
            booking.room_type = RoomType.parse(str(data["room_type"]))
        except ValueError:
            log.warning("booking %s: unknown room type %r", booking.booking_id, data["room_type"])
    if "children" in data:
        booking.children = int(data["children"] or 0)
    if "step_free" in data:
        booking.step_free = bool(data["step_free"])
    if "nights" in data:
        booking.nights = int(data["nights"] or 1)
    if "status" in data and data["status"]:
        incoming = str(data["status"])  # status according to the source
        if not (booking.status == BookingStatus.WAITING and incoming == BookingStatus.EXPECTED):
            booking.status = incoming  # never undo our "waiting" with an older "expected"
    if "room" in data:
        booking.room = data["room"] if isinstance(data["room"], int) else None
    if "comment" in data:
        comment = str(data["comment"] or "")  # new comment text
        if comment != booking.comment:
            booking.comment = comment
            booking.needs = None  # read it again
    if "arrival_time" in data:
        booking.arrival = parse_optional(data["arrival_time"])
    if "checkout_due" in data:
        booking.checkout_due = parse_optional(data["checkout_due"])


_EVENT_HANDLERS = {
    "booking.created": HotelState._on_created,
    "booking.changed": HotelState._on_changed,
    "booking.cancelled": HotelState._on_cancelled,
    "guest.arrived": HotelState._on_arrived,
    "guest.checked_out": HotelState._on_checked_out,
    "cleaning.finished": HotelState._on_cleaning_finished,
    "repair.finished": HotelState._on_repair_finished,
    "message.received": HotelState._on_message,
    "notice": HotelState._on_notice,
}
"""Event type -> handler. A type not listed here becomes an alert."""
