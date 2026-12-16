"""Deterministic playback of saved records without a live transport."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from typing import Generic, TypeVar


State = TypeVar("State")


def _time(value: object) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
        raise ValueError("time must be a finite number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("time must be a finite number")
    return Fraction(value)


@dataclass(frozen=True, slots=True)
class SavedRecord:
    source: str
    ordinal: int
    at: Fraction | None
    value: object


class VirtualTime:
    """Merge saved cursors and move through them with an injected clock.

    Each cursor supplies (timestamp, value) pairs in its original order. A missing
    timestamp is retained in ``unplaced`` and never guessed from nearby records.
    Equal timestamps sort by source name and original ordinal.
    """

    def __init__(
        self,
        cursors: Mapping[str, Iterable[tuple[int | float | Fraction | None, object]]],
        *,
        clock: Callable[[], int | float | Fraction],
    ) -> None:
        if not callable(clock):
            raise ValueError("clock must be callable")
        placed: list[SavedRecord] = []
        unplaced: list[SavedRecord] = []
        for source, cursor in cursors.items():
            if not isinstance(source, str) or not source:
                raise ValueError("source names must be nonempty strings")
            for ordinal, row in enumerate(cursor):
                at, value = row
                record = SavedRecord(source, ordinal, None if at is None else _time(at), value)
                (unplaced if record.at is None else placed).append(record)
        self.events = tuple(sorted(placed, key=lambda row: (row.at, row.source, row.ordinal)))
        self.unplaced = tuple(unplaced)
        self._times = tuple(row.at for row in self.events)
        self._clock = clock
        self._last_clock = _time(clock())
        self.position = Fraction(0)
        self.index = 0
        self.paused = True
        self.cancelled = False
        self.clock_resets = 0

    def _open(self) -> None:
        if self.cancelled:
            raise RuntimeError("playback was cancelled")

    def play(self) -> None:
        self._open()
        if self.paused:
            self._last_clock = _time(self._clock())
            self.paused = False

    def pause(self) -> tuple[SavedRecord, ...]:
        self._open()
        due = self.advance()
        self.paused = True
        return due

    def seek(self, at: int | float | Fraction) -> None:
        self._open()
        self.position = _time(at)
        self.index = bisect_right(self._times, self.position)
        self._last_clock = _time(self._clock())

    def step(self) -> SavedRecord | None:
        self._open()
        self.paused = True
        if self.index == len(self.events):
            return None
        record = self.events[self.index]
        self.index += 1
        assert record.at is not None
        self.position = record.at
        self._last_clock = _time(self._clock())
        return record

    def advance(self) -> tuple[SavedRecord, ...]:
        self._open()
        if self.paused:
            return ()
        now = _time(self._clock())
        delta = now - self._last_clock
        self._last_clock = now
        if delta < 0:
            self.clock_resets += 1
            delta = Fraction(0)
        self.position += delta
        end = bisect_right(self._times, self.position)
        due = self.events[self.index:end]
        self.index = end
        return due

    def cancel(self) -> None:
        self.paused = True
        self.cancelled = True


class SessionSeek(Generic[State]):
    """Rebuild a review state from periodic saved playback checkpoints."""

    def __init__(
        self,
        playback: VirtualTime,
        initial: State,
        apply: Callable[[State, SavedRecord], State],
        *,
        checkpoint_every: int = 64,
    ) -> None:
        if not callable(apply) or type(checkpoint_every) is not int or checkpoint_every < 1:
            raise ValueError("a reducer and positive checkpoint interval are required")
        self._events = playback.events
        self._times = tuple(row.at for row in self._events)
        self._apply = apply
        self._every = checkpoint_every
        state = deepcopy(initial)
        checkpoints = [deepcopy(state)]
        for index, event in enumerate(self._events, 1):
            state = apply(state, event)
            if index % checkpoint_every == 0:
                checkpoints.append(deepcopy(state))
        self._checkpoints = tuple(checkpoints)

    def at(self, time: int | float | Fraction) -> State:
        count = bisect_right(self._times, _time(time))
        checkpoint = count // self._every
        state = deepcopy(self._checkpoints[checkpoint])
        for event in self._events[checkpoint * self._every:count]:
            state = self._apply(state, event)
        return state
