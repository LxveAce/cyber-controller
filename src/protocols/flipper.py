"""Flipper Zero CLI output varies by command. The CLI has no tagged one-line format for
SubGhz, NFC, RFID, IR, BT or Power. A Sub-GHz chat can print another device's text
verbatim, so describe a matching line without treating it as a signal.
"""

from __future__ import annotations

import re
import secrets
import string
from collections.abc import Callable
from enum import Enum
from typing import Annotated

from src.core.hearing import Hears
from src.models.action import PRINTS_USAGE, ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import _LINE, Event, Length, LineKind, TextLine, record


class Format(Enum):
    """The tagged one-line formats a line can look like."""

    SUBGHZ = "subghz"
    NFC = "nfc"
    RFID = "rfid"
    IR = "ir"
    BT = "bt"
    POWER = "power"


# None of these tags come from the checked firmware (official 1.0.1 to 1.5.1, Unleashed,
# Momentum or RogueMaster). Sub-GHz chat can repeat someone else's text verbatim. Treat tags as
# descriptions only. Bound the name to prevent quadratic backtracking when a delimiter is
# missing.
_TAGGED = {
    Format.SUBGHZ: re.compile(
        r"SubGhz:\s*Protocol:\s*\w+\s*\|.*?Key:\s*\S+\s*\|\s*Freq:\s*[\d.]+\s*MHz"),
    Format.NFC: re.compile(r"NFC:\s*Type:\s*.{1,64}?\s*\|\s*UID:\s*[0-9A-Fa-f:]+"),
    Format.RFID: re.compile(r"RFID:\s*Type:\s*\w+\s*\|\s*Data:\s*.+"),
    Format.IR: re.compile(r"IR:\s*Protocol:\s*\w+\s*\|\s*Address:\s*\S+\s*\|\s*Command:\s*\S+"),
    Format.BT: re.compile(
        r"BT:\s*Name:\s*.{1,64}?\s*\|\s*MAC:\s*[0-9A-Fa-f:]{17}\s*\|\s*RSSI:\s*-?\d+"),
    Format.POWER: re.compile(
        r"Power:\s*Battery:\s*\d+%\s*\|\s*Charging:\s*\w+\s*\|\s*Voltage:\s*[\d.]+V",
        re.IGNORECASE),
}


@record
class Lookalike(Event):
    """A line in one of the tagged formats. It may be another device's text, so it names no
    signal, tag or battery."""

    OLD = "info"
    OLD_KEYS = {"message": "message", "looks_like": "looks_like"}
    message: Annotated[str, Length(0, _LINE)]
    looks_like: Format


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


# What a Flipper's command line prints that other devices chose, by the command the app writes
# to start it. A Sub-GHz chat prints what it receives as it came, a line end and an escape among
# it (subghz_cli.c:1050-1065), on the console the Flipper answers on. The others are counted
# until their text is read: each Sub-GHz decoder's own text (subghz_cli.c:285-296), the nfc
# shell's commands, the system log, and the bytes of a file (storage_cli.c:199). From firmware
# 1.3 on the command line starts when DTR goes high, so only what the app wrote on this
# connection runs there. Nothing the app writes ends any of them in this record: three presses
# end a command only if the Flipper took them, which the app cannot know. And a Flipper prints
# no line that says one of them started, so none is read.
_CHAT = "a Sub-GHz chat"
_RECEIVE = "Sub-GHz receive"
_DECODE = "Sub-GHz decode"
_NFC = "the nfc shell"
_LOG = "the system log"
_FILE = "a file read from storage"
_STORED = "stored names and labels"
HEARS = Hears(
    questions={}, stops={},
    from_air=frozenset({_CHAT, _RECEIVE, _DECODE, _NFC, _LOG, _FILE, _STORED}),
    starts={("subghz", "chat"): _CHAT, ("subghz", "rx"): _RECEIVE,
            ("subghz", "decode_raw"): _DECODE, ("nfc",): _NFC, ("log",): _LOG,
            ("storage", "read"): _FILE, ("storage", "read_chunks"): _FILE,
            ("storage", "list"): _STORED, ("storage", "tree"): _STORED,
            ("storage", "info"): _STORED, ("storage", "extract"): _STORED},
    at_connect="", quiet_s=0, wait_s=0,
    # A chat's line is the Flipper's answer on the same console, so a name from the air can
    # write any line of its own.
    air_writes=True)


