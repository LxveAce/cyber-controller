"""One declaration per command. The registry item, the request parser, the reply shape and
the description the browser draws from are all derived from it.

A handler module declares a `Panel` and decorates one function per command:

    antenna = Panel("calculator", "antenna", "Antenna")

    @antenna.query("calculator.calculate", label="Calculate", menu=("Tools", "Operate"))
    def calculate(call: Call, request: Lengths) -> Report: ...

The function takes the `web_context.Call` and the parsed request and returns the declared
result, or `Reply(result, again=..., expires=...)`. It refuses with `Refused(code, reason)`
and says it may have run with `Uncertain`. Request and result classes are frozen dataclasses.
A field's annotation may carry `Limit`, `Named`, `Shown` and, for a `Key`, a compiled pattern
inside `typing.Annotated`.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import math
import re
import traceback
import types
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import (
    Annotated,
    Any,
    Generic,
    Literal,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from werkzeug.exceptions import HTTPException

from . import envelope, failure_text, registry
from .registry import CLASSES, MAX_INTEGER, MENUS, SHORTCUTS

R = TypeVar("R")
T = TypeVar("T")

READ, WRITES, ERASES, SHARES, TX, ADMIN, STOP = "READ", "WRITES", "ERASES", "SHARES", "TX", "ADMIN", "STOP"
REVIEWED = frozenset({WRITES, ERASES, SHARES, TX, ADMIN})

# The registry kinds a derived item may use. The first four are the only kinds a hand-written
# manifest may use. `registry.KINDS` on both sides must equal this set with and without the
# trailing "?", and tests/workspace/kinds.json holds the three together.
SCALARS = ("string", "boolean", "integer", "number")
EXTENDED = ("list", "record")
NULLABLE = "?"

# Whether a field filled only by a server-issued key still needs the author's own classify.
# False keeps what a person can observe today: the core's classify step runs and passes.
# True makes a missing classify an import error. Nothing else in the tree reads this.
KEY_NEEDS_CLASSIFY = False

HOSTS = ("browser", "webview", "qtwebengine")


class Grade(Enum):
    PLAIN = ""
    LAB_ONLY = "lab-only"
    ILLEGAL_TX = "illegal-tx"

    @property
    def suffix(self) -> str:
        """What the graded id adds to the plain one: `Lab` for lab-only."""
        return self.value.split("-")[0].capitalize()


# Request kinds. A bare `str` in a request class is refused at import, with a message naming
# Line, Text and Key, because the three are checked differently and the author must choose.

@dataclass(frozen=True)
class Board:
    """A connected board of this document. On the wire: its port, kind `string`."""
    id: str
    port: str
    firmware: str | None


FILE_GONE = "Choose the file again."


@dataclass(frozen=True)
class FileRef:
    """A file staged by this user in this document. On the wire: its key, kind `string`."""
    key: str
    name: str
    size: int


class Line(str):
    """A line typed for a board. The request must also hold a Board or a list of them, the
    command must give `classify`, and the value is never echoed in a reply or an offer."""


class Text(str):
    """Free text for the app itself: a note, a name, a filter. Needs `classify`, as any
    unchecked string does today. `Limit` in the annotation bounds its length."""


class Key(str):
    """A key the server made earlier: a run id, a record id. In the browser only an offer or
    a select fills it. Its annotation must carry a compiled pattern, which the parser checks.
    Whether the key names something this user may read is the handler's own lookup."""


class Secret(str):
    """A password. Never echoed, never published to the shell's request slots, never logged."""


class Once(str):
    """An action result shown until the next successful action or until dismissed."""


_ONCE_LOCATION = "A text shown one time is a direct field of an action's result."


class Consent:
    """A tick the person gives for this one send. On the wire: `boolean`, and only true parses."""


@dataclass(frozen=True)
class Limit:
    """Bounds a number, or the length of a text or a list. `above` is a bound the value must
    exceed, for a quantity that cannot be zero."""
    low: float | None = None
    high: float | None = None
    above: float | None = None
    total_bytes: int | None = None


@dataclass(frozen=True)
class Named:
    """The wire name of a field when it is not the camelCase of the Python name. Existing
    commands keep the names they have, so `receiver_id` stays `receiver_id`."""
    wire: str


@dataclass(frozen=True)
class Words:
    """Display names keyed by the wire values of a Literal or Enum."""
    of: Mapping[str, str] = dataclasses.field(hash=False)

    def __post_init__(self):
        object.__setattr__(self, "of", types.MappingProxyType(dict(self.of)))


@dataclass(frozen=True)
class Shown:
    """How a field is drawn. An empty label omits a fact's heading. An empty string
    for `empty` omits an empty list. Neither changes the result sent to the page."""
    label: str | None = None
    unit: str | None = None
    low: float | None = None
    high: float | None = None
    width: int | None = None
    tone: Literal["", "warning", "danger"] = ""
    empty: str | None = None
    view: str | None = None
    hidden: bool = False


# Result kinds.

@dataclass(frozen=True)
class Offer:
    """A press the server proposes. `fixed` holds the request fields this offer settles, by
    wire name. The server parses and checks the whole request again when the press arrives."""
    command: str
    fixed: dict[str, Any]
    label: str | None = None
    blocked: str = ""
    grade: Grade = Grade.PLAIN
    current: bool = False
    select: bool = False


@dataclass(frozen=True)
class Run:
    """Something that goes on after the reply. `follow` is the query to keep asking, or None
    when a page view follows it by other means. `how` leaves room for a socket."""
    id: str
    state: str
    stop: Offer | None = None
    follow: Offer | None = None
    how: Literal["poll", "socket"] = "poll"


@dataclass(frozen=True)
class Reply(Generic[T]):
    value: T
    again: float | None = None
    expires: float | None = None


@dataclass(frozen=True)
class Sift:
    sort: str | None
    down: bool
    find: str


@dataclass(frozen=True)
class Paged(Generic[T]):
    rows: list[T]
    total: int
    next: Offer | None = None
    all: int | None = None


