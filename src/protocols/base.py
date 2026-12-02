"""Base protocol — abstract interface for firmware-specific serial parsers."""

from __future__ import annotations

import functools
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from src.core.hearing import Hearing, Hears

# A catalog name marks the text a person types with ``<required>`` and ``[optional]``.
_PLACEHOLDER = re.compile(r"<[^<>]+>|\[[^\[\]]+\]")
_OPTIONAL_TAIL = re.compile(r"(\s*\[[^\[\]]+\])+$")


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


@dataclass(frozen=True)
class _Template:
    """A catalog name with placeholders, split into the literal text around them."""

    literals: tuple[str, ...]
    open_ended: bool

    @classmethod
    def parse(cls, name: str) -> _Template:
        required = _OPTIONAL_TAIL.sub("", name)
        return cls(tuple(_PLACEHOLDER.split(_normalized(required))), open_ended=required != name)

    @property
    def specificity(self) -> int:
        return sum(len(literal) for literal in self.literals)

    def stands_for(self, typed: str) -> bool:
        """Whether *typed* (already normalized) is this command with its placeholders filled in.
        Plain forward scanning, so a long hostile command costs linear time."""
        head, *rest = self.literals
        if not rest:
            return typed == head or typed.startswith(head + " ")
        if typed == head.rstrip():
            return True  # the verb with its arguments left off is still that verb
        if not typed.startswith(head):
            return False
        position = len(head)
        for literal in rest[:-1]:
            found = typed.find(literal, position + 1)
            if found < 0:
                return False
            position = found + len(literal)
        tail = rest[-1]
        if self.open_ended and tail:
            return typed.find(tail, position + 1) >= 0
        return len(typed) - len(tail) > position and typed.endswith(tail)


@dataclass
class ParsedEvent:
    """Structured output from parsing a serial line.

    Attributes:
        event_type: Category string (e.g. 'ap_found', 'handshake', 'info').
        data: Parsed payload dict.
        raw: Original line text.
    """

    event_type: str
    data: dict[str, Any] = field(default_factory=dict)
    raw: str = ""


@dataclass
class CommandInfo:
    """Metadata for a protocol command.

    Attributes:
        name: Command string to send.
        category: Grouping category.
        description: What the command does.
        args: Optional argument description.
        danger: Risk class for the safety/disclaimer system. "" = safe;
            "lab-only" = RF transmit / jamming / deauth / brute force that
            must only be run in an authorized, controlled environment;
            "illegal-tx" = transmission that is illegal in most jurisdictions
            (e.g. broadband jamming). The UI gates non-empty values behind a
            confirmation unless the user has suppressed warnings.
        stream: True for a high-bandwidth STREAM verb (live pcap / packet
            monitor / sniff dump / wardrive tail / video) that a constrained
            LoRa/compact relay link (LxveNode) can't carry. The Operate console
            disables these buttons when the active device is on such a link
            (see ``src.ui.qt.link_strip.stream_blocked``). Default False, so
            every non-streaming verb — and every firmware that never sets it —
            is unaffected; the flag is inert on a normal USB/Wi-Fi link.
        featured: True to name this a PRIMARY verb for the Operate-Home one-tap
            strip (``src.ui.qt.operate_featured``). Default False; when no verb
            in a catalog sets it, Home derives its curated set from an intent
            heuristic instead, so leaving it off never changes behaviour. Lets a
            protocol later declare its own home actions the clean way.
    """

    name: str
    category: str = ""
    description: str = ""
    args: str = ""
    danger: str = ""
    stream: bool = False
    featured: bool = False


