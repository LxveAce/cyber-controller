"""What a board said, as one frozen record for each kind of thing it can say.

A record names its fields and their bounds. ``record`` holds the rule when a class is declared
and again each time a record is built, so a reading the board did not give is ``None`` and
never 0, and nothing changes a record once it is made.

The old route still reads a record as a name and a dict. ``Event.event_type`` and ``Event.data``
give them from the class attributes ``OLD``, the old event name, and ``OLD_KEYS``, the old key
of each field that had one.
"""
from __future__ import annotations

import dataclasses
import logging
import re
import threading
import types
import typing
from collections.abc import Callable, Mapping
from enum import Enum

from src.core.hearing import Standing

__all__ = [
    "AlprSeen", "ApListed", "ApSeen", "ArmSaid", "ArmWord", "AttackStarted", "AttackStopped",
    "BleReport", "BleSeen", "BoardSaid", "ClientSeen", "Event", "InfoSaid", "Length", "LineKind",
    "Mac", "NfcSeen", "Range", "ReportForm", "RfidSeen", "Sighting", "StopAnswer", "SubGhzSeen",
    "TextLine", "channel_of", "name_hex_of", "number_of", "record", "rssi_of",
]

log = logging.getLogger(__name__)

#: Each refusal already logged, by its class, its field and its rule. All three are names
#: the code declares, so nothing a board sent or a caller passed can add to it, and it holds
#: a few entries for each field of each record class at most.
_told: set[tuple[str, str, str]] = set()
_telling = threading.Lock()
#: The name a builder gives for itself. It is printed, so it is a plain word and no line.
_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,31}")


@dataclasses.dataclass(frozen=True, slots=True)
class Range:
    """The lowest and the highest value an ``int`` field takes, both included."""

    lo: int
    hi: int

    def __post_init__(self) -> None:
        if type(self.lo) is not int or type(self.hi) is not int or self.lo > self.hi:
            raise ValueError("a Range is two whole numbers, the lower first")


@dataclasses.dataclass(frozen=True, slots=True)
class Length:
    """The fewest and the most a field that can grow takes: the characters of a ``str``, the
    bytes of a ``bytes``, or the items of a tuple of any number."""

    lo: int
    hi: int

    def __post_init__(self) -> None:
        if type(self.lo) is not int or type(self.hi) is not int or not 0 <= self.lo <= self.hi:
            raise ValueError("a Length is two whole numbers from 0, the lower first")


_CANONICAL = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}")
# Six octets with colons, with dashes or with nothing between them, the same all the way.
_SPELLED = re.compile(r"[0-9A-Fa-f]{2}(:|-|)[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}")


class Mac(str):
    """A hardware address in its one form: six octets, upper case, with colons."""

    __slots__ = ()

    def __new__(cls, text: str) -> Mac:
        if not isinstance(text, str) or _CANONICAL.fullmatch(text) is None:
            raise ValueError("a Mac is six upper-case octets with colons; Mac.of reads the rest")
        return str.__new__(cls, text)

    @classmethod
    def of(cls, value: object) -> Mac | None:
        """The address *value* spells, with colons, with dashes or bare, in either case and
        with spaces around it. None for anything else. Text of a class under ``str`` other
        than this one is not read, so no method of its own is called."""
        if type(value) is Mac:
            return value
        if type(value) is not str:
            return None
        text = value.strip()
        if _SPELLED.fullmatch(text) is None:
            return None
        digits = text.replace(":", "").replace("-", "").upper()
        return cls(":".join(digits[at:at + 2] for at in range(0, 12, 2)))


_RSSI = Range(-128, 127)
_CHANNEL = Range(1, 999_999_999)
_NUMBER = Range(0, 999_999_999)
# A sign and digits. More digits than any range here has are read as out of range.
_WHOLE = re.compile(r"[+-]?[0-9]{1,32}")


def _whole(value: object, within: Range) -> int | None:
    """*value* as a whole number inside *within*, or None. A fraction is not cut down to one.
    A value of a class under ``int``, ``float`` or ``str`` is not read, so no method of its
    own is called. A bool is one of those."""
    kind = type(value)
    if kind is int:
        number = value
    elif kind is float:
        if not value.is_integer():
            return None
        number = int(value)
    elif kind is str and _WHOLE.fullmatch(value.strip()):
        number = int(value)
    else:
        return None
    return number if within.lo <= number <= within.hi else None


