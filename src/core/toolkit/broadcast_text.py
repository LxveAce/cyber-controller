"""Recover RDS station names and RadioText from an offline FM multiplex."""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass
from typing import Iterable, Iterator

_CARRIER = 57_000
_BIT_RATE = _CARRIER / 48
_TICKS = 16
_GROUP_BITS = 104
_OFFSETS = {"A": 0x0FC, "B": 0x198, "C": 0x168, "C'": 0x350, "D": 0x1B4}


@dataclass(frozen=True, slots=True)
class RdsGroup:
    """Four received data words and any failed block checks or repeated PI mismatch."""

    words: tuple[int, int, int, int]
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BroadcastText:
    """Latest station fields and the group history across all stations in the capture."""

    station_id: int | None
    station_name: str | None
    radio_text: str | None
    groups: tuple[RdsGroup, ...]

    @property
    def status(self) -> str:
        return "available" if self.station_id is not None else "unavailable"

    @property
    def error_count(self) -> int:
        return sum(bool(group.errors) for group in self.groups)


def _symbols(samples: Iterable[float], rate: float) -> list[complex]:
    # Integrate the quadrature mixer once, then try each clock phase on the same sums.
    step = cmath.exp(-1j * math.tau * _CARRIER / rate)
    oscillator = 1 + 0j
    total = 0j
    sums = [total]
    period = rate / (_BIT_RATE * _TICKS)
    boundary = round(period)
    count = 0
    for count, sample in enumerate(samples, 1):
        if not math.isfinite(sample):
            raise ValueError("nonfinite multiplex sample")
        total += sample * oscillator
        oscillator *= step
        if count == boundary:
            sums.append(total)
            boundary = round(len(sums) * period)
    if boundary - count < period / 2:
        sums.append(total)

    best = []
    best_energy = 0.0
    for phase in range(_TICKS):
        # The two halves of a biphase symbol have opposite polarity.
        symbols = [
            2 * sums[i + _TICKS // 2] - sums[i] - sums[i + _TICKS]
            for i in range(phase, len(sums) - _TICKS, _TICKS)
        ]
        energy = sum(abs(value) ** 2 for value in symbols)
        if energy > best_energy:
            best_energy = energy
            best = symbols
    return best


def _syndrome(block: int) -> int:
    for bit in range(25, 9, -1):
        if block & (1 << bit):
            block ^= 0x5B9 << (bit - 10)
    return block


def _group(bits: str, start: int) -> RdsGroup:
    a, b, c, d = (int(bits[i:i + 26], 2) for i in range(start, start + _GROUP_BITS, 26))
    # A capture starting at A has no preceding symbol for its first differential bit.
    if start == 0 and _syndrome(a | (1 << 25)) == _OFFSETS["A"]:
        a |= 1 << 25
    words = (a >> 10, b >> 10, c >> 10, d >> 10)
    checks = (_syndrome(a), _syndrome(b), _syndrome(c), _syndrome(d))
    version_b = bool(words[1] & 0x800)
    # A damaged B cannot tell us which offset to expect in the third block.
    if checks[1] != _OFFSETS["B"]:
        version_b = checks[2] == _OFFSETS["C'"]
    labels = ("A", "B", "C'" if version_b else "C", "D")
    errors = tuple(label for label, check in zip(labels, checks) if check != _OFFSETS[label])
    if not errors and version_b and words[2] != words[0]:
        errors = ("PI",)
    return RdsGroup(words, errors)


def _groups(symbols: list[complex]) -> Iterator[RdsGroup]:
    bits = "0" + "".join(
        "1" if (current * previous.conjugate()).real < 0 else "0"
        for previous, current in zip(symbols, symbols[1:])
    )
    start = 0
    locked = False
    while start + _GROUP_BITS <= len(bits):
        group = _group(bits, start)
        # Require three matching offsets to acquire sync. Keep damage at known boundaries.
        matched = len(group.errors) <= 1
        if locked or matched:
            yield group
        locked = matched
        start += _GROUP_BITS if locked else 1


def _display(data: bytes) -> str:
    """Show printable basic characters and mark unsupported RDS codes."""
    return "".join(chr(b) if 32 <= b <= 126 else "\ufffd" for b in data).rstrip()


class _Segments:
    def __init__(self, count: int, terminator: bytes | None = None):
        self.count = count
        self.terminator = terminator
        self.parts: list[bytes] = []
        self.complete: str | None = None

    def add(self, index: int, data: bytes) -> None:
        if index == len(self.parts) - 1 and self.parts[index] == data:
            return
        if index != len(self.parts):
            self.parts.clear()
            if index != 0:
                return
        end = b""
        if self.terminator is not None:
            data, end, _ = data.partition(self.terminator)
        self.parts.append(data)
        if len(self.parts) == self.count or end:
            self.complete = _display(b"".join(self.parts))
            self.parts.clear()


def decode_multiplex(samples: Iterable[float], sample_rate: float) -> BroadcastText:
    """Decode a contiguous generated multiplex before mono filtering or resampling.

    Assumes a fixed 57 kHz carrier and 1187.5 bit/s clock. A complete label needs
    segments 0 through 3. RadioText ends at a carriage return or segment 15.
    """
    if not math.isfinite(sample_rate) or sample_rate <= 0:
        raise ValueError("sample_rate must be finite and positive")
    if sample_rate < 2 * (_CARRIER + 2 * _BIT_RATE):
        return BroadcastText(None, None, None, ())

    groups = tuple(_groups(_symbols(samples, sample_rate)))
    station_id = None
    name = _Segments(4)
    text = _Segments(16, b"\r")
    text_key = None
    for group in groups:
        if group.errors:
            name.parts.clear()
            text.parts.clear()
            continue
        pi, b, c, d = group.words
        if pi != station_id:
            station_id = pi
            name = _Segments(4)
            text = _Segments(16, b"\r")
            text_key = None
        kind = b >> 12
        if kind == 0:
            name.add(b & 3, d.to_bytes(2, "big"))
        elif kind == 2:
            version_b = bool(b & 0x800)
            key = (version_b, b & 0x10)
            if key != text_key:
                text = _Segments(16, b"\r")
                text_key = key
            data = d.to_bytes(2, "big")
            if not version_b:
                data = c.to_bytes(2, "big") + data
            text.add(b & 15, data)
    return BroadcastText(station_id, name.complete, text.complete, groups)
