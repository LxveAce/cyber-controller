"""Common interface for firmware serial parsers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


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
    """Firmware parsers define how to read output, list commands and format them."""

    # Line terminator the firmware's CLI expects after each command. Most firmwares read a line on LF
    # ("\n"); the Flipper Zero shell only submits a line on CR ("\r"). Subclasses override as needed.
    line_ending: str = "\n"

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

    @property
    @abstractmethod
    def protocol_name(self) -> str:
        """Human-readable protocol identifier."""
        ...

    @abstractmethod
    def parse_line(self, line: str) -> ParsedEvent | None:
        """Return a ParsedEvent for one raw device line or None for noise."""
        ...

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

    @abstractmethod
    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Return the command with optional key-value arguments and no trailing newline."""
        ...

    def identify(self, line: str) -> bool:
        """Does this line suggest this firmware during auto-detection? Defaults to False."""
        return False