def rssi_of(value: object) -> int | None:
    """A signal strength a board gave, from -128 to 127, or None when it gave none."""
    return _whole(value, _RSSI)


def channel_of(value: object) -> int | None:
    """A channel a board gave, from 1, or None when it gave none."""
    return _whole(value, _CHANNEL)


def number_of(value: object) -> int | None:
    """A place in a board's list or the count of a list run, from 0, or None."""
    return _whole(value, _NUMBER)


class LineKind(Enum):
    INFO = "info"
    STATUS = "status"
    WARNING = "warning"
    ERROR = "error"


class ReportForm(Enum):
    LIVE = "live"
    LIST = "list"


class _Unfit(Exception):
    """A record's own checks refused what it was to be built of. ``Event.of`` takes this, and
    nothing else, for a row a board spoiled. Any other error is a fault in the code that
    builds.

    It says the class, the field and the rule that was broken, in words the class's own
    declaration gives. Nothing of the value is in it, not its kind either.
    """

    def __init__(self, kind: str, field: str, rule: str, why: str) -> None:
        super().__init__(f"{kind}.{field} {why}")
        #: What tells this refusal from any other.
        self.told = (kind, field, rule)


class _UnfitKind(_Unfit, TypeError):
    """A field was given a value of another kind than its own."""


class _UnfitBound(_Unfit, ValueError):
    """A value is outside its field's bound, or the fields break the class's own rule."""


#: The rule a value breaks and what the field takes in its place, or None when the field
#: takes the value. The rule is "kind", "range" or "length".
_Refusal = Callable[[object], "tuple[str, str] | None"]
#: Names a field cannot take: the old view's, the method the record rule calls and the one
#: every record is built through.
_NOT_A_FIELD = frozenset({"data", "event_type", "raw", "OLD", "OLD_KEYS", "check", "of"})


def _old_data(event: Event) -> dict:
    data = {}
    for name, key in type(event).OLD_KEYS.items():
        value = getattr(event, name)
        if value is None:
            continue
        if isinstance(value, Enum):
            value = value.value
        elif isinstance(value, Mac):
            value = str(value)
        data[key] = value
    return data


class Event:
    """Anything a board's line is read as. A record is a class under this one that ``record``
    made. The three roots hold no field and are never built themselves."""

    __slots__ = ()
    #: The old key of each field the old route reads, by the field's name.
    OLD_KEYS: typing.ClassVar[Mapping[str, str]] = types.MappingProxyType({})

    def __new__(cls, *args: object, **fields: object) -> Event:
        # A class nobody checked could carry a dict, or sit under both lanes of the feed.
        if "_CHECKS" not in vars(cls):
            raise TypeError(f"{cls.__name__} was not made by record, so none can be built")
        return object.__new__(cls)

    def __post_init__(self) -> None:
        kind = type(self)
        for name, refusal in kind._CHECKS:
            refused = refusal(getattr(self, name))
            if refused is not None:
                rule, why = refused
                error = _UnfitKind if rule == "kind" else _UnfitBound
                raise error(kind.__name__, name, rule, why)
        check = getattr(kind, "check", None)
        if check is not None:
            try:
                check(self)
            except ValueError as refused:
                # What a check says is its author's, and may quote a value. A traceback
                # shows it as the cause, and it is no part of what this refusal says.
                raise _UnfitBound(kind.__name__, "check()", "check",
                                  "refuses these fields together") from refused

    @classmethod
    def of(cls, source: str, /, **fields: object) -> typing.Self | None:
        """The record these fields make, or None when the record refuses them.

        Whatever reads a board's values into a record builds it here. A value past a bound
        then costs that one row, where building the class itself would raise in the thread
        that reads the port.

        A refusal is logged as an error once for each class, field and rule, with *source*,
        the name of the builder that met it first. The line says those and the bound, which
        the class declares. It says nothing of the value and nothing a ``check()`` wrote.

        Only what the record's own checks refuse costs a row. A field the class does not
        have, one left out, a class that is no record and a fault inside a ``check()`` raise
        as they would without this door, since the code that builds is what is wrong.

        Raises:
            ValueError: *source* is not a lower-case word of at most 32 letters, digits and
                underscores.
        """
        if type(source) is not str or _SOURCE.fullmatch(source) is None:
            raise ValueError("Event.of takes its builder's own name first: a lower-case word "
                             "of at most 32 letters, digits and underscores")
        try:
            return cls(**fields)
        except _Unfit as refused:
            told, said = refused.told, str(refused)
        with _telling:
            new = told not in _told
            _told.add(told)
        if new:
            log.error("%s gave no %s: %s", source, cls.__name__, said)
        return None

    @property
    def event_type(self) -> str:
        """The name the old route knows this record by."""
        return type(self).OLD

    @property
    def data(self) -> dict:
        """A new dict of the fields the old route reads, each under its old key. A field that
        holds None is left out."""
        return _old_data(self)


