"""Repair schedule: one repair person; safety faults first, then earliest report first."""

from __future__ import annotations

from hotel.actions import RepairAction
from hotel.domain.rules import REPAIR_DEADLINE
from hotel.state.store import HotelState


def plan_repairs(state: HotelState, now: float) -> list[RepairAction]:
    """Return at most one repair to start now (the most urgent open fault).

    Args:
        state: current hotel state.
        now: current hotel minute.
    """
    if state.staff.repair_free_at > now:
        return []  # the repair person is busy
    open_jobs = [
        job
        for job in state.repairs
        if not job.dispatched and not job.done and state.policy.repair_allowed(job.room, now)
    ]  # faults waiting for the repair person
    if not open_jobs:
        return []
    job = min(open_jobs, key=lambda j: (not j.safety, j.reported_at))  # safety first, then oldest
    return [
        RepairAction(
            room=job.room,
            deadline=job.reported_at + REPAIR_DEADLINE,
            reason=f"{'SAFETY ' if job.safety else ''}fault reported in {job.message_id}",
        )
    ]
