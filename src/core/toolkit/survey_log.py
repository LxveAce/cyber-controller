"""Offline wireless observations with explicit receiver coverage and provenance."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

from src.core.field.observation import Observation
from src.core.field.source import SourceRef

from .frame_model import FramePacket


@dataclass(frozen=True, slots=True)
class Interval:
    receiver: str
    channel: int
    start: float
    end: float
    state: str

    def __post_init__(self) -> None:
        if not self.receiver or type(self.channel) is not int or not 1 <= self.channel <= 233:
            raise ValueError("Invalid receiver or channel")
        if self.state not in {"dwell", "missing"}:
            raise ValueError("Invalid interval state")
        if not all(type(t) in (int, float) and math.isfinite(t) for t in (self.start, self.end)) or self.end <= self.start:
            raise ValueError("Invalid interval bounds")


@dataclass(frozen=True, slots=True)
class PacketLocator:
    capture: str | None
    section: int
    interface: int
    ordinal: int
    offset: int | None

    def __post_init__(self) -> None:
        if self.capture is not None and (type(self.capture) is not str or not self.capture):
            raise ValueError("Invalid capture identifier")
        if any(type(value) is not int or value < 0 for value in (self.section, self.interface, self.ordinal)):
            raise ValueError("Invalid packet position")
        if self.offset is not None and (type(self.offset) is not int or self.offset < 0):
            raise ValueError("Invalid packet offset")

    @classmethod
    def from_frame(cls, capture: str | None, frame: FramePacket) -> PacketLocator:
        if capture is not None and not capture:
            raise ValueError("Empty capture identifier")
        return cls(capture, frame.section, frame.interface, frame.ordinal, frame.source_offset)


@dataclass(frozen=True, slots=True)
class SeenFrame:
    receiver: str
    observation: Observation
    locator: PacketLocator
    digest: str
    event_key: str | None
    duplicate: bool


@dataclass(frozen=True, slots=True)
class ChannelCount:
    receiver: str
    channel: int
    observations: int
    duplicates: int
    dwell_s: float
    missing_s: float


class SurveyLog:
    """Append complete records; replay discards one incomplete trailing line."""

    def __init__(self) -> None:
        self._intervals: list[Interval] = []
        self._frames: list[SeenFrame] = []
        self._lines: list[str] = []
        self._seen: set[tuple[str, str, str]] = set()

    @property
    def intervals(self) -> tuple[Interval, ...]:
        return tuple(self._intervals)

    @property
    def frames(self) -> tuple[SeenFrame, ...]:
        return tuple(self._frames)

    def add_interval(self, receiver: str, channel: int, start: float, end: float, *, state: str = "dwell") -> Interval:
        interval = Interval(receiver, channel, start, end, state)
        for earlier in self._intervals:
            if earlier.receiver == receiver and start < earlier.end and earlier.start < end:
                raise ValueError("Receiver intervals overlap")
        self._intervals.append(interval)
        self._write({"type": "interval", **vars_interval(interval)})
        return interval

    def add_frame(self, receiver: str, frame: FramePacket, *, heard_at: float,
                  channel: int, address: str, source: SourceRef | None = None,
                  capture: str | None = None, event_key: str | None = None,
                  rssi: int | None = None) -> SeenFrame:
        if type(receiver) is not str or not receiver or not isinstance(frame, FramePacket) or event_key == "":
            raise ValueError("Invalid frame input")
        if source is not None and not isinstance(source, SourceRef):
            raise ValueError("Invalid source")
        if event_key is not None and type(event_key) is not str:
            raise ValueError("Invalid event key")
        locator = PacketLocator.from_frame(capture, frame)
        observation = Observation.from_json({
            "kind": "wifi", "address": address, "address_type": "", "name": "",
            "name_hex": None, "auth": "", "auth_raw": None, "channel": channel,
            "frequency_mhz": None, "band": "", "rssi": rssi,
            "rssi_estimated": False, "flags": None, "mfgr_id": None,
            "rcois": "", "heard_at": heard_at, "received_at": heard_at,
            "lat": None, "lon": None, "alt_m": None, "accuracy_m": None,
            "source": (source or SourceRef("import", "unknown", "", None, False)).to_json(),
            "session_id": None, "seq": None, "advertisement_hex": None,
            "label": None,
        })
        digest = hashlib.sha256(frame.captured).hexdigest()
        identity = (receiver, event_key, digest) if event_key is not None else None
        duplicate = identity in self._seen if identity is not None else False
        item = SeenFrame(receiver, observation, locator, digest, event_key, duplicate)
        self._frames.append(item)
        if identity is not None:
            self._seen.add(identity)
        self._write({"type": "frame", "receiver": receiver,
                     "observation": observation.to_json(), "locator": vars_locator(locator),
                     "digest": digest, "event_key": event_key})
        return item

    @property
    def matched_events(self) -> int:
        groups: dict[tuple[str, str], set[str]] = {}
        for item in self._frames:
            if item.event_key is not None:
                groups.setdefault((item.event_key, item.digest), set()).add(item.receiver)
        return sum(len(receivers) > 1 for receivers in groups.values())

    def channel_counts(self) -> tuple[ChannelCount, ...]:
        keys = {(item.receiver, item.observation.channel) for item in self._frames}
        keys.update((item.receiver, item.channel) for item in self._intervals)
        return tuple(ChannelCount(receiver, channel,
            sum(item.receiver == receiver and item.observation.channel == channel for item in self._frames),
            sum(item.receiver == receiver and item.observation.channel == channel and item.duplicate for item in self._frames),
            sum(item.end - item.start for item in self._intervals if item.receiver == receiver and item.channel == channel and item.state == "dwell"),
            sum(item.end - item.start for item in self._intervals if item.receiver == receiver and item.channel == channel and item.state == "missing"))
            for receiver, channel in sorted(keys))

    def coverage(self, receiver: str, channel: int, at: float) -> str:
        if type(at) not in (int, float) or not math.isfinite(at):
            raise ValueError("Invalid time")
        for item in self._intervals:
            if item.receiver == receiver and item.channel == channel and item.start <= at < item.end:
                return item.state
        return "unknown"

    def lines(self) -> str:
        return "".join(self._lines)

    def _write(self, record: dict) -> None:
        self._lines.append(json.dumps({"version": 1, **record}, sort_keys=True, separators=(",", ":")) + "\n")

    @classmethod
    def replay(cls, data: str) -> SurveyLog:
        if type(data) is not str:
            raise ValueError("Log must be text")
        log = cls()
        for line in data.splitlines(keepends=True):
            if not line.endswith("\n"):
                break
            record = json.loads(line)
            if type(record) is not dict or record.get("version") != 1:
                raise ValueError("Unsupported log record")
            if record.get("type") == "interval":
                log.add_interval(record["receiver"], record["channel"], record["start"], record["end"], state=record["state"])
            elif record.get("type") == "frame":
                observation = Observation.from_json(record["observation"])
                locator = PacketLocator(**record["locator"])
                event_key = record["event_key"]
                digest = record["digest"]
                identity = (record["receiver"], event_key, digest) if event_key is not None else None
                duplicate = identity in log._seen if identity is not None else False
                log._frames.append(SeenFrame(record["receiver"], observation, locator, digest, event_key, duplicate))
                if identity is not None:
                    log._seen.add(identity)
                log._lines.append(line)
            else:
                raise ValueError("Unknown log record")
        return log


def vars_interval(item: Interval) -> dict:
    return {"receiver": item.receiver, "channel": item.channel, "start": item.start,
            "end": item.end, "state": item.state}


def vars_locator(item: PacketLocator) -> dict:
    return {"capture": item.capture, "section": item.section, "interface": item.interface,
            "ordinal": item.ordinal, "offset": item.offset}
