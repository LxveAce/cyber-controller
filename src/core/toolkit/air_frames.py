"""Offline Mode S candidates from generated IQ and escaped Beast records."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable

from src.core.aircraft import modes


@dataclass(frozen=True, slots=True)
class AirFrame:
    source: str
    status: str
    timestamp_utc: float | None
    frame_hex: str | None = None
    message: modes.ModeSMessage | None = None
    clock_quality: str = "anchored"


def _candidate(source: str, timestamp: float, payload: bytes,
               clock_quality: str = "anchored") -> AirFrame:
    frame_hex = payload.hex().upper()
    message = modes.decode(frame_hex, timestamp)
    return AirFrame(source, "valid" if message is not None else "corrupt",
                    timestamp, frame_hex, message, clock_quality)


def iq_frames(samples: Iterable[complex], sample_rate: int, start_utc: float,
              *, threshold: float = 0.5) -> tuple[AirFrame, ...]:
    """Read generated 1090 MHz pulse envelopes at integral half-microsecond spacing.

    The caller supplies already sampled complex baseband. No receiver is opened.
    """
    if type(sample_rate) is not int or sample_rate < 2_000_000 or sample_rate % 2_000_000:
        raise ValueError("sample_rate must be a multiple of 2000000")
    if not math.isfinite(start_utc) or not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("invalid clock or threshold")
    half = sample_rate // 2_000_000
    magnitudes = []
    for sample in samples:
        value = complex(sample)
        if not math.isfinite(value.real) or not math.isfinite(value.imag):
            raise ValueError("nonfinite IQ sample")
        magnitudes.append(abs(value))
    chips = [sum(magnitudes[i:i + half]) / half >= threshold
             for i in range(0, len(magnitudes) - half + 1, half)]
    preamble = (1, 0, 1, 0, 0, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 0)
    outcomes = []
    index = 0
    while index + 16 <= len(chips):
        if tuple(chips[index:index + 16]) != preamble:
            index += 1
            continue
        stamp = start_utc + index * half / sample_rate
        data = chips[index + 16:index + 16 + 224]
        if len(data) < 10:
            outcomes.append(AirFrame("iq", "clipped", stamp))
            break
        first = data[0::2]
        second = data[1::2]
        df = int("".join("1" if bit else "0" for bit in first[:5]), 2)
        bits = 56 if df in (4, 5, 11) else 112
        if len(data) < bits * 2:
            outcomes.append(AirFrame("iq", "clipped", stamp))
            break
        if any(a == b for a, b in zip(first[:bits], second[:bits])):
            outcomes.append(AirFrame("iq", "corrupt", stamp))
            index += 16 + bits * 2
            continue
        value = int("".join("1" if bit else "0" for bit in first[:bits]), 2)
        outcomes.append(_candidate("iq", stamp, value.to_bytes(bits // 8, "big")))
        index += 16 + bits * 2
    return tuple(outcomes)


def beast_frames(data: bytes, start_utc: float) -> tuple[AirFrame, ...]:
    """Read escaped Beast binary Mode S records with a 12 MHz receiver clock."""
    if type(data) is not bytes or not math.isfinite(start_utc):
        raise ValueError("invalid Beast input or clock")
    sizes = {0x32: 7, 0x33: 14}
    outcomes = []
    index = 0
    previous: int | None = None
    wraps = 0
    while index < len(data):
        if data[index] != 0x1A:
            outcomes.append(AirFrame("beast", "corrupt", None))
            index = data.find(b"\x1a", index + 1)
            if index < 0:
                break
            continue
        if index + 1 == len(data):
            outcomes.append(AirFrame("beast", "clipped", None))
            break
        kind = data[index + 1]
        index += 2
        if kind not in sizes:
            outcomes.append(AirFrame("beast", "corrupt", None))
            continue
        needed = 7 + sizes[kind]
        record = bytearray()
        broken = False
        while len(record) < needed and index < len(data):
            byte = data[index]
            index += 1
            if byte == 0x1A:
                if index == len(data):
                    index -= 1
                    break
                if data[index] != 0x1A:
                    index -= 1
                    broken = True
                    break
                index += 1
            record.append(byte)
        if broken:
            outcomes.append(AirFrame("beast", "corrupt", None))
            continue
        if len(record) < needed:
            outcomes.append(AirFrame("beast", "clipped", None))
            break
        ticks = int.from_bytes(record[:6], "big")
        if previous is not None and ticks < previous:
            if previous - ticks <= 1 << 47:
                outcomes.append(AirFrame("beast", "corrupt", None, clock_quality="out_of_order"))
                previous = ticks
                continue
            wraps += 1
        previous = ticks
        quality = "wrapped" if wraps else "anchored"
        outcomes.append(_candidate("beast", start_utc + (ticks + wraps * (1 << 48)) / 12_000_000,
                                   bytes(record[7:]), quality))
    return tuple(outcomes)
