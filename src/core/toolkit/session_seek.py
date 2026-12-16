"""Checkpoint offline decoder state for deterministic session review."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from typing import Generic, TypeVar

from .virtual_time import SavedRecord, VirtualTime, _time


State = TypeVar("State")


class CheckpointInvalidated(ValueError):
    """The saved sources no longer match the checkpoint provenance."""

    def __init__(self, sources: tuple[str, ...]) -> None:
        self.sources = sources
        super().__init__("checkpoint invalidated by changed source digest: " + ", ".join(sources))


@dataclass(frozen=True, slots=True)
class ReviewPosition(Generic[State]):
    at: Fraction
    record_count: int
    state: State


class SessionSeek(Generic[State]):
    """Replay saved records from the nearest decoder checkpoint.

    The decoder receives only saved records and state. A seek requires the current
    digest of every source, so a changed source cannot reuse a prior snapshot.
    """

    def __init__(
        self,
        playback: VirtualTime,
        initial: State,
        decode: Callable[[State, SavedRecord], State],
        *,
        source_digests: Mapping[str, str],
        checkpoint_every: int = 64,
    ) -> None:
        if not callable(decode) or type(checkpoint_every) is not int or checkpoint_every < 1:
            raise ValueError("a decoder and positive checkpoint interval are required")
        if not {row.source for row in (*playback.events, *playback.unplaced)} <= set(source_digests):
            raise ValueError("provide a digest for every saved source")
        if any(not isinstance(key, str) or not isinstance(value, str) or not value
               for key, value in source_digests.items()):
            raise ValueError("source digests must be nonempty strings")

        self._digests = dict(source_digests)
        self._events = deepcopy(playback.events)
        self._times = tuple(row.at for row in self._events)
        self._decode = decode
        self._interval = checkpoint_every
        state = deepcopy(initial)
        snapshots = [deepcopy(state)]
        for count, event in enumerate(self._events, 1):
            state = decode(state, deepcopy(event))
            if count % checkpoint_every == 0:
                snapshots.append(deepcopy(state))
        self._snapshots = tuple(snapshots)

    def invalidated_by(self, source_digests: Mapping[str, str]) -> tuple[str, ...]:
        """Name missing, added, or changed source digests in stable order."""
        return tuple(sorted(source for source in self._digests.keys() | source_digests.keys()
                            if self._digests.get(source) != source_digests.get(source)))

    def seek(self, at: int | float | Fraction, *,
             source_digests: Mapping[str, str]) -> ReviewPosition[State]:
        changed = self.invalidated_by(source_digests)
        if changed:
            raise CheckpointInvalidated(changed)
        time = _time(at)
        count = bisect_right(self._times, time)
        start = count // self._interval * self._interval
        state = deepcopy(self._snapshots[start // self._interval])
        for event in self._events[start:count]:
            state = self._decode(state, deepcopy(event))
        return ReviewPosition(time, count, state)
