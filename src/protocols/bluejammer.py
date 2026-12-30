"""BlueJammer-V2 protocol — informational telemetry parser (NO command channel).

BlueJammer-V2 (EmenstaNougat) is a two-board 2.4 GHz RF-research rig. It exposes **no interactive
serial CLI**: the ESP32 "jamming engine" accepts no serial commands — its only control is the
physical button and the BW16-hosted web UI (http://192.168.1.1 on the device's own AP) — and its
serial output is read-only telemetry that the BW16 forwards into that web UI.

So this protocol is **informational only**: it parses boot / mode / nRF status lines into ``info`` /
``status`` events and identifies the firmware on its banner. :meth:`get_commands` returns an EMPTY
list because BlueJammer-V2 exposes no interactive serial CLI — this parser is telemetry-only and
never keys the transmitter over the serial monitor. Mode control is kept apart from this parser in
``core.bluejammer_control``, which drives the device's own web UI. It refuses a jamming mode
unless the caller passes ``confirm_unsafe``, never holds back STOP/Idle, and sends nothing until a
control map captured from the user's own hardware is loaded. No page offers it yet.
"""

from __future__ import annotations

import re
from typing import Annotated

from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import _LINE, Event, Length, LineKind, TextLine, record

# The closed firmware's tag format is unconfirmed on hardware. Treat bracketed text as status
# and other lines as information.
_RE_TAG = re.compile(r"^\[(?P<tag>[A-Za-z0-9_]+)\]\s*(?P<msg>.*)$")

_Text = Annotated[str, Length(0, _LINE)]


@record
class BlueJammerFault(Event):
    """The board says something failed."""

    OLD = "status"
    OLD_KEYS = {"tag": "tag", "message": "message", "ok": "ok"}
    tag: _Text
    message: _Text | None
    ok: bool


@record
class BlueJammerSaid(Event):
    """A line with any other tag."""

    OLD = "info"
    OLD_KEYS = {"tag": "tag", "message": "message"}
    tag: _Text
    message: _Text | None


class BlueJammerProtocol(BaseProtocol):
    """Telemetry-only parser for BlueJammer-V2 (no sendable serial commands)."""

    # Control lives on the device and its web UI. There is no serial command channel.
    driver_type = "controlmap"

    @property
    def protocol_name(self) -> str:
        return "bluejammer"

    def parse_line(self, line: str) -> Event | None:
        text = line.strip()
        if not text:
            return None
        m = _RE_TAG.match(text)
        if m:
            tag = m.group("tag").upper()
            message = m.group("msg").strip() or None
            if tag in ("ERROR", "FAIL", "FAULT"):
                return BlueJammerFault.of("bluejammer", tag=tag, message=message, ok=False)
            return BlueJammerSaid.of("bluejammer", tag=tag, message=message)
        # The reader may have cut a line past the bound, so the record is given all of it and
        # refuses it.
        return TextLine.of("bluejammer", text=text if len(line) <= _LINE else str(line),
                           kind=LineKind.INFO)

    def get_commands(self) -> list[CommandInfo]:
        # The serial monitor has no command channel. Separate web controls require consent.
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        # No command channel exists; return the text verbatim if anything ever calls this.
        return cmd

    def identify(self, line: str) -> bool:
        """Recognise BlueJammer-V2 boot/telemetry banners."""
        markers = (
            "BlueJammer",
            "BlueJ-V2",
            "@emensta",
            "NoConn1337",
            "nRF24",
            "NRF24",
        )
        return any(m in line for m in markers)