class BoardSaid(Event):
    """What a board says of itself. Only these reach a handler on a reader's thread."""

    __slots__ = ()


class Sighting(Event):
    """A thing a board heard on the air. These reach their readers through mailboxes only."""

    __slots__ = ()


def _a(kind: type) -> str:
    if kind is type(None):
        return "None"
    return f"{'an' if kind.__name__[0] in 'aeiouAEIOU' else 'a'} {kind.__name__}"


def _exactly(kind: type, bound: Range | Length | None) -> _Refusal:
    def refusal(value: object):
        if type(value) is not kind:
            return "kind", f"is not {_a(kind)}"
        if isinstance(bound, Range) and not bound.lo <= value <= bound.hi:
            return "range", f"is outside {bound.lo} to {bound.hi}"
        if isinstance(bound, Length) and not bound.lo <= len(value) <= bound.hi:
            return "length", f"is not {bound.lo} to {bound.hi} {unit} long"
        return None
    unit = "bytes" if kind is bytes else "characters"
    return refusal


def _instance(kind: type) -> _Refusal:
    def refusal(value: object):
        return None if isinstance(value, kind) else ("kind", f"is not {_a(kind)}")
    return refusal


def _each(items: tuple[_Refusal, ...], count: Length | None) -> _Refusal:
    """The check of a tuple: of any number of one item within *count*, or of *items* in turn
    when there is no count."""
    def refusal(value: object):
        if type(value) is not tuple or not (count or len(value) == len(items)):
            return "kind", "is not a tuple of its items"
        if count and not count.lo <= len(value) <= count.hi:
            return "length", f"does not hold {count.lo} to {count.hi} items"
        for at, item in enumerate(value):
            refused = items[0 if count else at](item)
            if refused is not None:
                return refused[0], f"holds an item that {refused[1]}"
        return None
    return refusal


def _one_of(takers: tuple[_Refusal, ...], or_none: bool, takes: str) -> _Refusal:
    def refusal(value: object):
        if value is None and or_none:
            return None
        refusals = []
        for taker in takers:
            refused = taker(value)
            if refused is None:
                return None
            refusals.append(refused)
        # A value of the right kind that is out of bounds says more than the wrong kinds do.
        return next((refused for refused in refusals if refused[0] != "kind"),
                    ("kind", f"is not {takes}"))
    return refusal


def _said(hint: object) -> str:
    """What a field of type *hint* takes, as a refusal says it."""
    origin = typing.get_origin(hint)
    if origin is typing.Annotated:
        return _said(typing.get_args(hint)[0])
    if origin in (typing.Union, types.UnionType):
        return " or ".join(_said(option) for option in typing.get_args(hint))
    return "a tuple" if origin is tuple else _a(hint)


