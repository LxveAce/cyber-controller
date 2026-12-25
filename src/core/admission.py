"""The pass a write shows at the door it goes through.

A ``WriteMark`` says that some work is writing. A pass says more: which door it is for, which
port or drive, and which arguments and checked files. The door asks ``enter`` before it does
anything else, and a pass is good for one entry while its work still holds what it writes to.

A module that calls ``_admit`` gets a pass, whoever it is. Who may name it is listed in
``tests/test_firmware_contract.py``.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from weakref import WeakKeyDictionary

from src.core.tool_process import WriteMark


class Door(Enum):
    """The way a write leaves the app."""

    TOOL = "tool start"
    UF2 = "uf2 copy"
    DRIVE = "drive writer"


class Check(Enum):
    """What refused an entry. They are looked at in this order, and the first that fails is the
    one that is told."""

    #: It is not a pass ``_admit`` made.
    MAKER = "maker"
    #: It was entered before.
    USED = "used"
    #: The work no longer holds its port or drive.
    HOLD = "hold"
    DOOR = "door"
    TARGET = "target"


class NotAdmitted(RuntimeError):
    """A door was asked to write without a pass for that write. Nothing was started, and a pass
    that was good for another door or target still is."""

    def __init__(self, check: Check, words: str) -> None:
        super().__init__(words)
        self.check = check


@dataclass(frozen=True, slots=True)
class Staged:
    """A checked file, as the copy of it in the work's own folder."""

    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class Entry:
    """What a door is given for a pass."""

    mark: WriteMark
    argv: tuple[str, ...]
    #: By role, read only.
    files: Mapping[str, Staged]
    #: What the maker of the staging folder answered. The door that needs it reads it.
    folder: object


class Admitted:
    """A pass. It holds nothing, so there is nothing in it to copy out or to set back: what it
    stands for is kept by this module."""

    __slots__ = ("__weakref__",)

    def __new__(cls, *args, **kwargs):
        raise TypeError("A pass is made for one write by _admit.")


@dataclass(frozen=True, slots=True)
class _Pass:
    door: Door
    target: str
    live: Callable[[], bool]
    entry: Entry


#: What each pass stands for, and None once it was entered, so that no used mark is kept here.
_passes: WeakKeyDictionary[Admitted, _Pass | None] = WeakKeyDictionary()
_lock = threading.Lock()


def _admit(*, door: Door, target: str, live: Callable[[], bool], mark: WriteMark,
           argv: Sequence[str] = (), files: Mapping[str, Staged] = {},
           folder: object = None) -> Admitted:
    """Make the pass for one write through *door* to *target*. *live* says whether the work
    still holds that target. ``enter`` calls it with the lock held, so it must be a plain look.

    Raises:
        TypeError: *door* is no ``Door``, or *mark* is no ``WriteMark``.
        ValueError: there is no target, a tool start has no arguments, or another door has some.
    """
    if not isinstance(door, Door):
        raise TypeError(f"A pass is made for a Door, not {door!r}.")
    if not isinstance(mark, WriteMark):
        raise TypeError(f"A pass is made with the mark of its write, not {mark!r}.")
    if not target:
        raise ValueError(f"The pass for a {door.value} names no target.")
    if door is Door.TOOL and not argv:
        raise ValueError("The pass for a tool start names no tool to start.")
    if door is not Door.TOOL and argv:
        raise ValueError(f"The pass for a {door.value} takes no arguments.")
    # The constructor refuses everyone, this module too.
    given = object.__new__(Admitted)
    entry = Entry(mark, tuple(argv), MappingProxyType(dict(files)), folder)
    with _lock:
        _passes[given] = _Pass(door, target, live, entry)
    return given


def enter(given: object, door: Door, target: str) -> Entry:
    """Spend the pass *given* at *door* for a write to *target*, and give what it was made with.

    It is a function and no method, so that a door handed something else runs none of its code.
    The target is compared as it stands: ``com7`` is not ``COM7``.

    Raises:
        NotAdmitted: *given* is no pass for this write now. Nothing is spent.
    """
    def refused(check: Check, why: str) -> NotAdmitted:
        asked = door.value if isinstance(door, Door) else door
        return NotAdmitted(check, f'The {asked} for "{target}" was refused: {why}.')

    # Before the table is asked: an object of another type can say that it equals a pass.
    if type(given) is not Admitted:
        raise refused(Check.MAKER, "it was handed no pass")
    with _lock:
        if given not in _passes:
            raise refused(Check.MAKER, "the app did not make its pass")
        made = _passes[given]
        if made is None:
            raise refused(Check.USED, "its pass was used before")
        if not made.live():
            raise refused(Check.HOLD, "the work no longer holds what its pass was made for")
        if made.door is not door:
            raise refused(Check.DOOR, f"its pass is for a {made.door.value}")
        if made.target != target:
            raise refused(Check.TARGET, f'its pass is for "{made.target}"')
        _passes[given] = None
    return made.entry
