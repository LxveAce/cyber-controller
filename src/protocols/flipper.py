"""Flipper protocol — serial parser for Flipper Zero CLI.

Flipper Zero communicates over a serial CLI with structured, tagged output.
This parser is ported from the universal-flasher-ui DeviceProtocol port, but
adapted to cyber-controller's BaseProtocol contract: it returns ParsedEvent
objects (event_type, data, raw) in the same style as ghost_esp.py instead of
Target objects.

Example serial lines:
    SubGhz: Protocol: Princeton | Bit: 24 | Key: 0x001234 | Freq: 433.92MHz | RSSI: -40.5
    NFC: Type: Mifare Classic 1K | UID: 04:AB:CD:EF | ATQA: 0004 | SAK: 08
    RFID: Type: EM4100 | Data: 01 02 03 04 05
    IR: Protocol: NEC | Address: 0x04 | Command: 0x08
    BT: Name: MyDevice | MAC: AA:BB:CC:DD:EE:FF | RSSI: -55
    Power: Battery: 85% | Charging: No | Voltage: 4.1V
"""

from __future__ import annotations

import re
import secrets
import string
from collections.abc import Callable

from src.models.action import PRINTS_USAGE, ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# --- Regex patterns for Flipper CLI output (ported verbatim) ---
# GROUNDING CAVEAT: these pipe-tag formats were ported from
# universal-flasher-ui, NOT grounded in the real Flipper Zero firmware. A source-check vs
# flipperdevices/flipperzero-firmware found the exact tags (e.g. `| ATQA:`) appear NOWHERE in the
# current firmware — so these likely do NOT match real Flipper CLI output (which is app-specific,
# largely multi-line, not one tagged line). The command side (CR-only line ending) IS
# firmware-verified; this READ/parse path is the un-grounded part. Needs HW/source validation
# before it can fire on a real Flipper; until then a non-match just falls through to generic info
# (no wrong output). Left as-is (no speculative rewrite without the real format + hardware).

# SubGHz: Protocol: ... | Key: ... | Freq: ...
_RE_SUBGHZ = re.compile(
    r"SubGhz:\s*Protocol:\s*(\w+)\s*\|.*?Key:\s*(\S+)\s*\|\s*Freq:\s*([\d.]+\s*MHz)"
)

# SubGHz with RSSI. The RSSI capture is a real float shape (not a permissive [\d.] run) so a malformed
# device line like "RSSI: 1.2.3" simply doesn't match — the subghz_found event still emits, just without
# rssi — instead of matching and raising ValueError out of the unguarded int(float()) in parse_line.
_RE_SUBGHZ_RSSI = re.compile(
    r"SubGhz:.*Freq:\s*([\d.]+\s*MHz)\s*\|\s*RSSI:\s*(-?\d+(?:\.\d+)?)"
)

# NFC: Type: ... | UID: ...
# The type capture is length-bounded ({1,64}?) so a long line MISSING the "|" delimiter can't drive
# O(n^2) regex backtracking (the lazy dot and following \s* overlap on whitespace): a device that
# streams a ~64 KiB un-terminated flush would otherwise pin the serial-reader thread for ~15-20s. A
# real NFC type ("Mifare Classic 1K") is far under 64 chars. Same guard on _RE_NFC_FULL and _RE_BT.
_RE_NFC = re.compile(
    r"NFC:\s*Type:\s*(.{1,64}?)\s*\|\s*UID:\s*([0-9A-Fa-f:]+)"
)

# NFC with ATQA+SAK
_RE_NFC_FULL = re.compile(
    r"NFC:\s*Type:\s*(.{1,64}?)\s*\|\s*UID:\s*([0-9A-Fa-f:]+)\s*\|\s*ATQA:\s*(\w+)\s*\|\s*SAK:\s*(\w+)"
)

# RFID: Type: ... | Data: ...
_RE_RFID = re.compile(
    r"RFID:\s*Type:\s*(\w+)\s*\|\s*Data:\s*(.+)"
)

# IR: Protocol: ... | Address: ... | Command: ...
_RE_IR = re.compile(
    r"IR:\s*Protocol:\s*(\w+)\s*\|\s*Address:\s*(\S+)\s*\|\s*Command:\s*(\S+)"
)

# BT: Name: ... | MAC: ... | RSSI: ...
_RE_BT = re.compile(
    r"BT:\s*Name:\s*(.{1,64}?)\s*\|\s*MAC:\s*([0-9A-Fa-f:]{17})\s*\|\s*RSSI:\s*(-?\d+)"
)

