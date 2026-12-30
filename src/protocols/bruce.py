"""Bruce serial shell for ESP32 boards. The shell echoes the command, prints output and
a pass or fail result, then redraws the prompt. Wi-Fi, BLE and NFC scans and attacks use
the device menu or scripts and have no dedicated serial verbs. Report shell status and
info only. Shell output cannot establish a target discovery.
"""

from __future__ import annotations

import re
import threading
from typing import Annotated

from src.models.action import PRINTS_USAGE, ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo
from src.protocols.events import _LINE, Event, Length, LineKind, TextLine, record

# The shell echoes commands before running them.
_RE_COMMAND = re.compile(r"^COMMAND:\s*(.+)$")

# Only a complete result line reports the outcome of a command queued by the BLE app or web
# interface.
_RE_CLI_RESULT = re.compile(r"\[CLI\] Result: (TRUE|FALSE)")

# What `help` and `info` begin with: "Bruce v<version>" (util_commands.cpp).
_BANNER = "Bruce v"

# The board finishes one command before echoing the next. Bound the pending queue even if an
# echo never arrives. A late echo of a discarded entry has no mark.
_NOTES_KEPT = 8

_Text = Annotated[str, Length(0, _LINE)]


@record
class PromptShown(Event):
    """The prompt, alone on its line."""

    OLD = "status"
    OLD_KEYS = {"prompt": "prompt"}
    prompt: bool


@record
class CommandEchoed(Event):
    """A command the board says it took. ``noted`` is True when the app wrote a line of this
    text, and ``after_prompt`` is True when the line stood behind a prompt. Each is None
    otherwise."""

    OLD = "command"
    OLD_KEYS = {"command": "command", "noted": "noted", "after_prompt": "after_prompt"}
    command: _Text
    noted: bool | None
    after_prompt: bool | None


@record
class CommandEnded(Event):
    """The result the board printed for a command."""

    OLD = "status"
    OLD_KEYS = {"success": "success", "result": "result", "after_prompt": "after_prompt"}
    success: bool
    result: Annotated[str, Length(1, 5)]
    after_prompt: bool | None


@record
class SaidAfterPrompt(Event):
    """Any other line that stood behind a prompt."""

    OLD = "info"
    OLD_KEYS = {"message": "message", "after_prompt": "after_prompt"}
    message: _Text
    after_prompt: bool


def _without_prompt(line: str) -> tuple[str, bool]:
    """The line with the prompt taken off its front, and whether it had one. The board prints
    "# " with no line end, so the next line it prints begins with it."""
    if line.startswith("# "):
        return line[2:], True
    return line, False


