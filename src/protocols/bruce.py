"""Bruce protocol — serial parser for Bruce multi-tool firmware.

Bruce is a multi-tool firmware for ESP32 boards (CYD, Cardputer, M5Stack, …).
Its serial interface is a Flipper-CLI-style shell: it echoes the command it is
running, prints any output, then reports a pass/fail result and re-draws the
prompt. The radio/menu features (WiFi / BLE / NFC scanning and attacks) are
driven from the on-device UI, the loader, or the JS interpreter — they are NOT
exposed as named serial commands. So this parser surfaces shell status/info
events only and never fabricates target discoveries.

Source-verified serial commands: info, free, uptime, reboot, ir rx, ir tx,
subghz rx, subghz tx, subghz tx_from_file, badusb run_from_file, loader open.

Example serial exchange:
    COMMAND: info
    Bruce v1.x | board: ...
    [CLI] Result: TRUE
    #
"""

from __future__ import annotations

import re

from src.models.action import ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# The shell echoes commands before running them.
_RE_COMMAND = re.compile(r"^COMMAND:\s*(.+)$")

# "[CLI] Result: TRUE" / "[CLI] Result: FALSE" — pass/fail of the last command.
_RE_CLI_RESULT = re.compile(r"\[CLI\]\s*Result:\s*(TRUE|FALSE)\b", re.IGNORECASE)


class BruceProtocol(BaseProtocol):
    """Parser and command formatter for Bruce firmware's serial CLI."""

    @property
    def protocol_name(self) -> str:
        return "bruce"

    capabilities = frozenset({"badusb", "ble", "ir", "nfc", "rfid", "subghz", "wifi"})

    def parse_line(self, line: str) -> ParsedEvent | None:
        line = line.strip()
        if not line:
            return None

        # Command echo: "COMMAND: <x>".
        m = _RE_COMMAND.match(line)
        if m:
            return ParsedEvent(
                event_type="command",
                data={"command": m.group(1).strip()},
                raw=line,
            )

        # Pass/fail result line: "[CLI] Result: TRUE" / "[CLI] Result: FALSE".
        m = _RE_CLI_RESULT.search(line)
        if m:
            result = m.group(1).upper()
            return ParsedEvent(
                event_type="status",
                data={"success": result == "TRUE", "result": result},
                raw=line,
            )

        if line == "#":
            return ParsedEvent(event_type="status", data={"prompt": True}, raw=line)

        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    def get_commands(self) -> list[CommandInfo]:
        """Bruce serial-CLI command set (source-verified).

        Only the commands the Bruce serial shell actually accepts are listed.
        The former WiFi/BLE/NFC entries were fabricated — there is no such
        serial command (those features live in the on-device menu / loader /
        JS interpreter) — so they are removed rather than shipped as broken
        buttons.
        """
        return [
            CommandInfo("info", "System", "Show device / firmware info"),
            CommandInfo("free", "System", "Show free heap memory"),
            CommandInfo("uptime", "System", "Show device uptime"),
            CommandInfo("reboot", "System", "Reboot device"),
            CommandInfo("ir rx", "IR", "Receive an IR signal"),
            CommandInfo("ir tx", "IR", "Transmit an IR signal"),
            CommandInfo("subghz rx", "SubGHz", "Receive SubGHz signals"),
            CommandInfo("subghz tx", "SubGHz", "Transmit a SubGHz signal", danger="lab-only"),
            CommandInfo("subghz tx_from_file", "SubGHz", "Replay a saved SubGHz capture",
                        danger="lab-only"),
            # ---- BadUSB ----
            CommandInfo("badusb run_from_file <script>", "BadUSB", "Run a BadUSB/Ducky script file", "script"),
            CommandInfo("loader open <app>", "Apps", "Open an app / module by name", "app"),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        """Return True if line looks like Bruce serial-CLI output."""
        markers = ("[CLI] Result:", "Bruce")
        return any(m in line for m in markers)


# These target actions require the device menu or JS. The serial CLI does not expose them.

TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
    TargetType.SUBGHZ: [
        TargetAction("SubGHz Replay", "subghz tx_from_file", "Replay captured SubGHz signal", ActionCategory.ATTACK),
        TargetAction("SubGHz Scan", "subghz rx", "Scan for SubGHz transmissions", ActionCategory.SCAN),
    ],
}


# Skip unsupported broadcast actions. Bruce lacks the corresponding Wi-Fi, BLE and stop
# commands.
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.SUBGHZ_SCAN: ((), "subghz rx"),
}
