"""How a job on a board or a drive came out: refused, written, failed or not known, and what a
write inside the app says of itself.

A module that only fetches a file imports this one too, so it takes ``Commit`` from
``backend.py`` and nothing else of the app.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from src.core.firmware.backend import Commit

if TYPE_CHECKING:
    from src.core.firmware.request import Confirm

#: All that an ``Unknown`` may say, by how the run of the tool came to an end and by what was
#: observed of the write.
NOT_KNOWN: Mapping[tuple[str, str], str] = MappingProxyType({
    ("child stopped", "nothing_told"): (
        "The app stopped a program the tool started. Whether the board changed is not known."),
    ("stopped", "no_write_seen"): (
        "The tool was stopped. No write was observed; whether the board changed is not known."),
    ("stopped", "nothing_told"): (
        "The tool was stopped. Whether the board changed is not known."),
    ("ended", "no_write_seen"): (
        "The tool ended without a result. No write was observed; whether the board changed is "
        "not known."),
    ("ended", "nothing_told"): (
        "The tool ended without a result. Whether the board changed is not known."),
    ("not gone", "no_write_seen"): (
        "The app could not see the tool end, and it may still hold the port. No write was observed "
        "so far; whether the board changed is not known."),
    ("not gone", "nothing_told"): (
        "The app could not see the tool end, and it may still hold the port. Whether the board "
        "changed is not known."),
})


@dataclass(frozen=True, slots=True)
class Refused:
    """Nothing was written."""

    #: Whole sentences for the person.
    reason: str
    #: One word for it, such as "busy" or "cancelled". Empty where there is none.
    why: str
    #: What the person can confirm to get past it.
    ask: Confirm | None = None
    #: The builds one of which has to be named. Each has a name and a label.
    choose_from: tuple = ()
    #: The other mode, where that gets past it.
    try_mode: str = ""
    chip: str = ""
    #: The target was opened for writing, and nothing was written to it.
    opened: bool = False


@dataclass(frozen=True, slots=True)
class Written:
    """The work was done to its end."""

    #: The tool compared what is on the target with what it was given.
    verified: bool
    message: str = ""


@dataclass(frozen=True, slots=True)
class Failed:
    """The write began and did not end well, or no backup was made."""

    message: str
    #: The word for what cut the run of its tool short, or "not gone" where the tool ended by
    #: itself and was not seen gone. Empty for every other end, and for an error of the app.
    stopped: str = ""


@dataclass(frozen=True, slots=True)
class Unknown:
    """A tool ran, and whether it wrote is not known."""

    #: One of the sentences of ``NOT_KNOWN``.
    message: str
    #: As in ``Failed``.
    stopped: str = ""
    observed: Literal["no_write_seen", "nothing_told"] = "nothing_told"

    def __post_init__(self) -> None:
        if self.message not in [message for (_, observed), message in NOT_KNOWN.items()
                                if observed == self.observed]:
            raise ValueError(f"no sentence for {self.observed!r}: {self.message!r}")


Outcome = Refused | Written | Failed | Unknown


@dataclass(frozen=True, slots=True)
class Performed:
    """What a door inside the app says of its own write. No tool ran, so it knows."""

    ok: bool
    began: Commit
    opened: bool = False
    verified: bool = False
    message: str = ""

    def __post_init__(self) -> None:
        if self.began is Commit.NOT_TOLD:
            raise ValueError("a door inside the app knows whether its write began")
        if self.ok and self.began is not Commit.BEGUN:
            raise ValueError("a write that ended well has begun")