# Power: Battery: ... | Charging: ... | Voltage: ...
_RE_POWER = re.compile(
    r"Power:\s*Battery:\s*(\d+%)\s*\|\s*Charging:\s*(\w+)\s*\|\s*Voltage:\s*([\d.]+V)",
    re.IGNORECASE,
)


#: A probe's word: small letters, which every firmware gives back unchanged in its sentence for a
#: line that is no command, and enough of them that nobody guesses one within a probe's wait.
_WORD_LETTERS = string.ascii_lowercase
_WORD_LENGTH = 20

# What the command line prints, as a whole line, for a line that is no command. From 1.3 on in
# red, and on Momentum and RogueMaster with a command's name near it. Up to 1.2.0 the bell goes
# out first, while the sentence waits for the line end of the prompt.
_NOT_A_COMMAND = (
    r"(?:\x1b\[[0-9;]*m)*could not find command `{word}`, (?:try `help`|did you mean `[^`]*`\? "
    r"Use `help` to list all available commands)(?:\x1b\[[0-9;]*m)*"
    r"|\x07`{word}` command not found, use `help` or `\?` to list all available commands")


def new_word() -> str:
    """A fresh word for a probe, from the system's own source of randomness."""
    return "".join(secrets.choice(_WORD_LETTERS) for _ in range(_WORD_LENGTH))


def answers(word: str) -> Callable[[str], bool]:
    """A check of a whole line: whether it is the command line's own sentence for *word*, a line
    that is no command. Only a Flipper that read *word* a moment ago prints that."""
    pattern = re.compile(_NOT_A_COMMAND.format(word=re.escape(word)))
    return lambda line: pattern.fullmatch(line) is not None