def _refusal_of(hint: object, where: str, bounds: tuple = ()) -> _Refusal:
    """The check a field of type *hint* makes when a record is built."""
    origin = typing.get_origin(hint)
    if origin is typing.Annotated:
        inner, *stated = typing.get_args(hint)
        return _refusal_of(inner, where, tuple(
            note for note in stated if isinstance(note, (Range, Length))))
    # A value that can grow states how far, so what a record can weigh is known from its
    # class alone. A number is one of those: an int has no largest value of its own.
    items = typing.get_args(hint) if origin is tuple else ()
    grows = None
    if hint is int:
        grows = Range
    elif hint in (str, bytes) or items[1:] == (Ellipsis,):
        grows = Length
    if grows is not None and not (len(bounds) == 1 and type(bounds[0]) is grows):
        raise TypeError(f"{where} can grow, and states no {grows.__name__} for how far, or "
                        "more than the one")
    if grows is None and bounds:
        raise TypeError(f"{where} states a Range or a Length on what takes neither")
    if hint in (str, bytes, int):
        return _exactly(hint, bounds[0])
    if origin in (typing.Union, types.UnionType):
        options = typing.get_args(hint)
        return _one_of(tuple(_refusal_of(option, where) for option in options
                             if option is not type(None)), type(None) in options, _said(hint))
    if grows is Length:
        return _each((_refusal_of(items[0], where),), bounds[0])
    if items:
        return _each(tuple(_refusal_of(item, where) for item in items), None)
    if hint in (float, bool, Mac):
        return _exactly(hint, None)
    if isinstance(hint, type) and (issubclass(hint, Enum) or "_CHECKS" in vars(hint)):
        return _instance(hint)
    # A dict, a list, a set or anything else here could be changed after the record is made,
    # or could hold what no reader was told to expect.
    raise TypeError(f"{where} is built from {hint!r}. A field is a str, int, float, bool, bytes, "
                    "Mac, an enum, a record, a tuple of those with its item type stated, or "
                    "one of those or None. A str, bytes and a tuple of any number state a "
                    "Length, and an int a Range")


def _holds_text(hint: object) -> bool:
    origin = typing.get_origin(hint)
    if origin is typing.Annotated:
        return _holds_text(typing.get_args(hint)[0])
    if origin in (typing.Union, types.UnionType, tuple):
        return any(_holds_text(item) for item in typing.get_args(hint))
    return hint is str


def _calls_super(member: object) -> bool:
    if isinstance(member, property):
        return any(_calls_super(part) for part in (member.fget, member.fset, member.fdel))
    function = getattr(member, "__func__", member)
    code = getattr(function, "__code__", None)
    return code is not None and "__class__" in code.co_freevars


def record(cls):
    """Make *cls* a record: a frozen, slotted, keyword-only dataclass whose fields are checked
    when one is built. This is the one way a record class is made.

    Raises:
        TypeError: The class or one of its fields breaks the record rule. The message names
            the class, and the field where one is at fault.
    """
    name = getattr(cls, "__name__", repr(cls))
    if not (isinstance(cls, type) and issubclass(cls, Event)):
        raise TypeError(f"{name} is not under Event")
    if issubclass(cls, Sighting) and issubclass(cls, BoardSaid):
        raise TypeError(f"{name} is under both Sighting and BoardSaid")
    if cls.__post_init__ is not Event.__post_init__:
        raise TypeError(f"{name} states a rule between its fields in check(), which the "
                        "record rule calls, and not in __post_init__")
    for attribute, member in vars(cls).items():
        # A slotted dataclass is a new class, so the call would fail when it is made.
        if _calls_super(member):
            raise TypeError(f"{name}.{attribute} calls super() with no arguments, which a "
                            "slotted record cannot answer")
    try:
        hints = typing.get_type_hints(cls, include_extras=True)
    except NameError as error:
        raise TypeError(f"{name} has an annotation that names nothing: {error}") from error
    checks = []
    for field, hint in hints.items():
        if hint is typing.ClassVar or typing.get_origin(hint) is typing.ClassVar:
            continue
        if field in _NOT_A_FIELD:
            raise TypeError(f"{name}.{field} takes a name the old view or the record rule uses")
        if field == "kind" and _holds_text(hint):
            # Readers would branch on the text, as they do on the old event name.
            raise TypeError(f"{name}.kind is text. A record's class says what kind it is, and "
                            "an enum says the rest")
        checks.append((field, _refusal_of(hint, f"{name}.{field}")))
    if "OLD_KEYS" in vars(cls):
        keys = cls.OLD_KEYS
        if not isinstance(keys, Mapping) or not all(
                isinstance(key, str) and isinstance(old, str) for key, old in keys.items()):
            raise TypeError(f"{name}.OLD_KEYS is not a mapping from a field's name to its old key")
        for field in keys:
            if field not in dict(checks):
                raise TypeError(f"{name}.OLD_KEYS names {field}, which is no field of the class")
        # Read-only, and a copy: the class body's dict is not kept.
        cls.OLD_KEYS = types.MappingProxyType(dict(keys))
    made = dataclasses.dataclass(frozen=True, slots=True, kw_only=True)(cls)
    made._CHECKS = tuple(checks)
    return made


