"""What a person asks of a board or a drive: the job, what it goes to and what they said yes to.

``ask`` keeps each value as it was given or says which one is wrong, and what it gives cannot be
changed afterwards. It looks at no profile, port, file, drive or setting, so a page can ask while
it only wants to know. A word of consent that is missing is no fault here: the plan of the job
says which word it needs, and the person can then be asked for it.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from enum import StrEnum
from typing import Any, Literal, NoReturn, get_args

from src.core.backends.sd_backend import DriveTarget
from src.core.firmware.schema import Sha256


class Confirm(StrEnum):
    """A danger that was named to the person. A request has the word where they said yes to it, or
    where they have said that they are not to be asked."""

    ERASES_BOARD = "erases-board"
    WRITES_AT_A_PLACE = "writes-at-a-place"
    ERASES_DRIVE = "erases-drive"
    REPLACES_FIRMWARE = "replaces-firmware"
    UNPROVEN_TOOL = "unproven-tool"
    UNVERIFIED_IMAGE = "unverified-image"


#: What the words are handed over in. A dict of words and answers would say yes to a word that it
#: has a no for, and the view of its keys has lost the no already.
_Words = list[Confirm] | tuple[Confirm, ...] | set[Confirm] | frozenset[Confirm]


@dataclass(frozen=True, slots=True)
class OnPort:
    #: As the engine holds it: "com7" is not "COM7".
    port: str
    #: Whether the board on the port is still the one that was meant. It is asked once the port is
    #: held.
    same_board: Callable[[], bool] | None = None


@dataclass(frozen=True, slots=True)
class OnDrive:
    #: As the picker listed it. The write lists the drive again and holds it to this.
    drive: DriveTarget


@dataclass(frozen=True, slots=True)
class OnUf2Volume:
    #: None for the one volume there is.
    volume: str | None = None
    #: A port that was named all the same. It is kept to say that nothing was done to it.
    left_alone: str = ""


@dataclass(frozen=True, slots=True)
class FoundByTool:
    """The tool finds the board itself."""

    #: As in ``OnUf2Volume``.
    left_alone: str = ""


Target = OnPort | OnDrive | OnUf2Volume | FoundByTool

_Mode = Literal["app", "full"]
_ImageKind = Literal["pi", "os", "tails"]


@dataclass(frozen=True, slots=True)
class Firmware:
    #: The profile's id and not the name that a person sees.
    profile: str
    #: Empty for the one build there is for the chip.
    build: str = ""
    #: A board of the profile by its name, and not the board on the port. Empty: not said.
    board: str = ""
    #: None for the profile's own.
    mode: _Mode | None = None
    erase_first: bool = False
    pre_backup: bool = False


@dataclass(frozen=True, slots=True)
class OwnFile:
    """A file of the person's store of firmware files."""

    name: str
    #: Of the bytes that were reviewed.
    sha256: Sha256
    #: None for where its kind puts it.
    place: int | None = None


@dataclass(frozen=True, slots=True)
class Backup:
    label: str = ""


@dataclass(frozen=True, slots=True)
class Restore:
    name: str
    sha256: Sha256


@dataclass(frozen=True, slots=True)
class Erase:
    """The whole flash."""


@dataclass(frozen=True, slots=True)
class Probe:
    """The probe that finds out which panel a CYD board has. It replaces the board's firmware."""


@dataclass(frozen=True, slots=True)
class DriveImage:
    """An image for a whole drive: one of a Pi profile's release ("pi"), an operating system as the
    catalogue has it ("os"), or Tails as its own feed has it ("tails").

    The catalogue has Tails too, and that is another way to it. Where the feed does not answer, the
    catalogue goes on with the release that is pinned in it. "tails" stops there, and with an image
    on this computer it does not ask the feed at all."""

    kind: _ImageKind
    #: The id of the profile, or that of the system in the catalogue. For "tails" it is "tails",
    #: since the feed has no other system.
    of: str
    #: The image of the release by its name. A "pi" needs one, since its release has several. The
    #: other two have none: the catalogue and the feed give one image each, so there is no choice to
    #: name.
    name: str = ""
    #: The path of an image on this computer, in place of a download. Neither this nor one of the
    #: next three is for a "pi".
    local: str = ""
    #: The release that the catalogue names, and not the latest. For an "os" alone: the feed has
    #: only the latest.
    pinned: bool = False
    #: The hash that the person gave.
    sha256: Sha256 | None = None
    #: The path of a detached signature.
    signature: str = ""
    read_back: bool = True