class FlipperProtocol(BaseProtocol):
    """Parser and command formatter for Flipper Zero CLI."""

    # The Flipper CLI shell submits a line only on CR ("\r"); LF is ignored, so commands never execute.
    # (Verified against the firmware shell — see cc-firmware-comms-verification.md.)
    line_ending = "\r"
    # From firmware 1.3 on the USB serial service starts the command line when DTR goes high and
    # ends it when DTR goes low, and reads nothing the host sends while there is none.
    holds_dtr = True

    @property
    def protocol_name(self) -> str:
        return "flipper"

    capabilities = frozenset({"badusb", "ble", "ir", "nfc", "rfid", "subghz"})

    # ── Parsing ──────────────────────────────────────────────────────

    def parse_line(self, line: str) -> ParsedEvent | None:
        line = line.strip()
        if not line:
            return None

        # SubGHz signal
        m = _RE_SUBGHZ.search(line)
        if m:
            rssi: float | None = None
            rssi_m = _RE_SUBGHZ_RSSI.search(line)
            if rssi_m:
                # A huge-magnitude RSSI (e.g. hundreds of digits) makes float() return inf, and
                # int(inf) raises OverflowError — which would kill the reader thread. Treat any
                # unconvertible RSSI as "unknown" (None) rather than crashing the parse loop.
                try:
                    rssi = int(float(rssi_m.group(2)))
                except (ValueError, OverflowError):
                    rssi = None
            data = {
                "protocol": m.group(1),
                "key": m.group(2),
                "frequency": m.group(3).strip(),
            }
            if rssi is not None:
                data["rssi"] = rssi
            return ParsedEvent(event_type="subghz_found", data=data, raw=line)

        # NFC tag (full with ATQA/SAK) — try before the basic pattern
        m = _RE_NFC_FULL.search(line)
        if m:
            return ParsedEvent(
                event_type="nfc_found",
                data={
                    "nfc_type": m.group(1).strip(),
                    "uid": m.group(2),
                    "atqa": m.group(3),
                    "sak": m.group(4),
                },
                raw=line,
            )

        # NFC tag (basic)
        m = _RE_NFC.search(line)
        if m:
            return ParsedEvent(
                event_type="nfc_found",
                data={"nfc_type": m.group(1).strip(), "uid": m.group(2)},
                raw=line,
            )

        # RFID tag (125 kHz) — distinct from 13.56 MHz NFC; emit rfid_found so the ingestor keeps it as
        # an RFID target (keyed by the tag serial) instead of dropping it for a missing NFC uid.
        m = _RE_RFID.search(line)
        if m:
            serial = m.group(2).strip()
            return ParsedEvent(
                event_type="rfid_found",
                data={"rfid_type": m.group(1), "data": serial, "uid": serial},
                raw=line,
            )

        # IR signal
        m = _RE_IR.search(line)
        if m:
            return ParsedEvent(
                event_type="ir_found",
                data={
                    "protocol": m.group(1),
                    "address": m.group(2),
                    "command": m.group(3),
                },
                raw=line,
            )

        # Bluetooth device
        m = _RE_BT.search(line)
        if m:
            return ParsedEvent(
                event_type="ble_found",
                data={
                    "name": m.group(1).strip(),
                    "mac": m.group(2),
                    "rssi": int(m.group(3)),
                },
                raw=line,
            )

        # Power / battery status
        m = _RE_POWER.search(line)
        if m:
            return ParsedEvent(
                event_type="status",
                data={
                    "battery": m.group(1),
                    "charging": m.group(2),
                    "voltage": m.group(3),
                },
                raw=line,
            )

        # Unrecognised but non-empty
        return ParsedEvent(event_type="info", data={"message": line}, raw=line)

    # ── Commands ─────────────────────────────────────────────────────

    def get_commands(self) -> list[CommandInfo]:
        """Flipper Zero CLI command set (ported from source command catalog)."""
        return [
            # ---- System ----
            CommandInfo("device_info", "System", "Device / firmware info"),
            # loader_cli.c registers top-level "loader" with these real subcommands. Both are
            # pure CLI control (no radio/physical target), so CC can drive them over serial.
            # `loader open` needs the app name as an argument -> placeholder (P4 arg-entry).
            CommandInfo("loader list", "System", "List installed apps"),
            CommandInfo("loader open <app>", "System", "Launch installed app by name", "app"),
            # ---- SubGHz ----
            CommandInfo("subghz rx", "SubGHz", "Receive SubGHz signals"),
            CommandInfo("subghz tx <key_hex> <freq_hz> <te_us> <repeat> <device>", "Offensive",
                        "Transmit a SubGHz key (bare 'subghz tx' transmits the built-in test key "
                        "0x0074BADE at 433.92 MHz, ten times)",
                        "key_hex freq_hz te_us repeat device", danger="lab-only"),
            CommandInfo("subghz decode_raw", "SubGHz", "Decode raw SubGHz recording"),
            # tx_from_file (subghz_cli.c:1157, usage:832): transmit a saved .sub; <path> required,
            # <repeat> defaults 10, <device> defaults 0 (internal CC1101).
            CommandInfo("subghz tx_from_file <file>", "Offensive",
                        "Transmit a saved .sub file (opt: <repeat> <device 0|1>)", "file",
                        danger="lab-only"),
            # ---- NFC ----
            # flipper nfc opens an interactive sub-REPL, discarding same-line args (nfc_cli.c:107).
            # So no nfc-subcmd one-liner works (detect/read/emulate all no-op). The bare nfc verb
            # opens the sub-shell; the operator then types scanner/emulate/dump + exit there.
            # (rfid, by contrast, is one-line-drivable.)
            CommandInfo("nfc", "NFC", "Open the interactive NFC sub-CLI (scanner/emulate/dump)"),
            # ---- RFID ----
            CommandInfo("rfid read", "RFID", "Read 125kHz RFID"),
            CommandInfo("rfid emulate <key_type> <key_data>", "Offensive",
                        "Emulate a 125kHz RFID tag (bare 'rfid emulate' only prints usage)",
                        "key_type key_data", danger="lab-only"),
            CommandInfo("rfid write <key_type> <key_data>", "Offensive",
                        "Write/clone a 125kHz tag onto a T5577 card", "key_type key_data",
                        danger="lab-only"),
            CommandInfo("rfid raw_emulate <file>", "Offensive",
                        "Emulate a raw-captured RFID signal from a file", "file", danger="lab-only"),
            # ---- IR ----
            CommandInfo("ir rx", "IR", "Receive IR signal"),
            CommandInfo("ir tx <protocol> <address> <command>", "Offensive",
                        "Transmit an IR signal (bare 'ir tx' only prints usage)",
                        "protocol address command", danger="lab-only"),
            CommandInfo("ir universal <remote> <signal>", "Offensive",
                        "Send a universal-remote IR signal (e.g. tv power)", "remote signal",
                        danger="lab-only"),
            # ---- Bluetooth ----
            CommandInfo("bt hci_info", "Bluetooth", "HCI / adapter state (bt info was a no-op)"),
            # ---- GPIO ----
            CommandInfo("gpio set <pin_name> <value>", "GPIO", "Set GPIO pin state (value 0 or 1)",
                        "pin_name 0|1"),
            CommandInfo("gpio read <pin_name>", "GPIO", "Read GPIO pin state", "pin_name"),
            # ---- Storage ----
            CommandInfo("storage list", "Storage", "List storage contents"),
            CommandInfo("storage read", "Storage", "Read file from storage"),
            # ---- Power ----
            # Battery info is `info power`, NOT `power info` (a no-op); power_cli.c = off/reboot/
            # reboot2dfu/5v/3v3 only.
            CommandInfo("info power", "Power", "Battery / charge / voltage info"),
            CommandInfo("power off", "Power", "Shut down the Flipper (drops the serial link)"),
            CommandInfo("power reboot", "Power", "Reboot Flipper"),
            CommandInfo("update install <path>", "Power",
                        "Install a firmware update from a .tgz on the SD card (bare 'update' only prints help)",
                        "path"),
        ]

    # ── Formatting ───────────────────────────────────────────────────

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Format a command for Flipper Zero serial CLI transmission."""
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    # No line claims a Flipper (``identify`` stays the base's): every line it prints can stand
    # inside a name another board prints from the air. It is known only by its answer to a word
    # (see ``answers``).


# --- Target actions: what this protocol can do to each target type ---

TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
    TargetType.SUBGHZ: [
        TargetAction("SubGHz Test Signal", "subghz tx",
                     "Sends the Flipper's built-in test signal: a fixed Princeton key at "
                     "433.92 MHz, ten times. It is not a replay of a captured signal.",
                     ActionCategory.ATTACK),
    ],
    # No NFC target action: nfc emulate no-ops as a one-liner (the flipper nfc CLI is an interactive
    # sub-REPL, nfc_cli.c:107). NFC is reached via the bare nfc REPL-entry command, not a target action.
    TargetType.RFID: [
        TargetAction("RFID Emulate", "rfid emulate",
                     "Emulate 125 kHz RFID tag via Flipper. " + PRINTS_USAGE,
                     ActionCategory.ATTACK, needs_argument=True),
    ],
    # No BLE target action: the stock Flipper CLI has no "bt spam" (BLE-spam is a separate custom app, not a
    # CLI command), so the prior phantom is removed rather than shipped broken.
}


# --- Unified Action Broadcast capability map (verb -> (pre_commands, command)).
# Commands are each firmware's NATIVE realization; absent verb == device skipped. ---
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)
from src.core.device_manager import CTRL_C  # noqa: E402

BROADCAST_CAPABILITIES = {
    BroadcastVerb.SUBGHZ_SCAN: ((), "subghz rx"),
    # The key alone, three presses in one write: a RAW file sent with subghz tx_from_file looks
    # for a press three times before it ends. No line end after it, no exit (it would close the
    # command line until DTR falls and rises again), no loader close (it would close an app a
    # person opened at the Flipper).
    BroadcastVerb.STOP_ALL: ((), CTRL_C * 3),
    # No BLE_SCAN: Flipper "bt hci_info" prints adapter info; it does NOT scan nearby BLE, so a
    # BLE-Scan fan-out honestly SKIPS a Flipper instead of running a no-op (phantom removed).
    # No BLE_SPAM: stock Flipper CLI has no "bt spam" command (phantom removed).
}

#: What STOP ALL says of a Flipper it sent its presses, for its port. The app reads nothing back.
STOP_ALL_SENT = (
    "Ctrl+C went to {port} three times. Whether the Flipper stopped is not known: the app does "
    "not read its answer. Ctrl+C ends a command running at its command line, such as subghz rx, "
    "rfid emulate or ir rx. It does not close an app open on the Flipper, and it does not leave "
    "the nfc shell. To leave an app, press Back on the Flipper. In a Sub-GHz chat the Flipper "
    "sends its leave message before it stops.")

#: What STOP ALL says of a Flipper it sent its presses while the port's DTR line was low (see
#: ``device_manager.FLIPPER_LINE_LOW``).
STOP_ALL_LINE_LOW = (
    "Ctrl+C went to {port} three times while the Flipper's command line was not open on this "
    "connection, because the port's DTR line is low. A Flipper on firmware 1.3 or later has not "
    "taken it. Whether the Flipper stopped is not known. Press Identify while the Flipper is "
    "idle, or mark the board as a Flipper Zero, and press STOP ALL again. Or stop it at the "
    "Flipper: press Back to leave an app.")