class BruceProtocol(BaseProtocol):
    """Parser and command formatter for Bruce firmware's serial CLI."""

    @property
    def protocol_name(self) -> str:
        return "bruce"

    capabilities = frozenset({"badusb", "ble", "ir", "nfc", "rfid", "subghz", "wifi"})

    def __init__(self) -> None:
        super().__init__()
        # The sender's thread adds to the list and the reader's thread takes from it.
        self._noted: list[str] = []
        self._noted_lock = threading.Lock()

    def note_command(self, command: str) -> None:
        """The host is about to write *command* to the board.

        The board echoes each line it takes as ``COMMAND: <line>``. The note is made before the
        write, because the echo can be read before the write returns. An echo of a noted line
        carries ``noted``. That means a line of this text was written and an echo of this text
        was read. It does not say that this echo is the board's own: a name or a peer can put
        the same whole line on the port first, it takes the note, and the board's own echo then
        comes unmarked."""
        command = command.strip()
        if command:
            with self._noted_lock:
                self._noted = (self._noted + [command])[-_NOTES_KEPT:]

    def forget_command(self, command: str) -> None:
        """Take back a note of *command*: it was not written after all."""
        self._take(command.strip())

    def _take(self, command: str) -> bool:
        """Use up a note of *command*, and say whether there was one."""
        with self._noted_lock:
            if command in self._noted:
                self._noted.remove(command)
                return True
        return False

    def parse_line(self, line: str) -> Event | None:
        text = line.strip()
        if not text:
            return None

        if text == "#":
            return PromptShown.of("bruce", prompt=True)

        body, had_prompt = _without_prompt(text)
        after_prompt = True if had_prompt else None

        # Command echo: "COMMAND: <x>".
        m = _RE_COMMAND.match(body)
        if m:
            command = m.group(1)
            return CommandEchoed.of("bruce", command=command,
                                    noted=True if self._take(command) else None,
                                    after_prompt=after_prompt)

        # Pass/fail result line: "[CLI] Result: TRUE" / "[CLI] Result: FALSE".
        m = _RE_CLI_RESULT.fullmatch(body)
        if m:
            result = m.group(1)
            return CommandEnded.of("bruce", success=result == "TRUE", result=result,
                                   after_prompt=after_prompt)

        if after_prompt:
            return SaidAfterPrompt.of("bruce", message=body, after_prompt=True)
        # The reader may have cut a line past the bound, so the record is given all of it and
        # refuses it.
        return TextLine.of("bruce", text=body if len(line) <= _LINE else str(line),
                           kind=LineKind.INFO)

    def get_commands(self) -> list[CommandInfo]:
        """Use verbs registered in pr3y/Bruce src/core/serial_commands/*.cpp. Wi-Fi and
        BLE scans and attacks use menus or scripts. RFID and NFC tag operations have a
        serial entry in rfid_commands.cpp under rfid,nfc.

        Danger flags: active RF/HID emitters (ir tx*, subghz tx*, badusb run_*,
        js run_*) are lab-only; passive rx/raw captures, file management, and
        recon (i2c/gpio read/settings/webui) are safe.
        """
        return [
            CommandInfo("info", "System", "Show device / firmware info"),
            CommandInfo("free", "System", "Show free heap memory"),
            CommandInfo("uptime", "System", "Show device uptime"),
            CommandInfo("reboot", "System", "Reboot device", changes="restart"),
            CommandInfo("webui", "System", "Start the on-device web UI / server"),
            CommandInfo("date", "System", "Show the device date/time (RTC)"),
            CommandInfo("display <option>", "System", "TFT serial-logging control", "option"),
            CommandInfo("nav <command> [duration]", "System", "Simulate a UI button press", "cmd"),
            CommandInfo("options [index]", "System", "List on-device menu options (or select one)",
                        "index"),
            CommandInfo("optionsJSON", "System", "Dump the on-device menu options as JSON"),
            # A factory reset erases the device configuration and needs explicit confirmation.
            CommandInfo("factory_reset", "System", "Reset all settings to factory defaults",
                        danger="lab-only", changes="reset"),
            CommandInfo("settings", "Config", "Dump device settings as JSON"),
            CommandInfo("settings <key> <value>", "Config", "Read or change a setting", "key,value"),
            # The Bruce wiki omits commands registered in wifi_commands.cpp and
            # rfid_commands.cpp. Some Wi-Fi operations still require the device menu.
            CommandInfo("wifi on", "WiFi", "Connect to a known network (else start AP mode)",
                        changes="join"),
            CommandInfo("wifi off", "WiFi", "Disconnect from the current WiFi network"),
            CommandInfo("wifi add <ssid> <pwd>", "WiFi", "Save a WiFi credential", "ssid pwd"),
            CommandInfo("arp", "WiFi", "ARP-scan the LAN for live hosts (needs a WiFi STA)"),
            CommandInfo("listen", "WiFi", "Open a passive TCP listener on the current WiFi"),
            CommandInfo("sniffer", "WiFi", "Start the passive WiFi packet sniffer"),
            CommandInfo("ir rx", "IR", "Receive (decode) an IR signal"),
            CommandInfo("ir rx raw", "IR", "Capture raw (unparsed) IR timing"),
            CommandInfo("ir tx", "Offensive",
                        "Transmit a decoded IR signal (args: protocol address value, e.g. NEC 04000000 08000000)",
                        "protocol address value", danger="lab-only"),
            CommandInfo("ir tx_from_file <path>", "Offensive", "Replay a saved .ir capture", "path",
                        danger="lab-only"),
            # The emitters in ir_commands.cpp transmit and require explicit warnings.
            CommandInfo("ir tx_raw <freq> <samples>", "Offensive", "Transmit raw IR",
                        "freq samples", danger="lab-only"),
            CommandInfo("ir tx_from_buffer", "Offensive", "Transmit an .ir streamed over serial",
                        danger="lab-only"),
            CommandInfo("IRSend <json>", "Offensive", "Transmit an IR code (Tasmota JSON)",
                        "json", danger="lab-only"),
            CommandInfo("subghz rx", "SubGHz", "Receive (decode) SubGHz signals"),
            CommandInfo("subghz rx raw", "SubGHz", "Capture raw (unparsed) SubGHz samples"),
            CommandInfo("subghz scan <start> <stop>", "SubGHz", "Scan a SubGHz range (RX)",
                        "start stop"),
            CommandInfo("subghz tx", "Offensive",
                        "Transmit a decoded SubGHz signal (args: value freq te count, e.g. 445533 433920000 174 10)",
                        "value freq te count", danger="lab-only"),
            CommandInfo("subghz tx_from_file", "Offensive", "Replay a saved SubGHz capture",
                        "path", danger="lab-only"),
            # The emitters in rf_commands.cpp transmit and require explicit warnings.
            CommandInfo("subghz txp", "Offensive", "TX a SubGHz signal by protocol name",
                        "proto freq bits key te repeat", danger="lab-only"),
            CommandInfo("subghz keeloqtx", "Offensive", "TX a KeeLoq rolling-code frame",
                        "mfr freq btn serial counter repeat", danger="lab-only"),
            CommandInfo("subghz tx_from_buffer", "Offensive", "TX a .sub streamed over serial",
                        danger="lab-only"),
            CommandInfo("RfSend <json>", "Offensive", "TX a raw RF code (Tasmota JSON)",
                        "json", danger="lab-only"),
            # KeeLoq keystore: add ARMS keeloqtx (attack-config, lab-only); list/clear = SAFE reads.
            CommandInfo("subghz mfcodes add <entry>", "Offensive", "Add a KeeLoq key (arms tx)",
                        "entry", danger="lab-only"),
            CommandInfo("subghz mfcodes list", "SubGHz", "List the KeeLoq keystore"),
            CommandInfo("subghz mfcodes clear", "SubGHz", "Clear the KeeLoq keystore"),
            # Bruce registers both names for this command family. Changes to a tag or
            # impersonation require lab authorization. Checked against pr3y/Bruce source only.
            CommandInfo("rfid read [timeout]", "RFID", "Read an RFID / NFC tag", "timeout"),
            CommandInfo("rfid info", "RFID", "Show info about the read tag"),
            CommandInfo("rfid save [filename] [format]", "RFID", "Save the read tag to a file",
                        "filename format"),
            CommandInfo("rfid loadfile [filepath]", "RFID", "Load a saved tag dump", "filepath"),
            CommandInfo("rfid reset", "RFID", "Reset the RFID / NFC reader"),
            # The default autotest writes a tag, so it also needs the lab warning
            # (rfid_commands.cpp).
            CommandInfo("rfid autotest [mode] [timeout]", "Offensive", "Run the reader autotest (default mode writes a tag)",
                        "mode timeout", danger="lab-only"),
            CommandInfo("rfid write [timeout]", "Offensive", "Write data to an RFID / NFC tag",
                        "timeout", danger="lab-only"),
            CommandInfo("rfid clone [timeout]", "Offensive", "Clone the read tag onto a new one",
                        "timeout", danger="lab-only"),
            CommandInfo("rfid emulate <args>", "Offensive", "Emulate an RFID / NFC tag", "args",
                        danger="lab-only"),
            CommandInfo("rfid erase", "Offensive", "Erase an RFID / NFC tag", danger="lab-only"),
            CommandInfo("rfid ndef <args>", "Offensive", "Write an NDEF record to a tag", "args",
                        danger="lab-only"),
            # HID injection
            CommandInfo("badusb run_from_file <script>", "Offensive", "Run a BadUSB/Ducky script",
                        "script", danger="lab-only"),
            CommandInfo("badusb run_from_buffer", "Offensive", "Run a Ducky/HID payload (serial)",
                        danger="lab-only"),
            # Scripts can reach menu and radio functions.
            CommandInfo("js run_from_file <path>", "Offensive", "Run an on-device JS script",
                        "path", danger="lab-only"),
            CommandInfo("js run_from_buffer <size>", "Offensive", "Run a JS payload over serial",
                        "size", danger="lab-only"),
            # SD and LittleFS file management is passive.
            CommandInfo("storage list <path>", "Storage", "List files at a path", "path"),
            CommandInfo("storage read <path>", "Storage", "Read a file over serial", "path"),
            CommandInfo("storage write <path>", "Storage", "Write a file over serial", "path"),
            CommandInfo("storage remove <path>", "Storage", "Delete a file", "path"),
            CommandInfo("storage mkdir <path>", "Storage", "Create a directory", "path"),
            CommandInfo("storage rename <old> <new>", "Storage", "Rename a file", "old,new"),
            CommandInfo("storage copy <src> <dst>", "Storage", "Copy a file", "src,dst"),
            CommandInfo("storage md5 <path>", "Storage", "MD5 checksum of a file", "path"),
            CommandInfo("storage crc32 <path>", "Storage", "CRC32 checksum of a file", "path"),
            CommandInfo("storage rmdir <path>", "Storage", "Remove a directory", "path"),
            CommandInfo("storage stat <path>", "Storage", "Show a file's size/type/mtime", "path"),
            CommandInfo("storage free <sd/littlefs>", "Storage", "Show free space", "target"),
            CommandInfo("storage ymodem <path>", "Storage", "Receive a file over YModem", "path"),
            CommandInfo("i2c scan", "Hardware", "Enumerate I2C bus addresses"),
            CommandInfo("gpio read <pin>", "Hardware", "Read a GPIO pin", "pin"),
            CommandInfo("gpio mode <pin>", "Hardware", "Set a GPIO pin mode", "pin"),
            CommandInfo("gpio set <pin> <0/1>", "Hardware", "Drive a GPIO pin high/low", "pin,value"),
            CommandInfo("loader open <app>", "Apps", "Open an app / module by name", "app"),
            CommandInfo("loader list", "Apps", "List available apps / modules"),
            # Local file encryption does not transmit.
            CommandInfo("decrypt <path> <pwd>", "Crypto", "Decrypt a .enc file", "path pwd"),
            CommandInfo("encrypt <path> <pwd>", "Crypto", "Encrypt text to a file", "path pwd"),
            CommandInfo("crypto decrypt_from_file <path> <pwd>", "Crypto", "Decrypt a file",
                        "path pwd"),
            CommandInfo("crypto encrypt_to_file <path> <pwd>", "Crypto", "Encrypt text to a file",
                        "path pwd"),
            # type_from_file DECRYPTS then TYPES the plaintext over USB HID (keystroke injection).
            CommandInfo("crypto type_from_file <path> <pwd>", "Offensive",
                        "Decrypt a file then type it over USB HID", "path pwd", danger="lab-only"),
            CommandInfo("poweroff", "Power", "Power off (deep sleep; wakes on reset)"),
            CommandInfo("sleep", "Power", "Enter sleep mode"),
            CommandInfo("power off", "Power", "Power off (deep sleep)"),
            CommandInfo("power reboot", "Power", "Reboot the device", changes="restart"),
            CommandInfo("power sleep", "Power", "Enter sleep mode"),
            CommandInfo("clock", "System", "Show the device time / clock"),
            CommandInfo("screen brightness <value>", "System", "Set backlight brightness (0-255)",
                        "value"),
            CommandInfo("screen color rgb <r> <g> <b>", "System", "Set UI color (RGB)", "r g b"),
            CommandInfo("screen color hex <value>", "System", "Set UI color from hex", "value"),
            CommandInfo("help", "System", "Show the shell command help"),
            # Requires a speaker or buzzer.
            CommandInfo("tone <freq> <dur>", "Sound", "Play a tone (Hz, ms)", "freq dur"),
            CommandInfo("play <song>", "Sound", "Play an audio file or RTTTL string", "song"),
            CommandInfo("tts <text>", "Sound", "Text-to-speech: speak the text", "text"),
        ]

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    def identify(self, line: str) -> bool:
        """Return True if *line* is one that Bruce prints about itself: it begins with its
        name and version (what ``help`` and ``info`` answer) or is a whole result line. The
        names of networks and what a peer sends are on the port too, so a word found
        somewhere else in a line says nothing."""
        body, _ = _without_prompt(line.strip())
        return body.startswith(_BANNER) or _RE_CLI_RESULT.fullmatch(body) is not None


# These target actions require the device menu or JS. The serial CLI does not expose them.

TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
    TargetType.SUBGHZ: [
        TargetAction("SubGHz Replay", "subghz tx_from_file",
                     "Replay captured SubGHz signal. " + PRINTS_USAGE,
                     ActionCategory.ATTACK, needs_argument=True),
        TargetAction("SubGHz Scan", "subghz rx", "Scan for SubGHz transmissions", ActionCategory.SCAN),
    ],
}


# Skip unsupported broadcast actions. Bruce lacks the corresponding Wi-Fi, BLE and stop
# commands.
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.SUBGHZ_SCAN: ((), "subghz rx"),
}
