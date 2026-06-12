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
    """

    name: str
    category: str = ""
    description: str = ""
    args: str = ""
    danger: str = ""


class BaseProtocol(ABC):
    """Firmware parsers define how to read output, list commands and format them."""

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

    @abstractmethod
    def format_command(self, cmd: str, args: dict[str, str] | None = None) -> str:
        """Return the command with optional key-value arguments and no trailing newline."""
        ...

    def identify(self, line: str) -> bool:
        """Does this line suggest this firmware during auto-detection? Defaults to False."""
        return False
