"""Offline Nexus-TH weather readings from a recorded burst.

The Nexus-TH format is documented in merbanan/rtl_433, src/devices/nexus.c.
Each 36-bit word starts with the most significant bit and carries
8 ID bits, 2 flags, 2 channel bits,
12 signed temperature bits in tenths of a degree Celsius, four ones,
and 8 bits of relative humidity. There is no checksum. We require
matching repeats, which cannot detect identical damage to every copy.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from typing import Literal

from .pulse_trace import MAX_DURATION_US, MAX_INTERVALS, MAX_TOTAL_US, PulseInterval

_FRAME_INTERVALS = 2 * (1 + 36)


@dataclass(frozen=True, slots=True)
class Reading:
    source: Literal["recorded pulses", "decoder JSON"]
    sensor_id: int
    channel: int
    temperature_c: float
    humidity_percent: int

    protocol = "Nexus-TH"
    temperature_unit = "°C"
    humidity_unit = "% RH"


@dataclass(frozen=True, slots=True)
class Comparison:
    recorded: Reading
    imported: Reading

    @property
    def temperature_matches(self) -> bool:
        return self.recorded.temperature_c == self.imported.temperature_c

    @property
    def humidity_matches(self) -> bool:
        return self.recorded.humidity_percent == self.imported.humidity_percent


@dataclass(frozen=True, slots=True)
class RejectedBurst:
    pulses: tuple[PulseInterval, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class DecodedBurst:
    pulses: tuple[PulseInterval, ...]
    reading: Reading

    def compare_json(self, text: str) -> Comparison:
        """Compare one rtl_433 JSON line for the same sensor and channel."""
        if not isinstance(text, str) or len(text) > 16_384:
            raise ValueError("Expected a decoder JSON line of at most 16384 characters.")
        try:
            row = json.loads(text, object_pairs_hook=_unique_fields, parse_constant=_invalid_number)
        except RecursionError as exc:
            raise ValueError("Decoder JSON is nested too deeply.") from exc
        if not isinstance(row, dict) or row.get("model") != Reading.protocol:
            raise ValueError("Expected a Nexus-TH decoder record.")
        sensor_id, channel = row.get("id"), row.get("channel")
        if (
            type(sensor_id) is not int or sensor_id != self.reading.sensor_id
            or type(channel) is not int or channel != self.reading.channel
        ):
            raise ValueError("Decoder record must have the same sensor ID and channel.")
        temperature, humidity = row.get("temperature_C"), row.get("humidity")
        if type(temperature) not in (int, float) or not -50 <= temperature <= 70:
            raise ValueError("Expected temperature_C between -50 and 70.")
        if type(humidity) is not int or not 0 <= humidity <= 100:
            raise ValueError("Expected humidity as a whole percentage between 0 and 100.")
        imported = Reading("decoder JSON", sensor_id, channel, float(temperature), humidity)
        return Comparison(self.reading, imported)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate decoder field.")
    return fields


def _invalid_number(_value: str) -> None:
    raise ValueError("Invalid JSON number.")


def _fits(pulse: PulseInterval, nominal_us: int) -> bool:
    # Keep the entire uncertainty interval inside a conservative 20% window.
    return abs(pulse.duration_us - nominal_us) + pulse.uncertainty_us <= nominal_us * 0.2


def decode_pulses(intervals: Iterable[PulseInterval]) -> DecodedBurst | RejectedBurst:
    """Read one aligned burst, from the first sync mark through the last data gap.

    Each 500 µs mark precedes a 4000 µs sync gap or a 1000/2000 µs zero/one gap.
    Retain the supplied intervals even when no reading can be established.
    """
    pulses = tuple(islice(intervals, MAX_INTERVALS + 1))
    if len(pulses) > MAX_INTERVALS:
        raise ValueError("Too many pulse intervals.")
    if not pulses or len(pulses) % _FRAME_INTERVALS:
        return RejectedBurst(pulses, "Expected complete 36-bit frames with sync gaps.")
    if len(pulses) == _FRAME_INTERVALS:
        return RejectedBurst(pulses, "A second copy is required to check the reading.")

    expected_start = pulses[0].start_us
    for index, pulse in enumerate(pulses):
        if (
            pulse.complete is not True
            or not 0 <= pulse.start_us <= MAX_TOTAL_US
            or not 0 < pulse.duration_us <= MAX_DURATION_US
            or not 0 <= pulse.uncertainty_us <= MAX_DURATION_US
            or not math.isclose(pulse.start_us, expected_start, rel_tol=0, abs_tol=1e-6)
        ):
            return RejectedBurst(pulses, "Incomplete, discontinuous or uncertain timing.")
        expected_start = pulse.start_us + pulse.duration_us
        if index % 2 == 0:
            if pulse.kind != "mark" or not _fits(pulse, 500):
                return RejectedBurst(pulses, "Invalid mark.")
        elif pulse.kind != "space":
            return RejectedBurst(pulses, "Expected a gap after each mark.")

    previous = None
    for start in range(0, len(pulses), _FRAME_INTERVALS):
        if not _fits(pulses[start + 1], 4000):
            return RejectedBurst(pulses, "Missing sync gap.")
        word = 0
        for gap in pulses[start + 3 : start + _FRAME_INTERVALS : 2]:
            word <<= 1
            if _fits(gap, 2000):
                word |= 1
            elif not _fits(gap, 1000):
                return RejectedBurst(pulses, "Unrecognized data gap.")
        if previous is not None and previous != word:
            return RejectedBurst(pulses, "Repeated frames disagree.")
        previous = word

    if (word >> 8) & 0xF != 0xF:
        return RejectedBurst(pulses, "Invalid fixed bits.")
    tenths = (word >> 12) & 0xFFF
    if tenths & 0x800:
        tenths -= 0x1000
    humidity = word & 0xFF
    if not -500 <= tenths <= 700 or humidity > 100:
        return RejectedBurst(pulses, "Reading outside the supported weather range.")
    sensor_id = word >> 28
    channel = ((word >> 24) & 3) + 1
    reading = Reading("recorded pulses", sensor_id, channel, tenths / 10, humidity)
    return DecodedBurst(pulses, reading)