Job = Firmware | OwnFile | Backup | Restore | Erase | Probe | DriveImage


@dataclass(frozen=True, slots=True, init=False)
class Request:
    """One job as it was asked for. ``ask`` makes it."""

    job: Job
    target: Target
    work_id: str
    consent: frozenset[Confirm]
    #: None for the backend's own.
    baud: int | None
    #: False where only a copy that is kept here may be written.
    network: bool
    #: The digest of the plan that the person saw. None where they were shown none.
    reviewed: str | None

    def __new__(cls, *args, **kwargs):
        raise TypeError("A Request is made by ask.")

    def __setstate__(self, state):
        # The dataclass's own would write each field unchecked, and the two oldest forms of pickle
        # come to it without __new__.
        raise TypeError("A Request is not copied. ask makes each one.")


class NotAsked(ValueError):
    """Why something was no request. *field* is the place of the value, as ``job.sha256``.
    *problem* is one of the sentences that stand in this module, for the person to read. It says
    nothing of the value or its type: that can be a path or a name of theirs, and this is logged."""

    def __init__(self, field: str, problem: str) -> None:
        super().__init__(field, problem)
        self.field = field
        self.problem = problem

    def __str__(self) -> str:
        return f"{self.field}: {self.problem}"


_ON_A_PORT = ((OnPort,), "Choose a serial port for this job.")
#: What each job goes to, and what to do where the target is something else.
_GOES_TO: Mapping[type, tuple[tuple[type, ...], str]] = {
    Firmware: ((OnPort, OnUf2Volume, FoundByTool),
               "Choose a serial port or a UF2 drive, or let the tool find the board."),
    OwnFile: _ON_A_PORT,
    Backup: _ON_A_PORT,
    Restore: _ON_A_PORT,
    Erase: _ON_A_PORT,
    Probe: _ON_A_PORT,
    DriveImage: ((OnDrive,), "Choose a drive for this job."),
}

#: What each kind of image leaves no meaning.
_LEFT_OUT: Mapping[_ImageKind, tuple[str, ...]] = {
    "pi": ("local", "pinned", "sha256", "signature"),
    "os": ("name",),
    "tails": ("name", "pinned"),
}

#: esptool erases whole sectors. A write that began inside one would erase what lies before it.
_SECTOR_BYTES = 0x1000
_DIGEST = re.compile(r"[0-9a-f]{64}")

#: Says what to do about a value, and nothing where it may stand. Types are compared and not asked
#: for with isinstance, since True is an int and a Confirm is a str.
_Check = Callable[[Any], str]


def _text(value: Any) -> str:
    return "" if type(value) is str else "Use text."


def _filled(value: str) -> str:
    return "" if value else "Do not leave this empty."


def _at_most(length: int, value: str) -> str:
    return "" if len(value) <= length else f"Use at most {length} characters."


def _printable(value: Any) -> str:
    return _text(value) or (
        "" if value.isprintable()
        else "Remove the characters that cannot be printed, such as a line break.")


def _work_id(value: Any) -> str:
    return _printable(value) or _filled(value)


def _trimmed(value: Any) -> str:
    return _printable(value) or (
        "" if value == value.strip() else "Remove the space at the start or the end.")


def _name(value: Any) -> str:
    return _trimmed(value) or _filled(value)


def _name_or_empty(value: Any) -> str:
    return _trimmed(value) or _at_most(255, value)


def _label(value: Any) -> str:
    return _text(value) or _at_most(80, value)


def _path_or_empty(value: Any) -> str:
    return _text(value) or ("Remove the null character." if "\0" in value else "")


def _path(value: Any) -> str:
    return _path_or_empty(value) or _filled(value)


def _name_in_a_store(value: Any) -> str:
    return _path(value) or ("Use the name alone, without a slash." if "/" in value else "")


def _digest(value: Any) -> str:
    return ("" if type(value) is str and _DIGEST.fullmatch(value)
            else "Use 64 lowercase hexadecimal digits.")


def _flag(value: Any) -> str:
    return "" if type(value) is bool else "Use true or false."


def _speed(value: Any) -> str:
    return "" if type(value) is int and value > 0 else "Use a whole number above 0."


def _place(value: Any) -> str:
    return ("" if type(value) is int and value >= 0 and value % _SECTOR_BYTES == 0
            else f"Use 0 or a higher multiple of {_SECTOR_BYTES:#x}.")


def _drive(value: Any) -> str:
    return "" if type(value) is DriveTarget else "Choose a drive from the list."


