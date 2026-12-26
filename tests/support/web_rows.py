"""Access recorded for each web address and what the registered handlers show."""

from dataclasses import dataclass, fields
from inspect import getclosurevars, unwrap
from pathlib import Path

_AUTH = "create_app.<locals>.requires_auth.<locals>.decorated"
_CSRF = "create_app.<locals>.requires_csrf.<locals>.decorated"
_HEADER = "create_app.<locals>.requires_csrf_header.<locals>.decorated"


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


def _layers(view):
    while view is not None:
        yield view.__code__.co_qualname
        view = getattr(view, "__wrapped__", None)


def seen(app, sockets) -> tuple[Seen, ...]:
    rows = []
    for rule in app.url_map.iter_rules():
        view = app.view_functions[rule.endpoint]
        layers = set(_layers(view))
        who = "signed in" if _AUTH in layers else "public"
        token = ""
        if _HEADER in layers:
            token = "header"
        elif _CSRF in layers:
            token = "header or body"
        elif rule.endpoint == "api_map_trail_save":
            # The local check runs in the view before it calls the decorated save.
            save = getclosurevars(unwrap(view)).nonlocals.get("save_with_csrf")
            if _CSRF in _layers(save):
                token = "header or body, after the place"
        methods = set(rule.methods)
        if "GET" in methods:
            methods.discard("HEAD")
        if rule.provide_automatic_options:
            methods.discard("OPTIONS")
        for method in sorted(methods):
            rows.append(Seen(method, rule.rule, rule.endpoint, who, token))
    for namespace, handlers in sockets.server.handlers.items():
        for name in handlers:
            event = name if namespace == "/" else f"{namespace}:{name}"
            rows.append(Seen("event", event, "", "", ""))
    return tuple(rows)
