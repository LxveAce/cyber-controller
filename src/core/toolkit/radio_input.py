"""Receive-only sample fan-out for an injected radio source."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, replace
from threading import Lock
from typing import Protocol

from .sample_blocks import SampleBlock


@dataclass(frozen=True, slots=True)
class ReceiveBatch:
    """One transfer; missing_samples reports loss before its first IQ sample."""

    samples: tuple[complex, ...]
    sample_rate: float
    frequency: float | None
    missing_samples: int = 0


class Receiver(Protocol):
    def read_samples(self, maximum: int) -> ReceiveBatch: ...

    def close(self) -> None: ...


class RadioCursor:
    """A consumer's position and counted samples lost to the bounded queue."""

    def __init__(self, source: RadioInput, sequence: int, sample_ordinal: int, global_index: int):
        self._source = source
        self._sequence = sequence
        self._sample_ordinal = sample_ordinal
        self._global_index = global_index
        self.lost_samples = 0
        self._closed = False

    def read(self) -> SampleBlock | None:
        """Return the next available block, or None when no block is ready."""
        source = self._source
        with source._lock:
            if self._closed:
                raise RuntimeError("cursor is closed")
            if not source._blocks:
                return None
            first_sequence = source._sequence - len(source._blocks)
            first_ordinal = source._sample_ordinal - sum(len(b.samples) for b in source._blocks)
            if self._sequence < first_sequence:
                self.lost_samples += first_ordinal - self._sample_ordinal
                self._sequence = first_sequence
                self._sample_ordinal = first_ordinal
            if self._sequence == source._sequence:
                return None
            block = source._blocks[self._sequence - first_sequence]
            gap = block.global_index - self._global_index
            result = replace(block, gap_before=gap) if gap != block.gap_before else block
            self._sequence += 1
            self._sample_ordinal += len(block.samples)
            self._global_index = block.global_index + len(block.samples)
            return result

    def close(self) -> None:
        source = self._source
        with source._lock:
            if self._closed:
                return
            self._closed = True
            source._cursors.remove(self)
            if not source._cursors and not source._closed:
                source._closed = True
                source._receiver.close()


class RadioInput:
    """Pull bounded transfers from a supplied receiver and share immutable blocks.

    A receiver is injected by the caller. This module does not discover or open a
    device. Each cursor reads independently; a slow cursor loses old samples.
    Closing the final cursor closes the receiver exactly once.
    """

    def __init__(self, receiver: Receiver, *, max_blocks: int = 8):
        if type(max_blocks) is not int or max_blocks < 1:
            raise ValueError("max_blocks must be a positive integer")
        self._receiver = receiver
        self._blocks: deque[SampleBlock] = deque()
        self._max_blocks = max_blocks
        self._lock = Lock()
        self._cursors: set[RadioCursor] = set()
        self._sequence = 0
        self._sample_ordinal = 0
        self._global_index = 0
        self._closed = False
        self.short_transfers = 0
        self.overflow_samples = 0

    def cursor(self) -> RadioCursor:
        with self._lock:
            if self._closed:
                raise RuntimeError("radio input is closed")
            cursor = RadioCursor(self, self._sequence, self._sample_ordinal, self._global_index)
            self._cursors.add(cursor)
            return cursor

    def pump(self, maximum: int) -> SampleBlock | None:
        """Read one transfer. Empty transfers may still report receiver loss."""
        if type(maximum) is not int or not 1 <= maximum <= 1_000_000:
            raise ValueError("maximum must be between 1 and 1000000")
        with self._lock:
            if self._closed:
                raise RuntimeError("radio input is closed")
            batch = self._receiver.read_samples(maximum)
            if not isinstance(batch, ReceiveBatch):
                raise TypeError("receiver must return ReceiveBatch")
            if (not math.isfinite(batch.sample_rate) or batch.sample_rate <= 0 or
                    batch.frequency is not None and not math.isfinite(batch.frequency) or
                    type(batch.missing_samples) is not int or batch.missing_samples < 0 or
                    len(batch.samples) > maximum or
                    any(not math.isfinite(v.real) or not math.isfinite(v.imag) for v in batch.samples)):
                raise ValueError("invalid receiver transfer")
            if len(batch.samples) < maximum:
                self.short_transfers += 1
            self.overflow_samples += batch.missing_samples
            self._global_index += batch.missing_samples
            if not batch.samples:
                return None
            block = SampleBlock(
                self._sample_ordinal, self._global_index, 0, batch.sample_rate,
                batch.frequency, tuple(batch.samples), (), batch.missing_samples,
            )
            if len(self._blocks) == self._max_blocks:
                self._blocks.popleft()
            self._blocks.append(block)
            self._sequence += 1
            self._sample_ordinal += len(batch.samples)
            self._global_index += len(batch.samples)
            return block