class FlipperProtocol(BaseProtocol):
    """Parser and command formatter for Flipper Zero CLI."""

    # The Flipper shell ignores LF and submits a line only on CR.
    line_ending = "\r"
    # From firmware 1.3 on the USB serial service starts the command line when DTR goes high and
    # ends it when DTR goes low, and reads nothing the host sends while there is none.
    holds_dtr = True
    HEARS = HEARS

    @property
    def protocol_name(self) -> str:
        return "flipper"

    capabilities = frozenset({"badusb", "ble", "ir", "nfc", "rfid", "subghz"})

    def parse_line(self, line: str) -> Event | None:
        text = line.strip()
        if not text:
            return None
        for looks_like, pattern in _TAGGED.items():
            if pattern.search(text):
                return Lookalike.of("flipper", message=text, looks_like=looks_like)
        # The reader may have cut a line past the bound, so the record is given all of it and
        # refuses it.
        return TextLine.of("flipper", text=text if len(line) <= _LINE else str(line),
                           kind=LineKind.INFO)

    def get_commands(self) -> list[CommandInfo]:
        """Flipper Zero CLI command set (ported from source command catalog)."""
        return [
            CommandInfo("device_info", "System", "Device / firmware info"),
            # loader_cli.c registers both subcommands. Opening an app requires a name.
            CommandInfo("loader list", "System", "List installed apps"),
            CommandInfo("loader open <app>", "System", "Launch installed app by name", "app"),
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
            # The NFC shell discards arguments on the opening line (nfc_cli.c).
            CommandInfo("nfc", "NFC", "Open the interactive NFC sub-CLI (scanner/emulate/dump)"),
            CommandInfo("rfid read", "RFID", "Read 125kHz RFID"),
            CommandInfo("rfid emulate <key_type> <key_data>", "Offensive",
                        "Emulate a 125kHz RFID tag (bare 'rfid emulate' only prints usage)",
                        "key_type key_data", danger="lab-only"),
            CommandInfo("rfid write <key_type> <key_data>", "Offensive",
                        "Write/clone a 125kHz tag onto a T5577 card", "key_type key_data",
                        danger="lab-only"),
            CommandInfo("rfid raw_emulate <file>", "Offensive",
                        "Emulate a raw-captured RFID signal from a file", "file", danger="lab-only"),
            CommandInfo("ir rx", "IR", "Receive IR signal"),
            CommandInfo("ir tx <protocol> <address> <command>", "Offensive",
                        "Transmit an IR signal (bare 'ir tx' only prints usage)",
                        "protocol address command", danger="lab-only"),
            CommandInfo("ir universal <remote> <signal>", "Offensive",
                        "Send a universal-remote IR signal (e.g. tv power)", "remote signal",
                        danger="lab-only"),
            CommandInfo("bt hci_info", "Bluetooth", "HCI / adapter state (bt info was a no-op)"),
            CommandInfo("gpio set <pin_name> <value>", "GPIO", "Set GPIO pin state (value 0 or 1)",
                        "pin_name 0|1"),
            CommandInfo("gpio read <pin_name>", "GPIO", "Read GPIO pin state", "pin_name"),
            CommandInfo("storage list", "Storage", "List storage contents"),
            CommandInfo("storage read", "Storage", "Read file from storage"),
            # Battery information belongs to the info command. The power handler controls the
            # device.
            CommandInfo("info power", "Power", "Battery / charge / voltage info"),
            CommandInfo("power off", "Power", "Shut down the Flipper (drops the serial link)"),
            CommandInfo("power reboot", "Power", "Reboot Flipper", changes="restart"),
            CommandInfo("update install <path>", "Power",
                        "Install a firmware update from a .tgz on the SD card (bare 'update' only prints help)",
                        "path", changes="update"),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    # No line claims a Flipper (``identify`` stays the base's): every line it prints can stand
    # inside a name another board prints from the air. It is known only by its answer to a word
    # (see ``answers``).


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
    # Stock firmware lacks a BLE target action.
}


from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)
from src.core.device_manager import CTRL_C  # noqa: E402

BROADCAST_CAPABILITIES = {
    BroadcastVerb.SUBGHZ_SCAN: ((), "subghz rx"),
    # The key alone, three presses in one write: a RAW file sent with subghz tx_from_file looks
    # for a press three times before it ends. No line end after it, no exit (it would close the
    # command line until DTR falls and rises again), no loader close (it would close an app a
    # person opened at the Flipper).
    BroadcastVerb.STOP_ALL: ((), CTRL_C * 3),
    # Adapter information lists no nearby devices, so exclude Flipper from BLE scans. The stock
    # CLI also lacks BLE spam.
}

#: What STOP ALL says of a Flipper it sent its presses, for its port. The app reads nothing back.
STOP_ALL_SENT = (
    "Ctrl+C went to {port} three times. Whether the Flipper stopped is not known: the app does "
    "not read its answer. Ctrl+C ends a command running at its command line, such as subghz rx, "
    "rfid emulate or ir rx. It does not close an app open on the Flipper, and it does not leave "
    "the nfc shell. To leave an app, press Back on the Flipper. In a Sub-GHz chat the Flipper "
    "sends its leave message before it stops.")