@dataclass(frozen=True)
class Subject:
    """What a review is bound to. `encode()` gives the string the core hashes into the
    decision key and writes to the audit line. A migrated command must produce the same
    strings its old handler did, and its test compares them."""
    kind: str
    key: str
    facts: tuple[tuple[str, str], ...] = ()
    legacy: str | None = None

    def encode(self) -> str:
        if self.legacy is not None:
            return self.legacy
        if not self.facts:
            return f"{self.kind}:{self.key}"
        return f"{self.kind}:{self.key}:" + json.dumps(dict(self.facts), sort_keys=True)


class Refused(HTTPException):
    """A refusal with a code. It is an HTTPException so the unchanged core re-raises it and
    its error handler writes `error` and `refused` exactly as for any other refusal.

    werkzeug reads `code` as the HTTP status, so the refusal code is kept as `why`."""

    def __init__(self, code: str, reason: str, *, field: str | None = None):
        if code not in envelope.WHY:
            raise ValueError(f"unknown refusal code {code!r}")
        super().__init__(description=reason)
        self.code = envelope.WHY[code]
        self.why = code
        self.field = field


class Uncertain(Exception):
    """The command may have run. The core answers 503 with its own sentence."""


class Failed(Exception):
    """What reaches the core in place of a handler's own exception: its formatted trace,
    already withheld. The core answers 503 for it as for any other."""


WITHHELD = envelope.WITHHELD
# A value this long is withheld wherever it stands. A shorter one ("y", "ls", "AT" typed to a
# board) is withheld only as a whole token, since inside a longer word its letters are the
# word's own. A Secret this short is refused before anything runs.
FLOOR = 4


def withhold(value: Any, held: Iterable[str]) -> Any:
    """The only way out of a declared command. Every string in *value*, at any depth and
    dictionary keys included, has each *held* value replaced by WITHHELD: anywhere when it
    is FLOOR characters or longer, else wherever no letter, digit or underscore touches it
    on either side. *held* is what `held_of` gives for the request being answered.

    It replaces exact values only: a line trimmed, recased, encoded or split before it is
    echoed gets past it, and so does a refusal the core raises outside a declared entry
    point. So a handler must not echo a Line or a Secret in any form. A short value counts as
    a whole token only when the characters beside it are not word characters as Unicode
    defines them, so a short line followed by a letter-like mark such as `ª` is left."""
    held = sorted(held, key=len, reverse=True)
    if not held:
        return value
    tokens = [re.compile(rf"(?<!\w){re.escape(text)}(?!\w)") for text in held
              if len(text) < FLOOR]

    def walk(item):
        if isinstance(item, str):
            for text in held:
                if len(text) >= FLOOR:
                    item = item.replace(text, WITHHELD)
            for token in tokens:
                item = token.sub(WITHHELD, item)
            return item
        if isinstance(item, dict):
            return {walk(key): walk(entry) for key, entry in item.items()}
        if isinstance(item, (list, tuple)):
            return type(item)(walk(entry) for entry in item)
        return item

    return walk(value)


def held_of(declared: Declared, raw: Any, *, strict: bool = True) -> tuple[str, ...]:
    """The request's own Line and Secret values, read from the request as sent so that a
    request that does not parse is covered too. Under *strict* a Secret shorter than FLOOR
    is refused: as a whole token only, too much of it could still be echoed."""
    if declared.fixed or not isinstance(raw, dict):
        return ()
    held = []
    for _, wire, hint in _fields_of(declared.request):
        base, _, _ = _unwrap(hint)
        value = raw.get(wire)
        if base not in (Line, Secret) or not isinstance(value, str) or not value:
            continue
        if base is Secret and strict and len(value) < FLOOR:
            raise Refused("invalid", f"Use at least {FLOOR} characters.", field=wire)
        held.append(value)
    return tuple(held)


def secret_fields(declared: Declared) -> tuple[str, ...]:
    """The wire names of the request's own fields that hold a Secret, for the review to
    withhold. `_check_request` lets a Secret be only a direct field. A list or a record that
    held one would be named whole."""
    return tuple(wire for _, wire, hint in _fields_of(declared.request) if _holds(hint, (Secret,)))


@dataclass(frozen=True)
class Need:
    capability: str
    reason: str | None = None
    equals: bool = True


@dataclass(frozen=True)
class Declared(Generic[R, T]):
    """One command as declared. `ids` holds one id, or three when the command is graded."""
    panel: Panel
    kind: Literal["query", "action"]
    id: str
    ids: tuple[str, ...]
    classes: tuple[str, ...]
    fn: Callable[[Any, R], T | Reply[T]]
    request: type[R]
    result: type[T]
    label: str
    menu_path: tuple[str, ...]
    shortcut: str | None
    roles: tuple[str, ...]
    hosts: tuple[str, ...]
    needs: tuple[Need, ...]
    context: tuple[str, ...]
    handler: str
    output: str
    withheld: tuple[str, ...]
    load: Literal["press", "open", "edit"]
    confirmation: Literal["none", "required"]
    classify: Callable[[Any, R], Grade | tuple[set[str], set[str]]] | None
    subjects: Callable[[Any, R], Iterable[Subject]] | None
    review: Callable[[Any, R], str] | None
    module: str = ""
    # A derived menu path gains the classes and qualifiers; one given explicitly is kept.
    derived_path: bool = True
    fixed: bool = False

    def offer(self, *, grade: Grade = Grade.PLAIN, blocked: str = "", label: str | None = None,
              **fixed: Any) -> Offer:
        """Only declared fields can be offered. A Secret may be empty. A Line never travels."""
        if grade is not Grade.PLAIN and len(self.ids) == 1:
            raise ValueError(f"{self.id}: only a graded command has a {grade.value} offer")
        fields = {name: (wire, hint) for name, wire, hint in _fields_of(self.request)}
        wired = {}
        for name, value in fixed.items():
            if name not in fields:
                raise ValueError(f"{self.id}: {name} is not a request field")
            wire, hint = fields[name]
            base, _, _ = _unwrap(hint)
            empty = base is Secret and isinstance(value, str) and not isinstance(value, Line) and value == ""
            if not empty and (base in (Line, Secret) or _carries(value, (Line, Secret))):
                raise ValueError(f"{self.id}: {name} cannot be offered, it is never echoed")
            wired[wire] = _wire_in(value)
        return Offer(self.ids[list(Grade).index(grade)], wired, label, blocked, grade)

    def select(self, *, current: bool = False, **fixed: Any) -> Offer:
        """An offer drawn as a choice among its siblings. Same checks as `offer`."""
        return dataclasses.replace(self.offer(**fixed), current=current, select=True)


