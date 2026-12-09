"""Domain rules, time parsing and the hotel clock."""

from __future__ import annotations

import pytest

from hotel.domain.clock import HotelClock
from hotel.domain.rules import RoomType, Topic, all_rooms, floor_of, room_type_for, should_escalate
from hotel.domain.timeparse import format_minutes, parse_hotel_time, parse_optional


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("14:20", 860),
        ("2:20pm", 860),
        ("2:20 PM", 860),
        ("12:05pm", 725),
        ("12:30am", 30),
        ("9:05 a.m.", 545),
        ("06:00", 360),
        ("20:30", 1230),
    ],
)
def test_parse_both_formats(text: str, minutes: int) -> None:
    assert parse_hotel_time(text) == minutes


@pytest.mark.parametrize("text", ["", "25:00", "14:61", "13:00pm", "noon", "14"])
def test_parse_rejects_garbage(text: str) -> None:
    with pytest.raises(ValueError):
        parse_hotel_time(text)
    assert parse_optional(text) is None


def test_format_minutes() -> None:
    assert format_minutes(860) == "14:20"
    assert format_minutes(860.9) == "14:20"


def test_rooms_and_types() -> None:
    rooms = all_rooms()
    assert len(rooms) == 20 and rooms[0] == 101 and rooms[-1] == 405
    assert floor_of(304) == 3
    assert [room_type_for(n) for n in (301, 302, 303, 304, 305)] == [
        RoomType.SINGLE,
        RoomType.SINGLE,
        RoomType.DOUBLE,
        RoomType.DOUBLE,
        RoomType.FAMILY,
    ]
    assert RoomType.parse("Double") is RoomType.DOUBLE


def test_escalate_only_for_refund_or_safety() -> None:
    assert should_escalate({Topic.REFUND})
    assert should_escalate({Topic.SAFETY, Topic.ROOM_PROBLEM})
    assert not should_escalate({Topic.ROOM_PROBLEM, Topic.QUESTION})


def test_clock_learns_speed_and_interpolates() -> None:
    fake_now = [0.0]
    clock = HotelClock(monotonic=lambda: fake_now[0])
    clock.observe("08:00")
    fake_now[0] = 7.5  # 10 hotel minutes later at 0.75 s per minute
    clock.observe("08:10")
    assert clock.seconds_per_minute == pytest.approx(0.75)
    fake_now[0] = 9.0  # 2 more hotel minutes
    assert clock.now() == pytest.approx(8 * 60 + 12)


def test_clock_never_runs_ahead_of_observed_minute() -> None:
    fake_now = [0.0]
    clock = HotelClock(monotonic=lambda: fake_now[0])
    clock.observe("08:00")
    fake_now[0] = 100.0  # the estimate would say much later
    clock.observe("08:05")  # but the server says 08:05
    assert 8 * 60 + 5 <= clock.now() <= 8 * 60 + 6
