"""Line protocol for a USB Dragon Detector."""

from __future__ import annotations

import re
from typing import Annotated

from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import Event, Length, Range, record

NAME = "dragon-detector"
_ALERT = re.compile(r"ALERT ([^:]+): (?:(.*?) / )?(-?\d{1,3}) dBm / (.+)")
_VERSION = re.compile(r"BADGE_INFO (\S+)")


_Text = Annotated[str, Length(0, 512)]


@record
class DragonAlert(Event):
    OLD = "dragon_alert"
    OLD_KEYS = {"title": "title", "name": "name", "rssi": "rssi", "evidence": "evidence"}
    title: _Text
    name: _Text
    rssi: Annotated[int, Range(-999, 999)]
    evidence: _Text


@record
class DragonInfo(Event):
    OLD = "dragon_info"
    OLD_KEYS = {"version": "version"}
    version: _Text


class DragonDetectorProtocol(BaseProtocol):
    def __init__(self) -> None:
        self.dropped = 0

    @property
    def protocol_name(self) -> str:
        return NAME

    def parse_line(self, line: str) -> Event | None:
        if len(line.encode("utf-8", errors="replace")) > 512:
            self.dropped += 1
            return None
        match = _ALERT.fullmatch(line)
        if match is not None:
            title, name, rssi, evidence = match.groups()
            return DragonAlert.of("dragon_detector", title=title, name=name or "",
                                  rssi=int(rssi), evidence=evidence)
        match = _VERSION.fullmatch(line)
        if match is not None:
            return DragonInfo.of("dragon_detector", version=match.group(1))
        return None

    def get_commands(self) -> list[CommandInfo]:
        return [CommandInfo("badge info", "query", "Read detector version", danger="")]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        return cmd

    def identify(self, line: str) -> bool:
        if len(line.encode("utf-8", errors="replace")) > 512:
            return False
        return _ALERT.fullmatch(line) is not None or _VERSION.fullmatch(line) is not None
