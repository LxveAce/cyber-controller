"""Dragon Detector: a USB detector that prints one alert a line.

Its lines are named here so that a port is known as one. Nothing of them is read yet.
"""

from __future__ import annotations

import re

from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

#: Fixed: the registry, Identify and the drive's board feed know the detector by this name.
NAME = "dragon-detector"

# ``ALERT <title>: [<name> / ]<rssi> dBm / <evidence>`` and ``BADGE_INFO <version>``.
_OWN_LINE = re.compile(r"ALERT [^:]+: (?:.* / )?-?\d{1,3} dBm / |BADGE_INFO \S")


class DragonDetectorProtocol(BaseProtocol):
    """The detector's name and the lines that tell it."""

    @property
    def protocol_name(self) -> str:
        return NAME

    def parse_line(self, line: str) -> ParsedEvent | None:
        return None

    def get_commands(self) -> list[CommandInfo]:
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        return cmd

    def identify(self, line: str) -> bool:
        return _OWN_LINE.match(line) is not None
