"""Meshtastic boot and debug log viewer.

The firmware discards plain-text commands. Control and structured telemetry use
length-delimited ToRadio and FromRadio protobuf messages over the StreamAPI. This text
parser only reports raw lines as info. Flashing belongs to the profile layer.
"""

from __future__ import annotations

from src.models.action import TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent


class MeshtasticProtocol(BaseProtocol):
    """Read the Meshtastic text log without interpreting binary frames."""

    @property
    def protocol_name(self) -> str:
        return "meshtastic"

    capabilities = frozenset({"lora", "mesh"})

    # The protobuf StreamAPI discards plain text writes.
    driver_type = "stream"

    def parse_line(self, line: str) -> ParsedEvent | None:
        """Report non-empty lines verbatim as info. Blank lines return None. Only the
        protobuf stream can establish nodes, positions and messages.
        """
        line = line.strip()
        if not line:
            return None
        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    def get_commands(self) -> list[CommandInfo]:
        """Return an empty list so the UI offers no text commands the firmware would
        discard. Control requires a StreamAPI backend or the meshtastic CLI.
        """
        return []

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Required by BaseProtocol. Meshtastic discards text on the serial port."""
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        """Return True if the line looks like Meshtastic output (best effort)."""
        markers = ("Meshtastic", "meshtastic", "ToRadio", "FromRadio")
        return any(m in line for m in markers)


TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
}


# Leave the broadcast map empty until it can send protobuf frames. Text commands would appear to
# succeed without reaching the device.
BROADCAST_CAPABILITIES: dict = {}