_Rssi = typing.Annotated[int, _RSSI]
_Channel = typing.Annotated[int, _CHANNEL]
_Number = typing.Annotated[int, _NUMBER]
_Sixteen = typing.Annotated[int, Range(0, 65535)]
# What a whole line carried: the text of a line with no fields, or a payload that runs to the
# line's end. Its bound is the one the serial reader cuts a line with no end at
# (core/serial_handler.py, _MAX_LINE_CHARS). The reader can pass on a longer line that came
# in one read, and no record takes that one.
_LINE = 65536
_Line = typing.Annotated[str, Length(0, _LINE)]
# A name someone gave, or a label a firmware prints for a kind of thing. The drive's store
# takes this much of a name (core/field/codec.py, text).
_Name = typing.Annotated[str, Length(0, 64)]
# One token: a number as the board wrote it, a few hex digits, a word from a short list.
_Word = typing.Annotated[str, Length(0, 32)]
_GivenWord = typing.Annotated[str, Length(1, 32)]
_GivenName = typing.Annotated[str, Length(1, 64)]
# A board's word for how a network is secured. The drive's store, where the word ends up
# untouched, takes this much (core/field/codec.py, note), and no label the host's own
# sweep writes is longer (core/hostradio/wifi_sweep.py, _security).
_Label = typing.Annotated[str, Length(0, 160)]


def _run_and_number_together(seen: ApSeen | ClientSeen) -> None:
    # A number is a place in one run of a board's list, and means nothing without it.
    if (seen.run is None) != (seen.number is None):
        raise ValueError(f"{type(seen).__name__} takes a run and a number together, or neither")


@record
class TextLine(Event):
    """A line that had no fields, by what the board meant with it."""

    OLD_KEYS = {"text": "message"}
    text: _Line
    kind: LineKind

    @property
    def event_type(self) -> str:
        return self.kind.value


class ArmWord(Enum):
    """What a board's word on its gate means to the app."""

    SAFE = "safe"
    PENDING = "pending"
    ARMED = "armed"
    TX_DISABLED = "tx_disabled"
    #: A word the app does not know. It is shown as the board printed it.
    OTHER = "other"


@record
class ArmSaid(BoardSaid):
    """The state of a board's gate on its attacks, in the board's word."""

    OLD = "arm_state"
    OLD_KEYS = {"said": "state", "token": "token", "window_s": "window"}
    #: The word as the board printed it.
    said: _GivenWord
    #: The code the board asks to be typed back, and the seconds it gives for that.
    token: _Number | None
    window_s: typing.Annotated[int, Range(1, 86_400)] | None
    standing: Standing = Standing.UNASKED

    @property
    def word(self) -> ArmWord:
        try:
            return ArmWord(self.said)
        except ValueError:
            return ArmWord.OTHER


@record
class AttackStarted(BoardSaid):
    """An attack a board said it started. It raises care, so it has no standing."""

    OLD = "attack_seen"
    OLD_KEYS = {"name": "started"}
    #: From the parser's own table, never from a line.
    name: _GivenName


@record
class AttackStopped(BoardSaid):
    """The attacks a board said it ended, or cannot run."""

    OLD = "attack_seen"
    OLD_KEYS = {"names": "stopped"}
    #: From the parser's own table, never from a line.
    names: typing.Annotated[tuple[_GivenName, ...], Length(1, 16)]
    standing: Standing = Standing.UNASKED