class Panel:
    """A group of commands drawn together on one page. The kit draws it from the description.
    With *drawn* "page" the page's own script draws it, and the kit leaves that page alone."""

    def __init__(self, page: str, name: str, title: str, *, note: str = "",
                 dock: Literal["main", "side"] = "main", drawn: Literal["kit", "page"] = "kit",
                 above: str | None = None, scope: str | None = None):
        self.page = page
        self.scope = scope
        self.name = name
        self.title = title
        self.note = note
        self.dock = dock
        self.drawn = drawn
        self.above = above
        self.commands: list[Declared] = []

    def query(self, id: str, *, label: str, menu: tuple[str, ...] = (),
              menu_path: tuple[str, ...] | None = None, load: str = "press",
              roles: tuple[str, ...] = ("operator", "viewer"), hosts: tuple[str, ...] | None = None,
              needs: tuple[Need, ...] = (), shortcut: str | None = None,
              context: tuple[str, ...] | None = None, handler: str | None = None,
              output: str | None = None, withheld: tuple[str, ...] = (),
              classify: Callable | None = None) -> Callable[[Callable], Declared]:
        """A read. Its class is READ, it is never reviewed, and import refuses the output type
        `serial-line`, which is how today's rule marks a READ that has an effect."""
        return lambda fn: self._declare(
            fn, "query", id, (READ,), label=label, menu=menu, menu_path=menu_path, load=load,
            roles=roles, hosts=hosts, needs=needs, shortcut=shortcut, context=context,
            handler=handler, output=output, withheld=withheld, confirmation="none",
            classify=classify, subjects=None, review=None, graded=False)

    def action(self, id: str, *classes: str, label: str, menu: tuple[str, ...] = (),
               menu_path: tuple[str, ...] | None = None, graded: bool = False,
               fixed: bool = False,
               roles: tuple[str, ...] = ("operator",), hosts: tuple[str, ...] | None = None,
               needs: tuple[Need, ...] = (), shortcut: str | None = None,
               context: tuple[str, ...] | None = None, handler: str | None = None,
               output: str | None = None, withheld: tuple[str, ...] = (),
               confirmation: str | None = None, classify: Callable | None = None,
               subjects: Callable | None = None, review: Callable | None = None,
               ) -> Callable[[Callable], Declared]:
        """Anything that is not a plain read. `graded=True` declares `id`, `idLab` and
        `idIllegal` from one function, and then `classify` must return a Grade.

        With fixed=True, the author guarantees that replies, refusals, reviews,
        subjects and audit text never derive their words from the request. A
        password that matches those words must not change them."""
        return lambda fn: self._declare(
            fn, "action", id, classes, label=label, menu=menu, menu_path=menu_path, load="press",
            roles=roles, hosts=hosts, needs=needs, shortcut=shortcut, context=context,
            handler=handler, output=output, withheld=withheld, confirmation=confirmation,
            classify=classify, subjects=subjects, review=review, graded=graded, fixed=fixed)

    def _declare(self, fn, kind, id, classes, *, label, menu, menu_path, load, roles, hosts,
                 needs, shortcut, context, handler, output, withheld, confirmation, classify,
                 subjects, review, graded, fixed=False) -> Declared:
        module = getattr(fn, "__module__", "?")

        def refuse(field, what):
            raise ValueError(f"{module}: {id}: {field}: {what}")

        try:
            hints = get_type_hints(fn, include_extras=True)
        except Exception as error:
            refuse("annotations", f"cannot be read ({error})")
        names = list(inspect.signature(fn).parameters)
        if len(names) != 2 or names[1] not in hints or "return" not in hints:
            refuse("signature", "declare fn(call, request: Request) -> Result")
        request, result = hints[names[1]], hints["return"]
        if get_origin(result) is Reply:
            (result,) = get_args(result)
        if not classes or not set(classes) <= CLASSES or len(set(classes)) != len(classes):
            refuse("classes", f"must be distinct names from {sorted(CLASSES)}")
        if (READ in classes or STOP in classes) and len(classes) != 1:
            refuse("classes", "READ and STOP stand alone")
        if confirmation is None:
            confirmation = "required" if REVIEWED & set(classes) else "none"
        if confirmation not in ("none", "required"):
            refuse("confirmation", "must be none or required")
        reviewed = bool(REVIEWED.intersection(classes))
        if reviewed != (confirmation == "required"):
            when = "always" if reviewed else "never"
            refuse("confirmation", f"{classes[0]} is {when} reviewed. Leave confirmation out.")
        if output is None:
            output = _kebab((_paged_row(result) or result).__name__)
        if kind == "query" and output == "serial-line":
            refuse("output", "a query cannot write a line; declare an action")
        if kind == "action" and classes == (READ,) and output != "serial-line":
            refuse("output", "a READ action is one that writes a line: output serial-line, "
                   "otherwise declare a query")
        if graded and (classify is None or TX not in classes):
            refuse("graded", "a graded command needs classify and TX among its classes")
        for need in needs:
            if not need.reason:
                refuse("needs", f"{need.capability} needs the reason shown while it is unmet")
        if fixed and _frozen(request):
            if _holds(request, (Line,)):
                refuse("fixed", "A Line is echoed by its nature. Leave fixed out.")
            if not _holds(request, (Secret,)):
                refuse("fixed", "fixed is for a command with a Secret.")
        _check_request(request, refuse, classify, top=True)
        wires = _check_result(result, refuse, self.drawn == "kit", kind == "action")
        sifts = [wire for _, wire, hint in _fields_of(request) if _unwrap(hint)[0] is Sift]
        if sifts and (kind != "query" or len(sifts) != 1 or not _sift_row(result)):
            refuse(sifts[-1], "Use one Sift on a query with exactly one direct Paged list of rows.")
        for name in withheld:
            if name not in wires:
                refuse("withheld", f"{name} is not a wire name in the result")
        path = tuple(menu_path) if menu_path is not None else (*menu, label)
        if len(path) < 2 or path[0] not in MENUS:
            refuse("menu", f"the menu path starts with one of {sorted(MENUS)}")
        if shortcut is not None and shortcut not in SHORTCUTS:
            refuse("shortcut", f"{shortcut} is not a shortcut the shell knows")
        ids = (id,) if not graded else tuple(id + grade.suffix for grade in Grade)
        declared = Declared(
            panel=self, kind=kind, id=id, ids=ids, classes=tuple(classes), fn=fn,
            request=request, result=result, label=label, menu_path=path,
            shortcut=shortcut, roles=tuple(roles), hosts=tuple(hosts or HOSTS),
            needs=tuple(needs), context=tuple(context or (self.page,)), handler=handler or id,
            output=output, withheld=tuple(withheld), load=load, confirmation=confirmation,
            classify=classify, subjects=subjects, review=review, module=module,
            derived_path=menu_path is None, fixed=fixed,
        )
        for key in ids:
            try:
                registry.validate_command(item_of(declared, key), registry.KINDS)
            except ValueError as error:
                raise ValueError(f"{module}: {key}: {error}: invalid registry field") from error
        self.commands.append(declared)
        return declared


