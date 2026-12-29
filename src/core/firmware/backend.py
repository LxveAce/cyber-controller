"""The record of a way to flash: what a page says of it, the options a profile sets for it, where
its program is, what it would run and how its ending reads. A record opens nothing and starts
nothing.
"""
from __future__ import annotations

import pkgutil
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from functools import cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, NoReturn

from src.core.firmware.schema import Pattern

if TYPE_CHECKING:
    from src.core.firmware.outcome import Refused
    from src.core.firmware.plan import BoardRead, Build, FileRef, RunTool, Write
    from src.core.firmware.request import Job
    from src.core.firmware.schema import Images
    from src.core.firmware.toolrun import Ended


#: A release candidate can have a different command interface from the final release.
PRINTED_VERSION = Pattern(
    r"(?i)\b(?:qflipper(?:-cli)?|adafruit-nrfutil|nrfutil)\s+"
    r"(?:version\s+)?v?([0-9]+(?:\.[0-9]+){1,3}(?:\.post[0-9]+)?)(?=\s|$)")


class Commit(Enum):
    """Whether the first write, erase or truncation of the target has begun."""

    NOT_BEGUN = "not begun"
    BEGUN = "begun"
    NOT_TOLD = "not told"

    def __bool__(self) -> NoReturn:
        raise TypeError("a Commit has three values and is neither true nor false")


@dataclass(frozen=True, slots=True)
class Stages:
    """What one version of a tool prints around its commit point. Each is a pattern for one whole
    line."""

    before: tuple[str, ...] = ()
    writing: tuple[str, ...] = ()
    stopped_before: tuple[str, ...] = ()
    #: What it prints after it has stopped, such as a last word on the error. A line of ``before``
    #: does not stand for one: a tool that goes on after its stop line has not stopped.
    after_stop: tuple[str, ...] = ()
    #: A whole line that confirms the write itself finished.
    completed: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NoOptions:
    """For a backend that a profile sets nothing for."""


@dataclass(frozen=True, slots=True)
class Program:
    """Where a backend's program is on this computer."""

    #: The words that start it. Empty where it is not here, or where nothing is started.
    start: tuple[str, ...] = ()
    #: How it was found: "bundled", "PATH", or "profile" where the profile names it.
    source: str = ""
    version: str = ""
    #: The program that was asked for by name and is not the one found.
    missing: str = ""
    next_step: str = ""


@dataclass(frozen=True, slots=True)
class FromPackage:
    """The version is that of an installed Python package. Nothing is started for it."""

    package: str


@dataclass(frozen=True, slots=True)
class FromTool:
    """Version commands in order by lowercase program name without .exe.
    Group one of the pattern holds the version from a successful command."""

    forms: Mapping[str, tuple[tuple[str, ...], ...]]
    pattern: Pattern

    def __post_init__(self) -> None:
        object.__setattr__(self, "forms", MappingProxyType(dict(self.forms)))


@dataclass(frozen=True, slots=True)
class Asked:
    """What a plan is made from. It holds no port and no path but the program's."""

    job: Job
    #: The backend's own options record.
    options: object
    program: Program
    chip: str
    build: Build | None
    image: Images | None
    mode: Literal["", "app", "full"]
    erase_first: bool
    baud: int | None
    board: BoardRead | None


@dataclass(frozen=True, slots=True)
class Planned:
    """The files a job needs, the starts of the tool that write nothing, and the one write, or why
    there is none after those starts."""

    files: tuple[FileRef, ...]
    write: Write | Refused | None
    reads: tuple[RunTool, ...] = ()


@dataclass(frozen=True, slots=True)
class Verdict:
    """How a tool that ended by itself did."""

    ok: bool
    verified: bool = False
    #: What the tool or the check of its output says, with no word on whether the work failed.
    message: str = ""
    #: The way the tool ended shows that it wrote, whatever its lines tell. A code of 0 alone does
    #: not: the Realtek tool ends with it after a failure.
    wrote: bool = False


def by_exit_code(end: Ended) -> Verdict:
    """Good on code 0, for a tool whose code is known to tell it. A code does not tell whether a
    write had begun, so neither does this."""
    return Verdict(ok=end.code == 0)


def bundled(options: object) -> Program:
    """The program of a backend for which the app brings all it needs."""
    return Program(source="bundled")