@record
class StopAnswer(BoardSaid):
    """A line that a firmware's table reads as the answer to a stop."""

    OLD = "info"
    OLD_KEYS = {"words": "message"}
    #: The whole line.
    words: typing.Annotated[str, Length(1, 256)]
    standing: Standing = Standing.UNASKED


@record
class InfoSaid(BoardSaid):
    """What a board says it is, what it can do and how its gate stands. None is what the line
    did not say."""

    OLD = "device_info"
    OLD_KEYS = {"fw": "fw", "board": "board", "chip": "chip", "ui": "ui", "panel": "panel",
                "target_said": "target_said", "ops_attach": "ops_attach", "heap": "heap",
                "proto_version": "proto_version", "tx": "tx", "capabilities": "caps_tokens",
                "arm": "arm"}
    fw: _Name | None
    board: _Name | None
    chip: _Name | None
    ui: _Name | None
    panel: _Name | None
    #: The firmware a relay says its board runs. It is shown, and binds nothing.
    target_said: _Name | None
    #: How many operations are ready, how many are planned, and how many are neither: those that
    #: need a module attached and those the board cannot run. All three or none.
    ops_ready: _Number | None
    ops_planned: _Number | None
    ops_other: _Number | None
    #: How many of ops_other need a module attached.
    ops_attach: _Number | None
    #: Free memory, in bytes.
    heap: _Number | None
    proto_version: _Number | None
    #: Whether the build can transmit attacks at all.
    tx: bool | None
    capabilities: typing.Annotated[tuple[_GivenWord, ...], Length(0, 64)] | None
    #: The board's word on its gate, and the standing of that word alone.
    arm: _GivenWord | None
    standing: Standing = Standing.UNASKED

    @property
    def data(self) -> dict:
        data = _old_data(self)
        if self.ops_ready is not None:
            data["ops"] = {"ready": self.ops_ready, "planned": self.ops_planned,
                           "attachable_unavailable": self.ops_other}
        return data

    def check(self) -> None:
        counts = (self.ops_ready, self.ops_planned, self.ops_other)
        if None in counts and counts != (None, None, None):
            raise ValueError("InfoSaid takes all three counts of operations, or none")


@record
class ApSeen(Sighting):
    """An access point, known by its address."""

    OLD = "ap_found"
    OLD_KEYS = {"address": "bssid", "name": "ssid", "name_incomplete": "name_incomplete",
                "channel": "channel", "rssi": "rssi", "auth": "encryption", "band": "band",
                "run": "run", "number": "index"}
    address: Mac
    #: Empty for a network that hides its name. None when the board gave no name.
    name: _Name | None
    name_incomplete: bool = False
    channel: _Channel | None
    rssi: _Rssi | None
    #: The board's own word for how the network is secured. Empty when it gave none.
    auth: _Label
    band: _Word
    #: A board's detector called it a rogue access point.
    rogue: bool = False
    #: The run of the board's list and the place in it, both or neither.
    run: _Number | None
    number: _Number | None

    @property
    def event_type(self) -> str:
        return "rogue_ap" if self.rogue else type(self).OLD

    def check(self) -> None:
        _run_and_number_together(self)


@record
class ApListed(Sighting):
    """An access point a board listed with a number and no address. The run and the number are
    all that tell it from another."""

    OLD = "ap_found"
    OLD_KEYS = {"run": "run", "number": "index", "name": "ssid",
                "name_incomplete": "name_incomplete", "said_address": "said_bssid",
                "channel": "channel", "rssi": "rssi"}
    run: _Number
    number: _Number
    name: _Name
    name_incomplete: bool = False
    #: Text the row printed where an address goes. It is never an identity.
    said_address: _Word
    channel: _Channel | None
    rssi: _Rssi | None


@record
class ClientSeen(Sighting):
    """A station, and the access point it was seen with when the board said which."""

    OLD = "client_found"
    OLD_KEYS = {"address": "client_mac", "ap": "ap_mac", "channel": "channel", "rssi": "rssi",
                "run": "run", "number": "index"}
    address: Mac
    ap: Mac | None
    channel: _Channel | None
    rssi: _Rssi | None
    run: _Number | None
    number: _Number | None

    def check(self) -> None:
        _run_and_number_together(self)