def wire_name(python_name: str, named: Named | None) -> str:
    """`run_id` gives `runId` unless Named says otherwise."""
    if named is not None:
        return named.wire
    head, *rest = python_name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def kind_of(annotation: Any) -> str:
    """The registry kind of a request field.

    bool, Consent -> boolean        int -> integer        float -> number
    Board, FileRef, Line, Text, Key, Secret, Literal[...], an Enum -> string
    list[...] -> list               a nested dataclass -> record
    X | None -> the kind of X followed by "?"
    """
    base, _, nullable = _unwrap(annotation)
    if base is bool or base is Consent:
        kind = "boolean"
    elif base is int:
        kind = "integer"
    elif base is float:
        kind = "number"
    elif (base in (Board, FileRef, Line, Text, Key, Secret) or get_origin(base) is Literal
          or _enum(base)):
        kind = "string"
    elif get_origin(base) is list:
        kind = "list"
    elif dataclasses.is_dataclass(base):
        kind = "record"
    elif base is str:
        raise ValueError("a bare str: choose Line, Text or Key")
    else:
        raise ValueError(f"{base!r} has no registry kind")
    return kind + NULLABLE if nullable else kind


def item_of(declared: Declared, id: str) -> dict:
    """The registry item, exactly the fifteen fields the registry validates.

    menuPath   `menu_path` when given, else `menu` followed by the label and, for a reviewed
               command, " · " and its classes joined by " + ", then " · " and its qualifier,
               the form today's manifests use
    context    `[page]` unless given
    handler    the id unless given
    hosts      browser, webview, qtwebengine unless given
    confirmation  "required" when any class is in REVIEWED, unless given
    outputs    `[{"type": output, "redact": list(withheld)}]`; `output` defaults to the result
               class name in kebab-case. Nothing is derived from request field names, because
               the core withholds a result key by name at any depth.
    """
    grade = list(Grade)[declared.ids.index(id)]
    qualifiers = [grade.value] if grade is not Grade.PLAIN else []
    path = list(declared.menu_path)
    if declared.derived_path and declared.confirmation == "required":
        path[-1] = " · ".join([path[-1], " + ".join(declared.classes), *qualifiers])
    return {
        "id": id,
        "label": declared.label,
        "page": declared.panel.page,
        "menuPath": path,
        "shortcut": declared.shortcut,
        "dangerClass": list(declared.classes),
        "qualifiers": qualifiers,
        "prerequisites": [{"capability": need.capability, "equals": need.equals,
                           "reason": need.reason} for need in declared.needs],
        "roles": list(declared.roles),
        "hosts": list(declared.hosts),
        "context": list(declared.context),
        "handler": declared.handler,
        "requestSchema": {wire: kind_of(hint) for _, wire, hint in _fields_of(declared.request)},
        "confirmation": declared.confirmation,
        "outputs": [{"type": declared.output, "redact": list(declared.withheld)}],
    }


def free_text(declared: Declared) -> frozenset[str]:
    """The wire names the core must have classified: every Line, Text and Key field. A Key is
    listed under either answer to KEY_NEEDS_CLASSIFY, so the core's step always runs. A
    command with a classify of its own is classified even when this is empty."""
    return frozenset(wire for _, wire, hint in _fields_of(declared.request)
                     if _holds(hint, (Line, Text, Key)))


def lane_of(item: dict, kind: str | None = None) -> Literal["read", "act", "stop"]:
    """The server's twin of CCTickets.laneOf, held equal to it by one shared table of cases.

    stop  the id "stop-all", or every class is STOP
    read  confirmation "none", every class READ, no output of type "serial-line"
    act   everything else

    `kind` is unused while the browser's function takes one argument. If it gains the second
    one, "action" here means act, and the READ-action import check above goes.
    """
    classes = item.get("dangerClass") or []
    if item.get("id") == "stop-all" or (classes and all(name == STOP for name in classes)):
        return "stop"
    if (item.get("confirmation") == "none" and classes and all(name == READ for name in classes)
            and not any(output.get("type") == "serial-line" for output in item.get("outputs") or [])):
        return "read"
    return "act"


def parse(declared: Declared[R, T], data: dict, call: Any) -> R:
    """Build the request object. `call` carries the user and the document, which a Board and
    a FileRef need to be resolved. Each failure is Refused("invalid", ..., field=name)
    with the wire name, except a board that is not in this document, which is "missing"."""
    request = _parse_record(declared.request, data, call, "")
    for name, wire, hint in _fields_of(declared.request):
        if _unwrap(hint)[0] is Sift and (sift := getattr(request, name)) and sift.sort is not None:
            if not any(key == sift.sort for _, key, *_ in columns_of(_sift_row(declared.result))):
                raise _invalid(wire, "Choose a sortable column.")
    return request