def _callable(value: Any) -> str:
    return "" if callable(value) else "Use a function, or leave this out."


def _one_of(words: tuple[str, ...]) -> _Check:
    return lambda value: ("" if type(value) is str and value in words
                          else f"Use one of these words: {', '.join(words)}.")


def _or_none(check: _Check) -> _Check:
    return lambda value: "" if value is None else check(value)


#: What each value is held to. A record with a field that is missing here cannot be asked with.
_HELD_TO: Mapping[type, Mapping[str, _Check]] = {
    OnPort: {"port": _name, "same_board": _or_none(_callable)},
    OnDrive: {"drive": _drive},
    OnUf2Volume: {"volume": _or_none(_path), "left_alone": _printable},
    FoundByTool: {"left_alone": _printable},
    Firmware: {"profile": _name, "build": _name_or_empty, "board": _name_or_empty,
               "mode": _or_none(_one_of(get_args(_Mode))), "erase_first": _flag,
               "pre_backup": _flag},
    OwnFile: {"name": _name_in_a_store, "sha256": _digest, "place": _or_none(_place)},
    Backup: {"label": _label},
    Restore: {"name": _name_in_a_store, "sha256": _digest},
    Erase: {},
    Probe: {},
    DriveImage: {"kind": _one_of(get_args(_ImageKind)), "of": _name, "name": _name_or_empty,
                 "local": _path_or_empty, "pinned": _flag, "sha256": _or_none(_digest),
                 "signature": _path_or_empty, "read_back": _flag},
}


def _refuse(field: str, problem: str) -> NoReturn:
    refusal = NotAsked(field, problem)
    try:
        raise refusal
    finally:
        # An error that the caller was handling can name what this one leaves out. "from None" only
        # hides it from a printed traceback.
        refusal.__context__ = None
        del refusal


def _hold(field: str, value: Any, check: _Check) -> None:
    if problem := check(value):
        _refuse(field, problem)


def _hold_each(part: str, record: Job | Target) -> None:
    for field in fields(record):
        _hold(f"{part}.{field.name}", getattr(record, field.name),
              _HELD_TO[type(record)][field.name])


def _hold_together(job: Job, target: Target) -> None:
    """Refuse a field that the others leave no meaning, and one that they cannot do without."""
    if type(job) is Firmware and job.pre_backup and type(target) is not OnPort:
        _refuse("job.pre_backup", "Choose a serial port for the backup, or turn the backup off.")
    if type(job) is not DriveImage:
        return
    if job.kind == "pi" and not job.name:
        _refuse("job.name", "Choose an image of the release.")
    if job.kind == "tails" and job.of != "tails":
        _refuse("job.of", "Use tails here. The Tails feed has no other system.")
    for name in _LEFT_OUT[job.kind]:
        if getattr(job, name):
            _refuse(f"job.{name}", "Leave this out for this kind of image.")


def _consent(given: _Words) -> frozenset[Confirm]:
    if type(given) in (list, tuple, set, frozenset):
        words = tuple(given)
        # Before they are a set: a text equals its member, and a set would keep one of the two.
        if all(type(word) is Confirm for word in words):
            return frozenset(words)
    _refuse("consent", "Give a list of the confirmations that the app asks for.")


def ask(job: Job, target: Target, *, work_id: str,
        consent: _Words = frozenset(), baud: int | None = None, network: bool = True,
        reviewed: str | None = None) -> Request:
    """The request for *job* on *target*, with every value as it was given.

    It opens, asks and logs nothing, and does not call ``same_board``.

    Raises:
        NotAsked: a value is not of its form, or two do not go together. It names the first.
    """
    if type(job) not in _GOES_TO:
        _refuse("job", "Choose a job that the app has.")
    targets, choose = _GOES_TO[type(job)]
    if type(target) not in targets:
        _refuse("target", choose)
    _hold_each("job", job)
    _hold_each("target", target)
    _hold_together(job, target)
    _hold("work_id", work_id, _work_id)
    words = _consent(consent)
    _hold("baud", baud, _or_none(_speed))
    _hold("network", network, _flag)
    _hold("reviewed", reviewed, _or_none(_digest))

    # The constructor refuses everyone, this module too.
    made = object.__new__(Request)
    for name, value in (("job", job), ("target", target), ("work_id", work_id),
                        ("consent", words), ("baud", baud), ("network", network),
                        ("reviewed", reviewed)):
        object.__setattr__(made, name, value)
    return made
