"""Bruce protocol — serial parser for Bruce multi-tool firmware.

Bruce is a multi-tool firmware for ESP32 boards (CYD, Cardputer, M5Stack, …).
Its serial interface is a Flipper-CLI-style shell: it echoes the command it is
running, prints any output, then reports a pass/fail result and re-draws the
prompt. WiFi / BLE / NFC scanning and attacks have no dedicated named serial
verb of their own — they are driven from the on-device UI or scripted through
the `js` interpreter (`js run_from_file` / `js run_from_buffer`), which IS a
real serial command. So this parser surfaces shell status/info events only and
never fabricates target discoveries.

Source-verified serial commands (firmware src/core/serial_commands/*.cpp):
info, free, uptime, reboot; ir rx [raw], ir tx, ir tx_from_file; subghz rx
[raw], subghz tx, subghz tx_from_file; badusb run_from_file, badusb
run_from_buffer; js run_from_file, js run_from_buffer; storage
list/read/write/remove/mkdir/rename/copy/md5/crc32; i2c scan; gpio
mode/set/read; settings; webui; loader open.

Example serial exchange:
    COMMAND: info
    Bruce v1.x | board: ...
    [CLI] Result: TRUE
    #
"""

from __future__ import annotations

import re
import threading

from src.models.action import PRINTS_USAGE, ActionCategory, TargetAction
from src.models.target import TargetType
from src.protocols.base import BaseProtocol, CommandInfo, ParsedEvent

# --- Regex patterns for the Bruce serial CLI shell ---

# "COMMAND: <x>" — the shell echoes the command it is about to run.
_RE_COMMAND = re.compile(r"^COMMAND:\s*(.+)$")

# "[CLI] Result: TRUE" / "[CLI] Result: FALSE" — pass/fail of a command that Bruce's BLE app or
# web interface queued. The firmware prints it as a line of its own, and the parser takes it
# only as a whole line.
_RE_CLI_RESULT = re.compile(r"\[CLI\] Result: (TRUE|FALSE)")

# What `help` and `info` begin with: "Bruce v<version>" (util_commands.cpp).
_BANNER = "Bruce v"