def serialize(declared: Declared[R, T], value: T | Reply[T]) -> tuple[dict, dict]:
    """Give the result by wire names and the envelope extras (`type`, `again`, `expires`).
    A Line or Secret that reached a result is an error here, not a withheld mark."""
    extras: dict[str, Any] = {"type": declared.output}
    if isinstance(value, Reply):
        if value.again is not None:
            extras["again"] = value.again
        if value.expires is not None:
            extras["expires"] = value.expires
        value = value.value
    expected = Paged if _paged_row(declared.result) else declared.result
    if not isinstance(value, expected):
        raise TypeError(f"{declared.id} returned {type(value).__name__}, "
                        f"declared {expected.__name__}")
    return _out(value, declared.id), extras


def describe(declared: Declared, id: str) -> dict:
    """The command's entry in the description: kind, load, the request fields with their full
    types, labels, limits and choices, and the result type with every Shown. This is where
    the types the registry cannot carry travel."""
    return {
        "id": id,
        "family": declared.id,
        "kind": declared.kind,
        "load": declared.load,
        **({"fixed": True} if declared.fixed else {}),
        "request": [_field_desc(name, wire, hint)
                    for name, wire, hint in _fields_of(declared.request)],
        "result": _type_desc(declared.result, None, declared.result.__name__),
    }


def views_of(declared: Declared) -> list[str]:
    """The custom views the result asks for by `Shown(view=...)`, in order of appearance."""
    found: list[str] = []

    def walk(desc):
        view = desc["shown"].get("view")
        if view and view not in found:
            found.append(view)
        for key in ("of",):
            if isinstance(desc.get(key), dict):
                walk(desc[key])
        for field in desc.get("fields", []):
            walk(field["of"])

    walk(describe(declared, declared.id)["result"])
    return found


def legacy_callable(declared: Declared, services: Any) -> Callable[[Any], dict]:
    """Give the unchanged core what it calls today: a callable taking its Invocation, with
    `classify`, `subjects` and `review` attributes when the command has them.

    The request is parsed inside each of the four entry points, so a reviewed command is
    parsed again at confirmation by the core's own second pass, and the decision key still
    binds the raw request the person saw.
    """
    from .web_context import call_of

    def coded(leaves=True):
        def wrap(entry):
            def entered(invocation):
                held = held_of(declared, invocation.request, strict=False)
                try:
                    held_of(declared, invocation.request)
                    answer = entry(invocation, held)
                    return withhold(answer, held) if leaves else answer
                except HTTPException as error:
                    error.description = withhold(error.description, held)
                    # Only a refusal raised through here is the adapter's, so only it names
                    # its code.
                    if isinstance(error, Refused):
                        envelope.attach(withhold({"code": error.why, "field": error.field}, held))
                    raise
                except Exception as error:
                    trace = (failure_text.where(error) if declared.fixed
                             else "".join(traceback.format_exception(error)))
                    # The handler's own error may hold the request's text, so it is not
                    # chained where a traceback printer would show it; only where it failed is.
                    raise failure_text.carrying(Failed(withhold(trace, held)), error) from None
            return entered
        return wrap

    @coded()
    def run(invocation, held):
        call = call_of(invocation, services, held)
        request = parse(declared, invocation.request, call)
        # The core grades only ids in the catalogue's free-text set. A graded command checks
        # its own grade again, so it is safe whether or not its id is there.
        if len(declared.ids) > 1:
            grade = declared.classify(call, request)
            if not isinstance(grade, Grade) or (
                    {grade.value} - {""} != set(invocation.command["qualifiers"])):
                raise Refused("regraded", "The request reads at another grade than the "
                              "command that was pressed. Choose the matching command.")
        result, extras = serialize(declared, declared.fn(call, request))
        envelope.attach(withhold(extras, held))
        return result

    # The classes go only to the core's own comparison, never out.
    @coded(leaves=False)
    def classify(invocation, held):
        call = call_of(invocation, services, held)
        if declared.classify is None:
            return set(invocation.command["dangerClass"]), set(invocation.command["qualifiers"])
        graded = declared.classify(call, parse(declared, invocation.request, call))
        return _as_classes(declared, graded, invocation.command)

    @coded()
    def subjects(invocation, held):
        call = call_of(invocation, services, held)
        request = parse(declared, invocation.request, call)
        return tuple(subject.encode() for subject in declared.subjects(call, request))

    @coded()
    def review(invocation, held):
        call = call_of(invocation, services, held)
        return declared.review(call, parse(declared, invocation.request, call))

    if free_text(declared) or declared.classify is not None:
        run.classify = classify
    if declared.subjects:
        run.subjects = subjects
    if declared.review:
        run.review = review
    run.secret_fields = secret_fields(declared)
    run.withhold = lambda value, invocation: withhold(
        value, held_of(declared, invocation.request, strict=False))
    return run


def _as_classes(declared: Declared, graded: Any, command: dict) -> tuple[set[str], set[str]]:
    """A Grade becomes the pair the core checks against the pressed id's own classes, so a
    line that reads as lab-only sent under the plain id is refused by the core as today. The
    reply then names the cause, `regraded`."""
    if not isinstance(graded, Grade):
        classes, qualifiers = graded
        return set(classes), set(qualifiers)
    qualifiers = {graded.value} if graded is not Grade.PLAIN else set()
    if qualifiers != set(command["qualifiers"]):
        envelope.attach({"code": "regraded"})
    return set(declared.classes), qualifiers


def collect(module: Any) -> tuple[Declared, ...]:
    """Every command of every Panel bound to a name in *module*. No global list is kept, so
    importing a module twice or in a test cannot leave a command behind."""
    panels = []
    for value in vars(module).values():
        if isinstance(value, Panel) and value not in panels:
            panels.append(value)
    found = tuple(declared for panel in panels for declared in panel.commands)
    seen: dict[str, set] = {"id": set(), "menu": set(), "shortcut": set()}
    for declared in found:
        for id in declared.ids:
            item = item_of(declared, id)
            path = tuple(" ".join(part.lower().split()) for part in item["menuPath"])
            for field, key in (("id", id), ("menu", path), ("shortcut", item["shortcut"])):
                if key is None:
                    continue
                if key in seen[field]:
                    raise ValueError(f"{module.__name__}: {id}: {field}: used twice")
                seen[field].add(key)
    return found