_NAME_HEX = Length(0, 128)


def name_hex_of(value: object) -> str | None:
    if (type(value) is str and len(value) <= _NAME_HEX.hi
            and re.fullmatch(r"(?:[0-9a-fA-F]{2})*", value)):
        return value
    return None


@record
class BleSeen(Sighting):
    """A Bluetooth device a board gave an address for."""

    OLD = "ble_found"
    # The old readers of an address type and of a maker's number read these two keys
    # (core/target_ingest.py, core/ble_analyzer.py, core/ble_fact_projection.py).
    OLD_KEYS = {"address": "mac", "address_type": "type", "name": "name",
                "name_hex": "name_hex", "name_incomplete": "name_incomplete", "label": "label",
                "label_incomplete": "label_incomplete", "rssi": "rssi", "company": "company",
                "appearance": "appr", "seen_as": "kind", "tracker": "tracker"}
    address: Mac
    address_type: _Word
    name: _Name | None
    name_hex: typing.Annotated[str, _NAME_HEX] | None
    #: The name or the label is as much of a longer one as a record keeps.
    name_incomplete: bool = False
    label: _Name
    label_incomplete: bool = False
    rssi: _Rssi | None
    #: The Bluetooth SIG number of the maker.
    company: _Sixteen | None
    appearance: _Sixteen | None
    #: What the board's own detector took the device for, in its word.
    seen_as: _Word
    tracker: bool = False

    def check(self) -> None:
        if self.name_hex is not None and name_hex_of(self.name_hex) is None:
            raise ValueError("expected whole hexadecimal bytes")


@record
class BleReport(Sighting):
    """A Bluetooth row a board could not address: a label and a signal, live or from its list."""

    OLD = "ble_observation"
    OLD_KEYS = {"label": "label", "rssi": "rssi", "form": "format", "number": "reported_index",
                "label_truncated": "label_truncated"}
    label: typing.Annotated[str, Length(1, 256)]
    rssi: _Rssi
    form: ReportForm
    run: _Number | None
    number: _Number | None
    label_truncated: bool

    @property
    def data(self) -> dict:
        # Today's check of a report takes none without this key set to false.
        return {**_old_data(self), "addressable": False}

    def check(self) -> None:
        listed = self.form is ReportForm.LIST
        if (self.run is None) is listed or (self.number is None) is listed:
            raise ValueError("BleReport of a list takes its run and its number, and a live one "
                             "takes neither")


@record
class AlprSeen(Sighting):
    """A licence plate camera, known by its address."""

    OLD = "alpr_found"
    OLD_KEYS = {"address": "mac", "name": "ssid", "method": "detection_method", "oui": "oui",
                "frequency": "frequency", "channel": "channel", "rssi": "rssi"}
    address: Mac
    name: _Name
    method: _Name
    oui: _Word
    frequency: _Word
    channel: _Channel | None
    rssi: _Rssi | None


@record
class SubGhzSeen(Sighting):
    """A sub-GHz signal, by its frequency, how it is sent and what it carried."""

    OLD = "subghz_found"
    OLD_KEYS = {"frequency": "frequency", "protocol": "modulation", "code": "data",
                "rssi": "rssi"}
    frequency: _GivenWord
    protocol: _Name
    code: _Line
    rssi: _Rssi | None


@record
class NfcSeen(Sighting):
    """An NFC tag, by its UID."""

    OLD = "nfc_found"
    OLD_KEYS = {"uid": "uid", "tag_type": "nfc_type", "atqa": "atqa", "sak": "sak"}
    #: At most ten bytes, as hex with or without something between them.
    uid: _GivenWord
    tag_type: _Name
    atqa: _Word
    sak: _Word


@record
class RfidSeen(Sighting):
    """A 125 kHz tag, by its serial number."""

    OLD = "rfid_found"
    OLD_KEYS = {"serial": "uid", "tag_type": "rfid_type", "contents": "data"}
    #: The tag's data stands for its serial when the board gave no other, so it takes as
    #: much as the data does.
    serial: typing.Annotated[str, Length(1, _LINE)]
    tag_type: _Name
    contents: _Line
