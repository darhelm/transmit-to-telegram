"""Pure queue logic: which queued jobs can start, and when a queued job will start."""

from __future__ import annotations

import heapq
from dataclasses import dataclass


@dataclass(frozen=True)
class Queued:
    job_id: int
    need: int  # bytes to reserve
    waited: float  # seconds in queue so far


def pick_startable(queue: list[Queued], available: int, free_slots: int,
                   starvation_after: float) -> list[int]:
    """First-fit: start every queued job that fits, in queue order.

    Smaller jobs may start ahead of a bigger one that doesn't fit yet, unless the
    head of the queue has waited longer than ``starvation_after``. Then nothing
    jumps ahead of it until it starts.
    """
    started = []
    for index, item in enumerate(queue):
        if free_slots <= 0:
            break
        if item.need <= available:
            started.append(item.job_id)
            available -= item.need
            free_slots -= 1
        elif index == 0 and item.waited >= starvation_after:
            break
    return started


@dataclass(frozen=True)
class Busy:
    """A job that is already running (or waiting for cleanup)."""

    slot_free_in: float  # seconds until it stops downloading/uploading (0 if done)
    space_free_in: float  # seconds until its files are deleted
    reserved: int


@dataclass(frozen=True)
class Planned:
    need: int
    active_time: float  # expected download + upload time
    hold_time: float  # active_time + time until cleanup


def estimate_start(running: list[Busy], ahead: list[Planned], me: Planned,
                   available: int, free_slots: int) -> float | None:
    """Seconds until ``me`` can start, simulating the queue in order.

    Returns None when it can't be predicted (it would never fit).
    """
    events: list[tuple[float, int, int]] = []  # (time, freed_slots, freed_bytes)
    for busy in running:
        if busy.slot_free_in > 0:
            heapq.heappush(events, (busy.slot_free_in, 1, 0))
        heapq.heappush(events, (busy.space_free_in, 0, busy.reserved))

    now = 0.0
    for job in [*ahead, me]:
        while available < job.need or free_slots <= 0:
            if not events:
                return None
            now, slots, freed = heapq.heappop(events)
            free_slots += slots
            available += freed
        available -= job.need
        free_slots -= 1
        heapq.heappush(events, (now + job.active_time, 1, 0))
        heapq.heappush(events, (now + job.hold_time, 0, job.need))
    return now
