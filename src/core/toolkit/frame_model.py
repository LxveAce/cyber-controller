from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

from .block_file import Interface


@dataclass(frozen=True, slots=True)
class FramePacket:
    section: int
    interface: int
    ordinal: int
    source_offset: int | None
    timestamp_ticks: int | None
    timestamp_scale: Fraction | None
    link_type: int
    original_length: int
    captured: bytes
    source_interfaces: tuple[Interface, ...] = field(default=(), compare=False, repr=False)

    def __post_init__(self) -> None:
        for name in ("section", "interface", "ordinal", "link_type", "original_length"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        if self.source_offset is not None and (
            type(self.source_offset) is not int or self.source_offset < 0
        ):
            raise ValueError("source_offset must be a nonnegative integer or None")
        if (self.timestamp_ticks is None) != (self.timestamp_scale is None):
            raise ValueError("timestamp ticks and scale must be present together")
        if self.timestamp_ticks is not None and type(self.timestamp_ticks) is not int:
            raise ValueError("timestamp_ticks must be an integer")
        if self.timestamp_scale is not None and (
            type(self.timestamp_scale) is not Fraction or self.timestamp_scale <= 0
        ):
            raise ValueError("timestamp_scale must be a positive Fraction")
        if type(self.captured) is not bytes:
            raise ValueError("captured must be bytes")
        if len(self.captured) > self.original_length:
            raise ValueError("captured bytes exceed original length")

    @property
    def captured_length(self) -> int:
        return len(self.captured)

    @property
    def truncated(self) -> bool:
        return self.captured_length < self.original_length

    def to_record(self) -> dict[str, object]:
        scale = self.timestamp_scale
        return {
            "section": self.section,
            "interface": self.interface,
            "ordinal": self.ordinal,
            "source_offset": self.source_offset,
            "timestamp_ticks": self.timestamp_ticks,
            "timestamp_scale": None if scale is None else [scale.numerator, scale.denominator],
            "link_type": self.link_type,
            "original_length": self.original_length,
            "captured_hex": self.captured.hex(),
        }

    @classmethod
    def from_record(cls, record: dict[str, object]) -> FramePacket:
        if type(record) is not dict:
            raise ValueError("frame record must be an object")
        scale = record.get("timestamp_scale")
        if scale is not None:
            if (
                type(scale) is not list or len(scale) != 2
                or any(type(part) is not int for part in scale)
                or scale[1] <= 0
            ):
                raise ValueError("timestamp_scale must have an integer numerator and positive denominator")
            scale = Fraction(scale[0], scale[1])
        captured_hex = record.get("captured_hex")
        if type(captured_hex) is not str:
            raise ValueError("captured_hex must be a string")
        try:
            captured = bytes.fromhex(captured_hex)
        except ValueError as error:
            raise ValueError("captured_hex is invalid") from error
        try:
            return cls(
                section=record["section"],
                interface=record["interface"],
                ordinal=record["ordinal"],
                source_offset=record["source_offset"],
                timestamp_ticks=record["timestamp_ticks"],
                timestamp_scale=scale,
                link_type=record["link_type"],
                original_length=record["original_length"],
                captured=captured,
            )
        except KeyError as error:
            raise ValueError(f"missing frame field: {error.args[0]}") from error