class BaseProtocol(ABC):
    """Abstract base class for firmware communication protocols.

    Subclasses implement the three core methods to support a specific
    firmware's serial interface (command formatting, output parsing,
    and command enumeration).
    """

    # Line terminator the firmware's CLI expects after each command. Most firmwares read a line on LF
    # ("\n"); the Flipper Zero shell only submits a line on CR ("\r"). Subclasses override as needed.
    line_ending: str = "\n"

    # Whether the port is opened, and kept, with DTR high. Low by default: on an ESP32 board with
    # the usual reset wiring DTR pulls GPIO0, and a CYD panel drops into download mode when DTR and
    # RTS are both raised. The Flipper overrides it: its command line listens only while DTR is
    # high.
    holds_dtr: bool = False

    # What this firmware/board can do — a set of canonical capability tokens used to surface each connected
    # device as a node in the network (Devices-tab capability chips) and to inform Broadcast/AutoRouter which
    # devices a verb applies to. Canonical tokens (keep consistent across protocols):
    #   wifi · ble · bt · subghz · nfc · rfid · ir · gps · lora · mesh · nrf24 · rc · badusb · jammer
    # Subclasses override; an empty set means "no declared capabilities" (e.g. generic/raw).
    capabilities: "frozenset[str]" = frozenset()

    # How CC actually talks to this firmware — the transport/driver kind, not the parser. Lets a node say
    # honestly whether it even has a text command channel, instead of every empty-command firmware looking
    # alike. Canonical tokens:
    #   "text-cli"    -- line-based ASCII command shell (the default: Marauder, GhostESP, Bruce, Flipper, …)
    #   "stream"      -- a binary/framed stream, not a text CLI (Meshtastic protobuf StreamAPI). Text writes
    #                    are discarded by the firmware, so there is no sendable command channel over serial.
    #   "controlmap"  -- no serial command channel at all; control lives elsewhere (BlueJammer's web UI).
    # Subclasses override; the default "text-cli" fits every line-shell firmware.
    driver_type: str = "text-cli"

    # Whether this firmware implements a two-factor ARM handshake (an `arm`/token/`disarm` exchange that
    # emits an ``arm_state``). Only firmwares that actually arm should have their offensive-TX verbs
    # gated behind the armed lockout in the Operate console; firmwares with no arm concept
    # (Marauder/ESP32-DIV/GhostESP/Bruce/…) are confirm-gated at send time instead of dead-ended, so
    # every button is usable for authorized lab work. Subclasses that arm override to True (LxveOS).
    supports_arm: bool = False

    #: What the firmware is asked, and what it runs that prints what other devices send, by its
    #: own source (src.core.hearing). None: no word of the board's answers the app, so a word
    #: that would make the app less careful changes nothing.
    HEARS: Hears | None = None

    @functools.cached_property
    def hearing(self) -> Hearing:
        """The record of what this parser's connection printed and was asked. A connection
        gets a parser of its own, so a new connection gets a new record."""
        return Hearing(self.HEARS)

    def note_command(self, command: str) -> None:
        """The app is about to write *command* to the board. Called before the write: the
        answer can be read before the write returns."""
        self.hearing.note(command, command.split())

    def forget_command(self, command: str) -> None:
        """Take back the newest note of *command*: it was not written after all."""
        self.hearing.forget(command)

    def number_check_doubt(self) -> tuple[bool, int]:
        """Whether a scan row was incomplete, and how many such rows this parser saw."""
        return False, 0

    @property
    @abstractmethod
    def protocol_name(self) -> str:
        """Human-readable protocol identifier."""
        ...

    @abstractmethod
    def parse_line(self, line: str) -> ParsedEvent | None:
        """Parse a single line of serial output.

        Args:
            line: Raw text line received from the device.

        Returns:
            A ParsedEvent if the line is meaningful, or None for noise.
        """
        ...

    def frames(self, line: str) -> list[str]:
        """The records in one line the serial reader handed over, each to be parsed by itself.

        The reader ends a line where the board ended one. A firmware that prints some records
        with no line end hands over several at once, and its protocol tells them apart here.
        For every other firmware a line is one record.
        """
        return [line]

    @abstractmethod
    def get_commands(self) -> list[CommandInfo]:
        """Return the full list of supported commands."""
        ...

    # Class-level memo of the (static) command list. Subclasses build a fresh list of
    # CommandInfo dataclasses on every get_commands() call; that's hot on each Send (the UI
    # looks up CommandInfo per keystroke-completed command) and on the startup palette build
    # (236 items across all protocols). The list is constant per protocol class, so cache it
    # once. (UI-opt #2.)
    _commands_cache: dict[type, list[CommandInfo]] = {}

    def cached_commands(self) -> list[CommandInfo]:
        """Memoized get_commands() keyed by concrete protocol class.

        Returns a shared list — callers must treat it as READ-ONLY (the UI's lookups and
        palette build only iterate). Equivalent in content to get_commands().
        """
        cls = type(self)
        cached = BaseProtocol._commands_cache.get(cls)
        if cached is None:
            cached = self.get_commands()
            BaseProtocol._commands_cache[cls] = cached
        return cached

    _templates_cache: dict[type, list[tuple[_Template, CommandInfo]]] = {}

    def command_info(self, command: str) -> CommandInfo | None:
        """The catalog entry *command* is an instance of, or None.

        An exact name wins. Next come names with placeholders (``spoofat -t <idx>``), most
        specific first, read with each placeholder standing for whatever was typed in its place,
        so ``spoofat -t 0`` keeps the danger its entry declares. Last is an entry the command
        merely starts with.
        """
        commands = self.cached_commands()
        for entry in commands:
            if entry.name == command:
                return entry
        cls = type(self)
        templates = BaseProtocol._templates_cache.get(cls)
        if templates is None:
            templates = [
                (_Template.parse(entry.name), entry)
                for entry in commands if _PLACEHOLDER.search(entry.name)
            ]
            templates.sort(key=lambda pair: -pair[0].specificity)
            BaseProtocol._templates_cache[cls] = templates
        typed = _normalized(command)
        for template, entry in templates:
            if template.stands_for(typed):
                return entry
        for entry in commands:
            if command.startswith(entry.name):
                return entry
        return None

    @abstractmethod
    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Format a command string ready to send over serial.

        Args:
            cmd: Base command name.
            args: Optional key-value arguments.

        Returns:
            Formatted command string (without trailing newline).
        """
        ...

    def identify(self, line: str) -> bool:
        """Return True if the line looks like output from this protocol.

        Used during auto-detection to guess which firmware is running.
        The default implementation returns False.
        """
        return False
