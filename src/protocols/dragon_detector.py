"""Line protocol for a USB Dragon Detector."""

from __future__ import annotations

import re

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

NAME = "dragon-detector"
_ALERT = re.compile(r"ALERT ([^:]+): (?:(.*?) / )?(-?\d{1,3}) dBm / (.+)")
_VERSION = re.compile(r"BADGE_INFO (\S+)")


class DragonDetectorProtocol(BaseProtocol):
    def __init__(self) -> None:
        self.dropped = 0

    @property
    def protocol_name(self) -> str:
        return NAME

    def parse_line(self, line: str) -> ParsedEvent | None:
        if len(line.encode("utf-8", errors="replace")) > 512:
            self.dropped += 1
            return None
        match = _ALERT.fullmatch(line)
        if match is not None:
            title, name, rssi, evidence = match.groups()
            return ParsedEvent("dragon_alert", {"title": title, "name": name or "", "rssi": int(rssi), "evidence": evidence}, line)
        match = _VERSION.fullmatch(line)
        if match is not None:
            return ParsedEvent("dragon_info", {"version": match.group(1)}, line)
        return None

    def get_commands(self) -> list[CommandInfo]:
        return [CommandInfo("badge info", "query", "Read detector version", danger="")]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        return cmd

    def identify(self, line: str) -> bool:
        if len(line.encode("utf-8", errors="replace")) > 512:
            return False
        return _ALERT.fullmatch(line) is not None or _VERSION.fullmatch(line) is not None
