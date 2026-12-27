"""Access recorded for each web address and what the registered handlers show."""

from dataclasses import dataclass, fields
from pathlib import Path

from src.ui.web.door import Ends, Farewell, Handshake, Public, SignedIn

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


def seen(app, sockets) -> tuple[Seen, ...]:
    rows = [Seen(method, row.rule, row.endpoint, WHO[type(row.access)], row.token)
            for row in app.access() for method in row.methods]
    for name, access in sockets.declared.items():
        rows.append(Seen("event", name, "", EVENT[type(access)], ""))
    return tuple(rows)