# Lines the app wrote that the board has not yet echoed. The board reads one typed line a pass
# of its task and runs it to its end before it reads the next (serialcmds.cpp), so lines written
# during a long command are echoed late. Past this many newer notes the oldest is let go, which
# also ends the wait of a note whose echo never comes. The echo of a line let go is read
# without its mark. That is no error, and nothing counts it.
_NOTES_KEPT = 8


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

    # ── Parsing ──────────────────────────────────────────────────────

    def parse_line(self, line: str) -> ParsedEvent | None:
        line = line.strip()
        if not line:
            return None

        # Shell prompt "# " (stripped to "#") — a benign heartbeat, surfaced as status.
        if line == "#":
            return ParsedEvent(event_type="status", data={"prompt": True}, raw=line)

        body, after_prompt = _without_prompt(line)
        event = self._read(body, line)
        if after_prompt:
            event.data["after_prompt"] = True
        return event

    def _read(self, body: str, raw: str) -> ParsedEvent:
        """The event of a line with the prompt taken off."""
        # Command echo: "COMMAND: <x>".
        m = _RE_COMMAND.match(body)
        if m:
            command = m.group(1)
            data = {"command": command}
            if self._take(command):
                data["noted"] = True
            return ParsedEvent(event_type="command", data=data, raw=raw)

        # Pass/fail result line: "[CLI] Result: TRUE" / "[CLI] Result: FALSE".
        m = _RE_CLI_RESULT.fullmatch(body)
        if m:
            result = m.group(1)
            return ParsedEvent(
                event_type="status",
                data={"success": result == "TRUE", "result": result},
                raw=raw,
            )

        # Unrecognised but non-empty — plain info, never a fabricated target event.
        return ParsedEvent(event_type="info", data={"message": body}, raw=raw)

    # ── Commands ─────────────────────────────────────────────────────

    def get_commands(self) -> list[CommandInfo]:
        """Bruce serial-CLI command set (source-verified).

        Every entry is a real verb registered in the firmware's
        src/core/serial_commands/*.cpp (cross-checked against pr3y/Bruce). The former
        WiFi/BLE SCAN/attack entries were fabricated — that scanning is menu-driven
        or scripted via the `js` interpreter, not a named serial command — so they
        stay removed. RFID/NFC TAG ops, by contrast, ARE real serial commands
        (rfid_commands.cpp's `rfid,nfc` composite) and are included below.

        Danger flags: active RF/HID emitters (ir tx*, subghz tx*, badusb run_*,
        js run_*) are lab-only; passive rx/raw captures, file management, and
        recon (i2c/gpio read/settings/webui) are safe.
        """
        return [
            # ---- System ----
            CommandInfo("info", "System", "Show device / firmware info"),
            CommandInfo("free", "System", "Show free heap memory"),
            CommandInfo("uptime", "System", "Show device uptime"),
            CommandInfo("reboot", "System", "Reboot device"),
            CommandInfo("webui", "System", "Start the on-device web UI / server"),
            CommandInfo("date", "System", "Show the device date/time (RTC)"),
            CommandInfo("display <option>", "System", "TFT serial-logging control", "option"),
            CommandInfo("nav <command> [duration]", "System", "Simulate a UI button press", "cmd"),
            CommandInfo("options [index]", "System", "List on-device menu options (or select one)",
                        "index"),
            CommandInfo("optionsJSON", "System", "Dump the on-device menu options as JSON"),
            # factory_reset wipes device config (destructive) — explicit gate.
            CommandInfo("factory_reset", "System", "Reset all settings to factory defaults",
                        danger="lab-only"),
            # ---- Config ----
            CommandInfo("settings", "Config", "Dump device settings as JSON"),
            CommandInfo("settings <key> <value>", "Config", "Read or change a setting", "key,value"),
            # ---- WiFi (real serial CLI — wifi_commands.cpp; the docstring's "WiFi is menu-only"
            # note is only true of the deauth/beacon ATTACK verbs, not these connect/recon ones).
            # wifi_commands.cpp + rfid_commands.cpp DO exist in the real
            # BruceDevices/firmware serial_commands/ tree — a docs/wiki grounding pass missed them (the
            # wiki Serial page under-documents the registered serial commands), so these are real, not
            # speculative. Do not remove on a wiki-only "not documented" claim. ----
            CommandInfo("wifi on", "WiFi", "Connect to a known network (else start AP mode)"),
            CommandInfo("wifi off", "WiFi", "Disconnect from the current WiFi network"),
            CommandInfo("wifi add <ssid> <pwd>", "WiFi", "Save a WiFi credential", "ssid pwd"),
            CommandInfo("arp", "WiFi", "ARP-scan the LAN for live hosts (needs a WiFi STA)"),
            CommandInfo("listen", "WiFi", "Open a passive TCP listener on the current WiFi"),
            CommandInfo("sniffer", "WiFi", "Start the passive WiFi packet sniffer"),
            # ---- IR ----
            CommandInfo("ir rx", "IR", "Receive (decode) an IR signal"),
            CommandInfo("ir rx raw", "IR", "Capture raw (unparsed) IR timing"),
            CommandInfo("ir tx", "Offensive",
                        "Transmit a decoded IR signal (args: protocol address value, e.g. NEC 04000000 08000000)",
                        "protocol address value", danger="lab-only"),
            CommandInfo("ir tx_from_file <path>", "Offensive", "Replay a saved .ir capture", "path",
                        danger="lab-only"),
            # IR emitters (ir_commands.cpp: tx_raw->sendIRCommand, tx_from_buffer->txIrFile,
            # IRSend->sendDecodedCommand — all transmit). No keyword → explicit gate.
            CommandInfo("ir tx_raw <freq> <samples>", "Offensive", "Transmit raw IR",
                        "freq samples", danger="lab-only"),
            CommandInfo("ir tx_from_buffer", "Offensive", "Transmit an .ir streamed over serial",
                        danger="lab-only"),
            CommandInfo("IRSend <json>", "Offensive", "Transmit an IR code (Tasmota JSON)",
                        "json", danger="lab-only"),
            # ---- SubGHz ----
            CommandInfo("subghz rx", "SubGHz", "Receive (decode) SubGHz signals"),
            CommandInfo("subghz rx raw", "SubGHz", "Capture raw (unparsed) SubGHz samples"),
            CommandInfo("subghz scan <start> <stop>", "SubGHz", "Scan a SubGHz range (RX)",
                        "start stop"),
            CommandInfo("subghz tx", "Offensive",
                        "Transmit a decoded SubGHz signal (args: value freq te count, e.g. 445533 433920000 174 10)",
                        "value freq te count", danger="lab-only"),
            CommandInfo("subghz tx_from_file", "Offensive", "Replay a saved SubGHz capture",
                        "path", danger="lab-only"),
            # RF emitters (rf_commands.cpp: txp->rfTransmitCode, keeloqtx->rf_tx_keeloq,
            # tx_from_buffer->txSubFile, RfSend->rfTransmitCode — all transmit). Explicit gate.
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
            # ---- RFID / NFC (rfid_commands.cpp: addCompositeCmd("rfid,nfc") — a "rfid" OR "nfc"
            # prefix both work). read/info/save/loadfile/reset/autotest are passive/file-mgmt;
            # write/clone/emulate/erase/ndef MODIFY or impersonate a tag (unauthorized-access
            # territory) -> lab-only. Source-verified vs pr3y/Bruce (HW-unverified). ----
            CommandInfo("rfid read [timeout]", "RFID", "Read an RFID / NFC tag", "timeout"),
            CommandInfo("rfid info", "RFID", "Show info about the read tag"),
            CommandInfo("rfid save [filename] [format]", "RFID", "Save the read tag to a file",
                        "filename format"),
            CommandInfo("rfid loadfile [filepath]", "RFID", "Load a saved tag dump", "filepath"),
            CommandInfo("rfid reset", "RFID", "Reset the RFID / NFC reader"),
            # autotest's default mode WRITES a tag (rfid_commands.cpp:306-367), so label it lab-only
            # for honesty even though the write path is also reachable via `rfid write`.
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
            # ---- BadUSB (HID injection) ----
            CommandInfo("badusb run_from_file <script>", "Offensive", "Run a BadUSB/Ducky script",
                        "script", danger="lab-only"),
            CommandInfo("badusb run_from_buffer", "Offensive", "Run a Ducky/HID payload (serial)",
                        danger="lab-only"),
            # ---- Scripting (JS interpreter — the bridge to radio/menu features) ----
            CommandInfo("js run_from_file <path>", "Offensive", "Run an on-device JS script",
                        "path", danger="lab-only"),
            CommandInfo("js run_from_buffer <size>", "Offensive", "Run a JS payload over serial",
                        "size", danger="lab-only"),
            # ---- Storage (SD / LittleFS file management — passive) ----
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
            # ---- Hardware (recon / bus) ----
            CommandInfo("i2c scan", "Hardware", "Enumerate I2C bus addresses"),
            CommandInfo("gpio read <pin>", "Hardware", "Read a GPIO pin", "pin"),
            CommandInfo("gpio mode <pin>", "Hardware", "Set a GPIO pin mode", "pin"),
            CommandInfo("gpio set <pin> <0/1>", "Hardware", "Drive a GPIO pin high/low", "pin,value"),
            # ---- Apps ----
            CommandInfo("loader open <app>", "Apps", "Open an app / module by name", "app"),
            CommandInfo("loader list", "Apps", "List available apps / modules"),
            # ---- Crypto (serial_commands/crypto_commands.cpp; local file crypto = SAFE) ----
            CommandInfo("decrypt <path> <pwd>", "Crypto", "Decrypt a .enc file", "path pwd"),
            CommandInfo("encrypt <path> <pwd>", "Crypto", "Encrypt text to a file", "path pwd"),
            CommandInfo("crypto decrypt_from_file <path> <pwd>", "Crypto", "Decrypt a file",
                        "path pwd"),
            CommandInfo("crypto encrypt_to_file <path> <pwd>", "Crypto", "Encrypt text to a file",
                        "path pwd"),
            # type_from_file DECRYPTS then TYPES the plaintext over USB HID (keystroke injection).
            CommandInfo("crypto type_from_file <path> <pwd>", "Offensive",
                        "Decrypt a file then type it over USB HID", "path pwd", danger="lab-only"),
            # ---- Power ----
            CommandInfo("poweroff", "Power", "Power off (deep sleep; wakes on reset)"),
            CommandInfo("sleep", "Power", "Enter sleep mode"),
            CommandInfo("power off", "Power", "Power off (deep sleep)"),
            CommandInfo("power reboot", "Power", "Reboot the device"),
            CommandInfo("power sleep", "Power", "Enter sleep mode"),
            # ---- Display / clock ----
            CommandInfo("clock", "System", "Show the device time / clock"),
            CommandInfo("screen brightness <value>", "System", "Set backlight brightness (0-255)",
                        "value"),
            CommandInfo("screen color rgb <r> <g> <b>", "System", "Set UI color (RGB)", "r g b"),
            CommandInfo("screen color hex <value>", "System", "Set UI color from hex", "value"),
            CommandInfo("help", "System", "Show the shell command help"),
            # ---- Sound (speaker/buzzer required) ----
            CommandInfo("tone <freq> <dur>", "Sound", "Play a tone (Hz, ms)", "freq dur"),
            CommandInfo("play <song>", "Sound", "Play an audio file or RTTTL string", "song"),
            CommandInfo("tts <text>", "Sound", "Text-to-speech: speak the text", "text"),
        ]

    # ── Formatting ───────────────────────────────────────────────────

    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Format a command for Bruce serial transmission."""
        if args:
            arg_str = " ".join(str(v) for v in args.values())
            return f"{cmd} {arg_str}"
        return cmd

    # ── Auto-detection ───────────────────────────────────────────────

    def identify(self, line: str) -> bool:
        """Return True if *line* is one that Bruce prints about itself: it begins with its
        name and version (what ``help`` and ``info`` answer) or is a whole result line. The
        names of networks and what a peer sends are on the port too, so a word found
        somewhere else in a line says nothing."""
        body, _ = _without_prompt(line.strip())
        return body.startswith(_BANNER) or _RE_CLI_RESULT.fullmatch(body) is not None


# --- Target actions: what this protocol can do to each target type ---
# WiFi/BLE/NFC target actions were removed: Bruce exposes no serial command for
# them (deauth / beacon / ble-spam / nfc are on-device-menu / JS-only, not CLI).

TARGET_ACTIONS: dict[TargetType, list[TargetAction]] = {
    TargetType.SUBGHZ: [
        TargetAction("SubGHz Replay", "subghz tx_from_file",
                     "Replay captured SubGHz signal. " + PRINTS_USAGE,
                     ActionCategory.ATTACK, needs_argument=True),
        TargetAction("SubGHz Scan", "subghz rx", "Scan for SubGHz transmissions", ActionCategory.SCAN),
    ],
}


# --- Unified Action Broadcast capability map (verb -> (pre_commands, command)).
# Commands are each firmware's NATIVE realization; absent verb == device skipped.
# WiFi/BLE/STOP verbs are absent: those commands don't exist on the Bruce serial CLI. ---
from src.core.broadcast import BroadcastVerb  # noqa: E402  (bottom import avoids a cycle)

BROADCAST_CAPABILITIES = {
    BroadcastVerb.SUBGHZ_SCAN: ((), "subghz rx"),
}
