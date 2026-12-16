"""Review saved Dragon Detector replies from one connection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from src.protocols.dragon_detector import DragonDetectorProtocol


_VERSION = r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}"
_BADGE = re.compile(
    rf"(BADGE_INFO {_VERSION}) (?:(?:240|360|410|412|466|480) (?:READY|NO_STORAGE)|240 LITE) "
    r"[A-Za-z0-9][A-Za-z0-9.+/ -]{0,62}[A-Za-z0-9]"
)
_STATUS = re.compile(
    r"CLOCK_STATUS rtc=([01]) valid=([01]) epoch=(0|[1-9][0-9]{0,9}) offset=(0|-?[1-9][0-9]{0,2})"
)
_HARDWARE = re.compile(r"CLOCK_HARDWARE detected=([01]) valid=([01]) epoch=(0|[1-9][0-9]{0,9})")


@dataclass(frozen=True)
class SavedDragonReply:
    """One received line without its terminator, optionally dated at capture."""

    connection_id: str
    line: str
    host_time: datetime | None = None


@dataclass(frozen=True)
class ClockReading:
    """Hardware reads have no local offset. Neither kind proves retention."""

    rtc_detected: bool
    epoch: int
    offset_minutes: int | None
    host_time: datetime | None

    @property
    def valid(self) -> bool:
        return self.epoch != 0

    @property
    def drift_seconds(self) -> float | None:
        if not self.valid or self.host_time is None:
            return None
        return self.epoch - self.host_time.timestamp()

    @property
    def matches_host(self) -> bool | None:
        """Compare UTC instants and, for wall time, the saved local offsets."""
        drift = self.drift_seconds
        if drift is None or self.host_time is None:
            return None
        return abs(drift) <= 10 and (
            self.offset_minutes is None or self.host_time.utcoffset() == timedelta(minutes=self.offset_minutes)
        )

    @property
    def device_time(self) -> datetime | None:
        """Local time for comparison with the display. Hardware reads supply UTC only."""
        if not self.valid or self.offset_minutes is None:
            return None
        return datetime.fromtimestamp(self.epoch, timezone(timedelta(minutes=self.offset_minutes)))


@dataclass(frozen=True)
class DragonClockReview:
    connection_id: str
    version: str | None
    display_version_matches: bool | None
    readings: tuple[ClockReading, ...]


def _clock_reading(reply: SavedDragonReply) -> ClockReading:
    match = _STATUS.fullmatch(reply.line)
    offset = None
    if match:
        offset = int(match[4])
        if not -720 <= offset <= 840:
            raise ValueError("Clock offset is outside the supported range.")
    else:
        match = _HARDWARE.fullmatch(reply.line)
        if not match:
            raise ValueError("Unsupported Dragon Detector reply format.")

    detected, valid, epoch = match[1] == "1", match[2] == "1", int(match[3])
    if valid and offset is None and not detected:
        raise ValueError("Hardware time requires a detected clock.")
    if (valid and not 946684800 <= epoch <= 4102444799) or (not valid and epoch != 0):
        raise ValueError("Clock epoch disagrees with the reported validity.")
    return ClockReading(detected, epoch, offset, reply.host_time)


def review_dragon_clock(
    replies: list[SavedDragonReply] | tuple[SavedDragonReply, ...], *, displayed_version: str | None = None
) -> DragonClockReview:
    """Review a single saved connection in capture order. Split replays at reconnects."""
    if not isinstance(replies, (list, tuple)) or not 1 <= len(replies) <= 10_000:
        raise ValueError("Provide a list or tuple of 1 to 10000 saved replies.")
    if displayed_version is not None and (
        not isinstance(displayed_version, str) or not re.fullmatch(_VERSION, displayed_version)
    ):
        raise ValueError("Expected a displayed version with three numeric parts.")

    protocol = DragonDetectorProtocol()
    connection_id = ""
    version = None
    readings = []
    for reply in replies:
        if not isinstance(reply, SavedDragonReply) or not isinstance(reply.line, str):
            raise ValueError("Expected a saved Dragon Detector reply.")
        if not isinstance(reply.connection_id, str) or not reply.connection_id.strip():
            raise ValueError("Each reply needs a connection identifier.")
        if connection_id and connection_id != reply.connection_id:
            raise ValueError("Review each connection separately after a reconnect.")
        connection_id = reply.connection_id
        if len(reply.line) > 512 or len(reply.line.encode(errors="replace")) > 512:
            raise ValueError("Reply exceeds 512 bytes.")
        if reply.host_time is not None and (
            not isinstance(reply.host_time, datetime) or reply.host_time.utcoffset() is None
        ):
            raise ValueError("Saved host time needs a UTC offset.")

        if not reply.line.startswith("BADGE_INFO "):
            readings.append(_clock_reading(reply))
            continue

        badge = _BADGE.fullmatch(reply.line)
        if not badge:
            raise ValueError("Unsupported badge format. Expected version, resolution, status and board name.")
        # The protocol accepts only the short prefix of a complete badge reply.
        event = protocol.parse_line(badge[1])
        if event is None or event.event_type != "dragon_info":
            raise ValueError("Unrecognized badge version.")
        if version is not None and version != event.data["version"]:
            raise ValueError("Conflicting firmware versions in one connection.")
        version = event.data["version"]

    matches = None if version is None or displayed_version is None else version == displayed_version
    return DragonClockReview(connection_id, version, matches, tuple(readings))
