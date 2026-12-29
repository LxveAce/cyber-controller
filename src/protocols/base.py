"""Common interface for firmware serial parsers."""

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
    """A serial event with its category, parsed payload dict and original line."""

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
            (see ``src.core.node_link.stream_blocked``). Default False, so
            every non-streaming verb — and every firmware that never sets it —
            is unaffected; the flag is inert on a normal USB/Wi-Fi link.
        featured: True when the protocol recommends this verb as a primary
            action. Defaults to False.
        changes: What the command changes on the board: "update" its firmware,
            "reset" its saved settings, "join" it to a network as a station,
            "restart" it, or "" for none of these. It is not a danger class.
            A person who types such a line is asked first (see
            ``src.core.safety.board_change``).
    """

    name: str
    category: str = ""
    description: str = ""
    args: str = ""
    danger: str = ""
    stream: bool = False
    featured: bool = False
    changes: str = ""


class BaseProtocol(ABC):
    """Firmware parsers define how to read output, list commands and format them."""

    # Line terminator the firmware's CLI expects after each command. Most firmwares read a line on LF
    # ("\n"); the Flipper Zero shell only submits a line on CR ("\r"). Subclasses override as needed.
    line_ending: str = "\n"

    # Whether the port is opened, and kept, with DTR high. Low by default: on an ESP32 board with
    # the usual reset wiring DTR pulls GPIO0, and a CYD panel drops into download mode when DTR and
    # RTS are both raised. The Flipper overrides it: its command line listens only while DTR is
    # high.
    holds_dtr: bool = False

    # The Devices tab, Broadcast and AutoRouter share these capability names. An empty set means
    # the driver declares none.
    capabilities: "frozenset[str]" = frozenset()

    # An empty command list does not identify the transport. Text shells use text-cli. Binary
    # streams such as Meshtastic discard text writes. A controlmap device takes no serial
    # commands.
    driver_type: str = "text-cli"

    # Only firmware with an arm handshake can report arm_state. Other firmware requires
    # confirmation at send time.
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
        """Return a ParsedEvent for one raw device line or None for noise."""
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

    # The command list is constant per class. Cache it to avoid rebuilding it on every send and
    # palette lookup.
    _commands_cache: dict[type, list[CommandInfo]] = {}

    def cached_commands(self) -> list[CommandInfo]:
        """Cache get_commands() by concrete protocol class. Callers must treat the
        shared list as read-only.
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
        entry = self._template_entry(_normalized(command))
        if entry is not None:
            return entry
        for entry in commands:
            if command.startswith(entry.name):
                return entry
        return None

    def folded_command_info(self, command: str) -> CommandInfo | None:
        """The catalog entry *command* spells once case is folded and blanks are read as one, or
        None. A firmware may take a command written another way for the same command, so the
        reading of a line asks this beside :meth:`command_info`.

        A name that is the text wins, then names with placeholders as :meth:`command_info` reads
        them, then the longest name the text begins with as a word of its own: ``startwd`` is
        not ``start``, and ``blescan -ds 7`` is ``blescan -ds``, not ``blescan``.
        """
        typed = _normalized(command)
        folded = [(_normalized(entry.name), entry) for entry in self.cached_commands()]
        for name, entry in folded:
            if name == typed:
                return entry
        entry = self._template_entry(typed)
        if entry is not None:
            return entry
        begun = [(len(name), entry) for name, entry in folded if typed.startswith(name + " ")]
        return max(begun, key=lambda pair: pair[0], default=(0, None))[1]

    def _template_entry(self, typed: str) -> CommandInfo | None:
        """The most specific entry with placeholders that *typed* (normalized) fills in."""
        cls = type(self)
        templates = BaseProtocol._templates_cache.get(cls)
        if templates is None:
            templates = [
                (_Template.parse(entry.name), entry)
                for entry in self.cached_commands() if _PLACEHOLDER.search(entry.name)
            ]
            templates.sort(key=lambda pair: -pair[0].specificity)
            BaseProtocol._templates_cache[cls] = templates
        for template, entry in templates:
            if template.stands_for(typed):
                return entry
        return None

    @abstractmethod
    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Return the command with optional key-value arguments and no trailing newline."""
        ...

    def identify(self, line: str) -> bool:
        """Does this line suggest this firmware during auto-detection? Defaults to False."""
        return False
