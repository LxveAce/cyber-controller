"""Access recorded for each web address and what the registered handlers show."""

from dataclasses import dataclass, fields
from pathlib import Path

from src.ui.web.door import (
    EVENTS_GO_ON,
    OLD_PAGES,
    Answers,
    Ends,
    Farewell,
    Handshake,
    Public,
    Shows,
    SignedIn,
)

WHO = {
    SignedIn: "signed in",
    Public: "public",
    type(None): "undeclared",
}
EVENT = {
    SignedIn: "session, and a socket the handshake took",
    Ends: "a socket the handshake took",
    Handshake: "handshake",
    Farewell: "nobody asked",
}


@dataclass(frozen=True)
class Seen:
    methods: str
    rule: str
    endpoint: str
    who: str
    token: str
    locked_gate: str


@dataclass(frozen=True)
class Row(Seen):
    place: str
    gate: str
    limiter: str
    admission: str
    while_closing: str
    there: str


def recorded(path: Path) -> tuple[Row, ...]:
    header = [field.name.replace("_", " ") for field in fields(Row)]
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].split("\t") != header:
        raise ValueError(f"{path}: expected columns {header}")
    rows = []
    keys = set()
    previous = (0, "", "")
    for number, line in enumerate(lines[1:], 2):
        cells = line.split("\t")
        if len(cells) != len(header):
            raise ValueError(f"{path}:{number}: expected {len(header)} cells, got {len(cells)} in {line!r}")
        row = Row(*cells)
        key = row.methods, row.rule
        if key in keys:
            raise ValueError(f"{path}:{number}: duplicate {row.methods} {row.rule}")
        keys.add(key)
        order = (0, row.rule, row.methods)
        if row.methods == "event":
            order = (2, "", "")
        elif row.endpoint == "static":
            order = (1, "", "")
        if order < previous:
            raise ValueError(f"{path}:{number}: out of order {row.methods} {row.rule}")
        previous = order
        rows.append(row)
    return tuple(rows)


def while_shut(app, endpoint: str, method: str) -> str:
    """What the door does with a signed-in request while the access gate is locked."""
    match app.while_shut(endpoint):
        case Public():
            return ""
        case Ends(what):
            return f"goes on: ends {what}"
        case Answers(how):
            return f"its own: {how}"
        case Shows(why):
            return f"shows: {why}"
    if endpoint.startswith("workspace."):
        return "by role"
    if endpoint in OLD_PAGES:
        return "page"
    return "hidden" if method in {"GET", "HEAD", "OPTIONS"} else "refused"


def _event_while_shut(name, access) -> str:
    if not isinstance(access, SignedIn):
        return "goes on"
    return f"goes on: {EVENTS_GO_ON[name]}" if name in EVENTS_GO_ON else "refused"


def seen(app, sockets) -> tuple[Seen, ...]:
    rows = [Seen(method, row.rule, row.endpoint, WHO[type(row.access)], row.token,
                 while_shut(app, row.endpoint, method))
            for row in app.access() for method in row.methods]
    for name, access in sockets.declared.items():
        rows.append(Seen("event", name, "", EVENT[type(access)], "", _event_while_shut(name, access)))
    return tuple(rows)
