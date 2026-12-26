"""Access recorded for each web address and what the registered handlers show."""

from dataclasses import dataclass, fields
from inspect import getclosurevars, isfunction, unwrap
from pathlib import Path

_AUTH = "create_app.<locals>.requires_auth.<locals>.decorated"
_CSRF = "create_app.<locals>.requires_csrf.<locals>.decorated"
_HEADER = "create_app.<locals>.requires_csrf_header.<locals>.decorated"
_UPLOAD_TIMEOUT = "_waits_for_no_piece_without_end.<locals>.limited"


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
        code = getattr(view, "__code__", None)
        yield code.co_qualname if code else type(view).__qualname__
        view = getattr(view, "__wrapped__", None)


def seen(app, sockets) -> tuple[Seen, ...]:
    rows = []
    for rule in app.url_map.iter_rules():
        view = app.view_functions.get(rule.endpoint)
        if view is None:
            methods = sorted(rule.methods - {"HEAD", "OPTIONS"}) or sorted(rule.methods)
            raise AssertionError(f"{', '.join(methods)} {rule.rule} has no view for {rule.endpoint}")
        layers = tuple(_layers(view))
        # The upload sets the socket timeout before sign-in can read any bytes.
        if (rule.rule == "/api/firmware-files" and rule.endpoint == "api_firmware_file_take"
                and layers[0] == _UPLOAD_TIMEOUT):
            layers = layers[1:]
        who = "signed in" if layers and layers[0] == _AUTH else "public"
        token = ""
        if _HEADER in layers:
            token = "header"
        elif _CSRF in layers:
            token = "header or body"
        elif rule.endpoint == "api_map_trail_save" and isfunction(unwrap(view)):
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
    for namespace in sockets.server.namespace_handlers:
        rows.append(Seen("event", f"{namespace}:*", "", "", ""))
    return tuple(rows)
