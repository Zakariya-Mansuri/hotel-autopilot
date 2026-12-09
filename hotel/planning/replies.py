"""Replies: turn every understood, unanswered message into a /reply action.

The topics come from the reader; escalate is always computed here by code (refund or safety),
never taken from a model. A guest who asked to change rooms is told the outcome: the reply
waits (briefly) for the move, then says which room they are in, or that none is free.
"""

from __future__ import annotations

from hotel.actions import ReplyAction
from hotel.cognition.fallbacks import add_move_outcome
from hotel.domain.rules import should_escalate
from hotel.planning.notice import MovePlan
from hotel.state.store import HotelState

MOVE_WAIT: float = 10.0  #: hotel minutes a reply waits for the requested move to go through


def plan_replies(state: HotelState, now: float, moves: MovePlan | None = None) -> list[ReplyAction]:
    """Return a reply for every message that has an analysis and no accepted reply yet.

    Args:
        state: current hotel state (not modified).
        now: current hotel minute.
        moves: this tick's move plan (to know whether a requested move is under way).
    """
    pending = {  # requests whose move is being sent this tick
        m.message_id for m in (moves.actions if moves else []) if m.message_id
    }
    no_room = moves.no_room_for if moves else set()  # requests no room is free for
    actions: list[ReplyAction] = []  # one per open message
    for message in state.messages.values():
        analysis = message.analysis  # reader output, None while still being read
        if message.replied or analysis is None:
            continue
        text = analysis.reply_text  # drafted when the message was read
        if analysis.move_requested:
            booking = state.bookings.get(message.booking_id)  # who asked
            if message.message_id in state.moved_for and booking is not None:
                text = add_move_outcome(text, analysis.language, booking.room)
            elif message.message_id in no_room:
                text = add_move_outcome(text, analysis.language, None)
            elif message.message_id in pending and now < message.received_at + MOVE_WAIT:
                continue  # answer once the move result is known
        topics = list(dict.fromkeys(analysis.topics))  # de-duplicated, order kept
        names = "+".join(t.value for t in topics)  # for the log
        actions.append(
            ReplyAction(
                message_id=message.message_id,
                text=text,
                topics=tuple(t.value for t in topics),
                escalate=should_escalate(set(topics)),
                deadline=message.deadline(),
                reason=f"{names} ({analysis.source}, {analysis.language})",
            )
        )
    return actions