def _kebab(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()


def _unwrap(annotation: Any) -> tuple[Any, tuple, bool]:
    """The bare type, the Annotated metadata around it and whether None is allowed."""
    metas: tuple = ()
    nullable = False
    for _ in range(3):
        if get_origin(annotation) is Annotated:
            annotation, *more = get_args(annotation)
            metas += tuple(more)
        elif get_origin(annotation) in (Union, types.UnionType):
            args = [arg for arg in get_args(annotation) if arg is not type(None)]
            if len(args) != 1:
                raise ValueError(f"{annotation!r}: only X | None is a union a field may use")
            nullable = True
            (annotation,) = args
    return annotation, metas, nullable


def _enum(base: Any) -> bool:
    return isinstance(base, type) and issubclass(base, Enum)


def _choices(base: Any) -> list[str]:
    """The values a Literal or an Enum field may take, in declared order."""
    return [member.value for member in base] if _enum(base) else list(get_args(base))


def _meta(metas: tuple, kind: type) -> Any:
    return next((meta for meta in metas if isinstance(meta, kind)), None)


def _fields_of(cls: type) -> list[tuple[str, str, Any]]:
    hints = get_type_hints(cls, include_extras=True)
    found = []
    for field in dataclasses.fields(cls):
        hint = hints[field.name]
        found.append((field.name, wire_name(field.name, _meta(_unwrap(hint)[1], Named)), hint))
    return found


def _paged_row(result: Any) -> Any:
    return get_args(result)[0] if get_origin(result) is Paged else None


def _holds(hint: Any, kinds: tuple) -> bool:
    """Whether a field of this type can carry one of *kinds*, at any depth."""
    base, _, _ = _unwrap(hint)
    if base in kinds:
        return True
    if get_origin(base) is list:
        return _holds(get_args(base)[0], kinds)
    if dataclasses.is_dataclass(base) and isinstance(base, type):
        return any(_holds(sub, kinds) for _, _, sub in _fields_of(base))
    return False


def _carries(value: Any, kinds: tuple) -> bool:
    if isinstance(value, kinds):
        return True
    if isinstance(value, (list, tuple)):
        return any(_carries(item, kinds) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return any(_carries(getattr(value, field.name), kinds)
                   for field in dataclasses.fields(value))
    return False


def _frozen(cls: Any) -> bool:
    return (isinstance(cls, type) and dataclasses.is_dataclass(cls)
            and cls.__dataclass_params__.frozen)


def _check_words(hint, field, refuse):
    base, metas, _ = _unwrap(hint)
    mark = _meta(metas, Words)
    if mark:
        if not (_enum(base) or get_origin(base) is Literal):
            refuse(field, "Only a closed list of values can have words.")
        for value, word in mark.of.items():
            if value not in _choices(base):
                refuse(field, f"{value} is not one of its values.")
            if not isinstance(word, str) or not word.strip():
                refuse(field, f"{value} needs a word.")


def _choice_desc(base, metas):
    mark = _meta(metas, Words)
    return {"choices": _choices(base), **({"words": dict(mark.of)} if mark else {})}


def _check_request(cls, refuse, classify, *, top, where=""):
    if not _frozen(cls):
        refuse(where or "request", "a request class is a frozen dataclass")
    fields = _fields_of(cls)
    wires = [wire for _, wire, _ in fields]
    for wire in wires:
        if wires.count(wire) > 1:
            refuse(where + wire, "two fields share this wire name")
    has_board = any(_holds(hint, (Board,)) for _, _, hint in fields)
    defaults = {field.name: field.default for field in dataclasses.fields(cls)}
    for name, wire, hint in fields:
        field = where + wire
        if _holds(hint, (Once,)):
            refuse(field, _ONCE_LOCATION)
        try:
            kind_of(hint)
            base, metas, nullable = _unwrap(hint)
        except ValueError as error:
            refuse(field, str(error))
        _check_words(hint, field, refuse)
        shown = _meta(metas, Shown)
        if shown and shown.hidden and not nullable and base is not Key:
            refuse(field, "Only a Key or a nullable field can be hidden.")
        if _holds(hint, (Sift,)):
            if not top or base is not Sift or not nullable:
                refuse(field, "Use Sift | None directly on the request.")
            continue
        # The core scrubs a failure's trace of the request's top-level strings only.
        if base not in (Line, Secret) and _holds(hint, (Line, Secret)):
            refuse(field, "a Line or Secret is only a direct field of the request")
        # Withholding by value needs every Line and Secret present as text.
        if base in (Line, Secret) and (nullable or defaults[name] is None):
            refuse(field, "a Line or Secret is never optional")
        element = get_args(base)[0] if get_origin(base) is list else base
        if get_origin(base) is list:
            _check_words(element, field, refuse)
        element, element_metas, _ = _unwrap(element)
        if element is str:
            refuse(field, "a bare str: choose Line, Text or Key")
        if get_origin(base) is list and get_origin(element) is list:
            refuse(field, "a list of lists has no description")
        if element is Line and (not (has_board and top) or classify is None):
            refuse(field, "a Line needs a Board in the same request and a classify")
        if element is Text and classify is None:
            refuse(field, "a Text needs a classify")
        if element is Key:
            if not isinstance(_meta(metas + element_metas, re.Pattern), re.Pattern):
                refuse(field, "a Key needs a compiled pattern in its annotation")
            if KEY_NEEDS_CLASSIFY and classify is None:
                refuse(field, "a Key needs a classify")
        if dataclasses.is_dataclass(element) and element not in (Board, FileRef):
            _check_request(element, refuse, classify, top=False, where=field + ".")


def _sift_row(result):
    if get_origin(result) is Paged:
        rows = [_paged_row(result)]
    elif _frozen(result):
        rows = [_paged_row(_unwrap(hint)[0]) for _, _, hint in _fields_of(result)
                if _paged_row(_unwrap(hint)[0])]
    else:
        return None
    if len(rows) == 1 and _frozen(rows[0]) and rows[0] not in (Offer, Run):
        return rows[0]
    return None


def columns_of(row):
    for name, wire, hint in _fields_of(row):
        base, metas, _ = _unwrap(hint)
        shown = _meta(metas, Shown) or Shown()
        if wire != "id" and not shown.hidden and base not in (Offer, Run):
            choices = _choices(base) if _enum(base) or get_origin(base) is Literal else None
            if get_origin(base) is list:
                _, metas, _ = _unwrap(get_args(base)[0])
            mark = _meta(metas, Words)
            yield name, wire, shown, choices, mark.of if mark else None


def _check_row(row, where, refuse):
    fields = _fields_of(row)
    identity = next((hint for _, wire, hint in fields if wire == "id"), None)
    kind, _, nullable = _unwrap(identity)
    keyed = kind is str and not nullable
    for _, wire, hint in fields:
        base, metas, _ = _unwrap(hint)
        path = f"{where}.{wire}" if where else wire
        if base in (Offer, Run):
            if not keyed:
                refuse(path, "A row with a press needs id: str.")
            continue
        shown = _meta(metas, Shown)
        if get_origin(base) in (list, Paged):
            base = _unwrap(get_args(base)[0])[0]
        if dataclasses.is_dataclass(base) and not (shown and shown.view):
            refuse(path, "Give its facts as columns, or a view.")


def _check_result(result, refuse, kit, action) -> set[str]:
    """Every wire name in the result, at any depth."""
    wires: set[str] = set()
    seen: set = set()

    def walk(tp, where, direct=False):
        _check_words(tp, where or "result", refuse)
        base, _, _ = _unwrap(tp)
        if base is Once:
            if not (action and direct):
                refuse(where or "result", _ONCE_LOCATION)
            return
        if get_origin(base) in (list, Paged):
            row = _unwrap(get_args(base)[0])[0]
            if kit and _frozen(row) and row not in (Offer, Run):
                _check_row(row, where, refuse)
            walk(get_args(base)[0], where)
            return
        if base is Sift:
            refuse(where or "result", "Use Sift only on a request.")
        if base in (Line, Secret):
            refuse(where or "result", "a Line or Secret is never echoed in a result")
        if base in (Offer, Run, str, int, float, bool) or get_origin(base) is Literal or _enum(base):
            return
        if not _frozen(base):
            refuse(where or "result", f"{base!r}: a result is made of frozen dataclasses, "
                   "lists, scalars, offers and runs")
        if base in seen:
            return
        seen.add(base)
        names = [wire for _, wire, _ in _fields_of(base)]
        for name, wire, hint in _fields_of(base):
            path = f"{where}.{wire}" if where else wire
            if names.count(wire) > 1:
                refuse(path, "two fields share this wire name")
            wires.add(wire)
            walk(hint, path, direct=base is result)

    if get_origin(result) is Paged:
        wires.update({"rows", "total", "next", "all"})
    walk(result, "")
    return wires


def _invalid(path: str, reason: str) -> Refused:
    return Refused("invalid", reason, field=path)


def _parse_record(cls, data, call, where):
    if not isinstance(data, dict):
        raise _invalid(where.rstrip(".") or "request", "Send the fields as a record.")
    fields = _fields_of(cls)
    expected = {wire for _, wire, _ in fields}
    if data.keys() != expected:
        odd = sorted(data.keys() ^ expected)
        raise _invalid(where + odd[0], "Send exactly the declared fields.")
    return cls(**{name: _parse_value(hint, data[wire], call, where + wire)
                  for name, wire, hint in fields})


def _parse_value(hint, value, call, path):
    base, metas, nullable = _unwrap(hint)
    limit = _meta(metas, Limit)
    if value is None:
        if nullable:
            return None
        raise _invalid(path, "Give a value.")
    if base is Sift:
        if (not isinstance(value, dict) or value.keys() != {"sort", "down", "find"}
                or not isinstance(value["sort"], (str, type(None))) or type(value["down"]) is not bool
                or not isinstance(value["find"], str)):
            raise _invalid(path, "Send a column, direction and filter.")
        if len(value["find"]) > 200:
            raise _invalid(path, "Use at most 200 characters.")
        return Sift(**value)
    if base is Consent:
        if value is not True:
            raise _invalid(path, "Tick the box to confirm this send.")
        return True
    if base is bool:
        if type(value) is not bool:
            raise _invalid(path, "Choose yes or no.")
        return value
    if base is int:
        if type(value) is not int or abs(value) > MAX_INTEGER:
            raise _invalid(path, "Enter a whole number.")
        return _bounded(value, value, limit, path)
    if base is float:
        if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > MAX_INTEGER:
            raise _invalid(path, "Enter a number.")
        return _bounded(float(value), value, limit, path)
    if get_origin(base) is Literal or _enum(base):
        choices = _choices(base)
        if not isinstance(value, str) or value not in choices:
            raise _invalid(path, "Choose one of " + ", ".join(choices) + ".")
        return base(value) if _enum(base) else value
    if base is Board:
        if not isinstance(value, str):
            raise _invalid(path, "Choose a connected board.")
        board = next((board for board in call.boards if board.port == value), None)
        if board is None:
            raise Refused("missing", "Choose a connected board.", field=path)
        return board
    if base is FileRef:
        if not isinstance(value, str) or not value:
            raise _invalid(path, FILE_GONE)
        try:
            return call.services.staged(call.user, call.document_id, value,
                                        command=call.command["id"], field=path, revision=call.revision)
        except Refused as refusal:
            raise Refused(refusal.why, refusal.description, field=path) from refusal
    if base in (Line, Text, Key, Secret):
        if not isinstance(value, str):
            raise _invalid(path, "Enter text.")
        if base is Secret and not value and (limit is None or limit.low != 0):
            raise _invalid(path, "Enter a password.")
        if base is Line and any(ord(char) < 32 or char == "\x7f" for char in value):
            raise _invalid(path, "A line holds no line break or control character.")
        if base is Key:
            pattern = _meta(metas, re.Pattern)
            if not pattern.fullmatch(value):
                raise _invalid(path, "This key was not made by the app.")
        return base(_bounded(value, len(value), limit, path))
    if get_origin(base) is list:
        if not isinstance(value, list):
            raise _invalid(path, "Send a list.")
        _bounded(value, len(value), limit, path)
        (element,) = get_args(base)
        if _unwrap(element)[0] is FileRef:
            if (not 1 <= len(value) <= 100 or not all(isinstance(v, str) for v in value)
                    or len(set(value)) != len(value)):
                raise _invalid(path, "Choose between 1 and 100 distinct files.")
            files = [_parse_value(element, item, call, path) for item in value]
            if limit and limit.total_bytes and sum(f.size for f in files) > limit.total_bytes:
                raise _invalid(path, "Choose a smaller group and save it separately.")
            return files
        return [_parse_value(element, item, call, f"{path}.{index}")
                for index, item in enumerate(value)]
    if dataclasses.is_dataclass(base):
        return _parse_record(base, value, call, path + ".")
    raise _invalid(path, "This field cannot be read.")


def _bounded(value, measure, limit, path):
    if limit is None:
        return value
    if ((limit.low is not None and measure < limit.low)
            or (limit.high is not None and measure > limit.high)
            or (limit.above is not None and measure <= limit.above)):
        low = limit.low if limit.low is not None else limit.above
        if low is not None and limit.high is not None:
            words = f"between {low:g} and {limit.high:g}"
        elif low is not None:
            words = f"{'above' if limit.above is not None else 'at least'} {low:g}"
        else:
            words = f"at most {limit.high:g}"
        raise _invalid(path, f"Keep this {words}.")
    return value


def _wire_in(value: Any) -> Any:
    """A request value as the browser would send it, for an offer's fixed fields."""
    if isinstance(value, Board):
        return value.port
    if isinstance(value, FileRef):
        return value.key
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_wire_in(item) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {wire: _wire_in(getattr(value, name)) for name, wire, _ in _fields_of(type(value))}
    return value


def _out(value: Any, id: str) -> Any:
    if isinstance(value, (Line, Secret)):
        raise TypeError(f"{id}: a {type(value).__name__} reached the result")
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Offer):
        return {"$offer": value.command, "label": value.label, "fixed": value.fixed,
                "blocked": value.blocked, "grade": value.grade.value, "select": value.select,
                "current": value.current}
    if isinstance(value, Run):
        return {"$run": value.id, "state": value.state, "stop": _out(value.stop, id),
                "follow": _out(value.follow, id), "how": value.how}
    if isinstance(value, Paged):
        return {"rows": [_out(row, id) for row in value.rows], "total": value.total,
                "next": _out(value.next, id), **({"all": value.all} if value.all is not None else {})}
    if isinstance(value, (list, tuple)):
        return [_out(item, id) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {wire: _out(getattr(value, name), id) for name, wire, _ in _fields_of(type(value))}
    raise TypeError(f"{id}: {type(value).__name__} has no place in a declared result")


def _words(name: str) -> str:
    text = re.sub(r"(?<!^)(?=[A-Z])", " ", name).replace("_", " ").strip().lower()
    return text[:1].upper() + text[1:]


def _shown(metas: tuple, label: str) -> dict:
    shown = _meta(metas, Shown) or Shown()
    desc: dict[str, Any] = {"label": label if shown.label is None else shown.label}
    for key in ("unit", "low", "high", "width", "empty", "view"):
        if getattr(shown, key) is not None:
            desc[key] = getattr(shown, key)
    if shown.tone:
        desc["tone"] = shown.tone
    if shown.hidden:
        desc["hidden"] = True
    return desc


FIELD_TYPES = {Sift: "sift", Board: "board", FileRef: "file", Line: "line", Text: "text", Key: "key",
               Secret: "secret", Consent: "consent", bool: "boolean", int: "integer",
               float: "number"}
MISSING = {"board": "Choose a board.", "file": "Choose a file.", "consent": "Tick to confirm.",
           "choice": "Choose one.", "key": "Choose one from a result.",
           "boolean": "Choose yes or no."}


def _field_desc(name: str, wire: str, hint: Any) -> dict:
    base, metas, nullable = _unwrap(hint)
    shown = _meta(metas, Shown)
    label = shown.label if shown and shown.label else _words(name)
    desc: dict[str, Any] = {"name": wire, "label": label}
    if shown and shown.hidden:
        desc["hidden"] = True
    if shown and shown.unit:
        desc["unit"] = shown.unit
    if get_origin(base) is Literal or _enum(base):
        desc["type"] = "choice"
        desc.update(_choice_desc(base, metas))
    elif get_origin(base) is list:
        desc["type"] = "list"
        desc["of"] = _field_desc(name, wire, get_args(base)[0])
    elif base in FIELD_TYPES:
        desc["type"] = FIELD_TYPES[base]
    else:
        desc["type"] = "record"
        desc["of"] = [_field_desc(*field) for field in _fields_of(base)]
    limit = _meta(metas, Limit)
    if limit is not None:
        low = limit.low if limit.low is not None else limit.above
        if low is not None:
            desc["low"] = low
        if limit.high is not None:
            desc["high"] = limit.high
        if limit.total_bytes:
            desc["totalBytes"] = limit.total_bytes
    desc["nullable"] = nullable
    desc["missing"] = MISSING.get(desc["type"], f"Enter {label[:1].lower() + label[1:]}.")
    return desc


SCALAR_TYPES = {Once: "once", str: "string", bool: "boolean", int: "integer", float: "number"}


def _type_desc(tp: Any, metas: tuple | None, label: str) -> dict:
    base, more, _ = _unwrap(tp)
    metas = (metas or ()) + more
    shown = _shown(metas, label)
    if get_origin(base) is Paged:
        return {"type": "paged", "of": _type_desc(get_args(base)[0], None, label), "shown": shown}
    if get_origin(base) is list:
        return {"type": "list", "of": _type_desc(get_args(base)[0], None, label), "shown": shown}
    if base is Offer:
        return {"type": "offer", "shown": shown}
    if base is Run:
        return {"type": "run", "shown": shown}
    if base in SCALAR_TYPES:
        return {"type": SCALAR_TYPES[base], "shown": shown}
    if get_origin(base) is Literal or _enum(base):
        return {"type": "string", **_choice_desc(base, metas), "shown": shown}
    return {"type": "record", "name": base.__name__,
            "fields": [{"name": wire, "of": _type_desc(hint, None, _words(name))}
                       for name, wire, hint in _fields_of(base)],
            "shown": shown}