#: What a press of Ctrl+C does and does not do at a Flipper: the end of STOP_ALL_SENT, and the
#: end of every set of words below.
_ABOUT_CTRL_C = STOP_ALL_SENT[STOP_ALL_SENT.index("Ctrl+C ends a command"):]

#: What STOP ALL says of a Flipper it sent its presses and whose port then printed one of
#: ``STOP_LINES``: what a Flipper means by that line (``stop_answer``) and what the app knows of
#: what its connection runs, one of the two sentences below. The line goes beside the words, not
#: into them, because the firmware's own lines hold the word that these words say only of what
#: is not known. No line is taken as a stop: a device in a Sub-GHz chat can send the same one.
STOP_ALL_PRINTED = (
    "Ctrl+C went to {port} three times. Then its port printed the line a Flipper prints when "
    "{meaning}. Whether the Flipper stopped is not known. A device in a Sub-GHz chat with it can "
    "send a line that looks the same. {air} " + _ABOUT_CTRL_C)

#: What STOP ALL says of a Flipper it sent its presses and whose port printed none of them within
#: *n* seconds.
STOP_ALL_PRINTED_NOTHING = (
    "Ctrl+C went to {port} three times. Whether the Flipper stopped is not known. Within {n} "
    "seconds its port printed none of the lines a Flipper prints when a command ends or its "
    "prompt takes a press. " + _ABOUT_CTRL_C)

#: What the app knows of what a Flipper's connection runs, for ``{air}``: when the port's answer
#: to what prints from the air is that nothing does, and when it is not known or names something.
NOTHING_SENT_THAT_PRINTS_FROM_THE_AIR = (
    "Nothing the app sent it on this connection is a command the app knows to print what other "
    "devices send.")
NOT_KNOWN_WHAT_PRINTS_FROM_THE_AIR = (
    "The app cannot tell whether something on it prints what other devices send now, such as a "
    "Sub-GHz chat.")

#: What STOP ALL says of a Flipper it sent its presses while the port's DTR line was low (see
#: ``device_manager.FLIPPER_LINE_LOW``).
STOP_ALL_LINE_LOW = (
    "Ctrl+C went to {port} three times while the Flipper's command line was not open on this "
    "connection, because the port's DTR line was low. A Flipper on firmware 1.3 or later has not "
    "taken it. Whether the Flipper stopped is not known. Press Identify while the Flipper is "
    "idle, or mark the board as a Flipper Zero, and press STOP ALL again. Or stop it at the "
    "Flipper: press Back to leave an app.")

#: The whole lines a Flipper prints when a command ends or its prompt takes a press, each as the
#: firmware prints it, and what a Flipper means by printing it. Sub-GHz receive and decode
#: (subghz_cli.c:380, :545), an RFID read, write and emulation (lfrfid_cli.c:119, :225, :252), a
#: Sub-GHz chat after it sent its leave message (subghz_cli.c:1119), the main prompt after a
#: press, with the ``^C`` of firmware 1.3 and later or without it up to 1.2.0
#: (cli_shell_line.c:137-147 and :43-47, 1.2.0-cli.c:143-147), and the nfc shell's prompt after
#: a press (nfc_cli.c:13). A line is taken whole, as the serial reader hands it, and the colour
#: codes only where the firmware prints them. A Sub-GHz chat prints what another device sent as it
#: came, so each of these can be written by a device nearby: a meaning is not a state.
STOP_LINES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(line), meaning) for line, meaning in (
        (r"Packets received [0-9]+", "its Sub-GHz receive ends"),
        (r"Packets received \x1b\[0;32m[0-9]+\x1b\[0m", "its Sub-GHz decode ends"),
        (r"Reading stopped", "its RFID read ends"),
        (r"Writing stopped", "its RFID write ends"),
        (r"Emulation stopped", "its RFID emulation ends"),
        (r"Exit chat", "its Sub-GHz chat ends, after it sent its leave message"),
        (r">: \^C|>: ",
         "its prompt takes a press, with no command running at its command line"),
        (r"\[\x1b\[32mnfc\x1b\[0m\]>: \^C",
         "its nfc shell takes a press, which does not leave that shell"),
    ))

_COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def stop_answer(line: str) -> str | None:
    """What a Flipper means by printing *line*, when *line* is, whole, one of ``STOP_LINES``, and
    None for any other line. It says what the line means and never that the Flipper stopped."""
    return next((meaning for pattern, meaning in STOP_LINES if pattern.fullmatch(line)), None)


def without_colour(line: str) -> str:
    """*line* as a person reads it, with the colour codes taken out."""
    return _COLOUR.sub("", line)