def on_path(names: tuple[str, ...]) -> Callable[[object], Program]:
    """Looks for *names* on the PATH in their order, after the ``tool`` of the options where that
    is set."""
    def find(options: object) -> Program:
        tool = getattr(options, "tool", "")
        for name in (tool, *names) if tool else names:
            path = shutil.which(name)
            if path:
                asked_for = name == tool
                return Program((path,), "profile" if asked_for else "PATH",
                               missing="" if asked_for else tool)
        return Program(missing=tool)

    return find


@dataclass(frozen=True, slots=True)
class Backend:
    #: What a profile says after "with".
    name: str
    #: What a row of the firmware list shows, and the name a sentence gives the backend.
    label: str
    #: The tool a person installs for it, in words. Empty when the app brings what it needs.
    tool: str = ""
    #: The kinds of file (``firmware_file``) its tool is handed. Empty for a backend that is
    #: handed no single file of a release, or that checks its file its own way.
    takes: frozenset[str] = frozenset()
    #: Offer a backend only after it has worked on hardware.
    offered: bool = False
    #: What a flash does with the serial port it is named: "handed" to the tool; "freed", not
    #: handed, but the app lets go of its own connection on it first; "none", where the port is
    #: not needed and left alone.
    port: Literal["handed", "freed", "none"] = "handed"
    #: Where it takes no port: what finds the board, as the line that says a port named all the
    #: same is left alone begins. Empty for "<label> finds the board itself".
    finds_board: str = ""
    #: One flash through it, as a sentence names it after "Another". Empty for
    #: "flash with <label>".
    one_flash: str = ""
    #: The record that the rest of a ``flash`` beside its "with" is read into.
    options: type = NoOptions
    #: Finds its program by the options. It looks and starts nothing.
    find: Callable[[object], Program] | None = None
    #: How the version of its program is read.
    version: FromPackage | FromTool | None = None
    #: What has to be read from a board before a plan can be made.
    reads_board: frozenset[Literal["chip", "flash size", "partition table"]] = frozenset()
    #: The plan of each job. None: the backend cannot do that job.
    plan_flash: Callable[[Asked], Planned | Refused] | None = None
    plan_backup: Callable[[Asked], Planned | Refused] | None = None
    plan_restore: Callable[[Asked], Planned | Refused] | None = None
    plan_erase: Callable[[Asked], Planned | Refused] | None = None
    #: By the exact version of the tool, then by the command as its table names it. With no table
    #: for a version or a command, the lines tell nothing.
    stages: Mapping[str, Mapping[str, Stages]] = MappingProxyType({})
    #: How a tool that ended by itself did. There is no default: a good end is told to a person as
    #: a write that was done, so a backend says itself what shows it, ``by_exit_code`` too.
    ended: Callable[[Ended], Verdict] | None = None
    #: The write of a backend that starts no tool for it.
    perform: Callable[..., object] | None = None

    def __post_init__(self) -> None:
        plans = (self.plan_flash, self.plan_backup, self.plan_restore, self.plan_erase)
        if any(plans) and self.ended is None and self.perform is None:
            raise ValueError(f"{self.name} starts a tool and does not say how its end is judged")


@cache
def backends() -> Mapping[str, Backend]:
    """Every backend by its name. A module with no record, or with a name that is taken, is an
    error, and so is one that lies in the folder and is not in ``BACKENDS``: nothing else would say
    that it is left out."""
    # Each module of the package imports this one.
    from src.core.firmware import backends as package

    # The packaged app has no folder of modules, and its build was made from one that was checked.
    if not getattr(sys, "frozen", False):
        listed = {module.__name__.rpartition(".")[2] for module in package.BACKENDS}
        for found in pkgutil.iter_modules(package.__path__):
            if found.name not in listed:
                raise RuntimeError(f"{package.__name__}.{found.name} is not in BACKENDS")
    records: dict[str, Backend] = {}
    for module in package.BACKENDS:
        record = getattr(module, "BACKEND", None)
        if not isinstance(record, Backend):
            raise RuntimeError(f"{module.__name__} has no BACKEND")
        if record.name in records:
            raise RuntimeError(f"{module.__name__} is a second backend with the name {record.name}")
        records[record.name] = record
    return MappingProxyType(records)


def options_of() -> Mapping[str, type]:
    """The options record of each backend by its name, as ``schema.parse`` takes it."""
    return MappingProxyType({name: record.options for name, record in backends().items()})
