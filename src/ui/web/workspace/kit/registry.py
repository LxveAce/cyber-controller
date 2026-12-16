"""Versioned, read-only command manifests for the workspace."""

import hashlib
import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from flask import jsonify

VERSION = 1
MENUS = {"File", "Edit", "View", "Go", "Run", "Statistics", "Tools", "Help"}
HOSTS = {"browser", "webview", "qtwebengine"}
CLASSES = {"READ", "TX", "WRITES", "ERASES", "SHARES", "ADMIN", "STOP"}
SHORTCUTS = {
    "F5", "Shift+F5", "Ctrl+Enter", "Ctrl+K", "Ctrl+C", "Ctrl+G", "Ctrl+F",
    "Ctrl+PageUp", "Ctrl+PageDown", "Ctrl+Shift+F12", "F10", "Shift+F10", "/",
}
FIELDS = {
    "id", "label", "page", "menuPath", "shortcut", "dangerClass", "qualifiers",
    "prerequisites", "roles", "hosts", "context", "handler", "requestSchema",
    "confirmation", "outputs",
}
IDENTIFIER = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]*")
MAX_INTEGER = 2**53 - 1
TYPES = {
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: type(v) is int and abs(v) <= MAX_INTEGER,
    "number": lambda v: type(v) in (int, float) and abs(v) <= MAX_INTEGER and math.isfinite(v),
}


@dataclass(frozen=True)
class Access:
    """Current role, host and capability evidence supplied by the authenticated host."""

    role: str
    host: str
    capabilities: dict[str, bool]


def _require(condition, field):
    if not condition:
        raise ValueError(field)


def _unique_keys(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate manifest field")
    return result


def load_manifests(approved: set[str]):
    """Load only the workspace-relative bundles selected by the shell at startup."""
    root = Path(__file__).resolve().parents[1]
    found = {}
    for pattern in ("kit/*.json", "pages/*/*.json"):
        for path in root.glob(pattern):
            name = path.relative_to(root).as_posix()
            if name in approved:
                _require(path.resolve() == path, "manifest location")
                found[name] = path
    _require(found.keys() == approved, "unknown manifest")
    return [
        json.loads(found[name].read_text("utf-8"), object_pairs_hook=_unique_keys)
        for name in sorted(found)
    ]


def _text(value):
    return isinstance(value, str) and value and value == value.strip() and value.isprintable()


def _identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value)


def _names(values, field, allowed=None, *, empty=False):
    _require(isinstance(values, list) and (values or empty), field)
    _require(all(_identifier(v) for v in values), field)
    _require(len(set(values)) == len(values), field)
    if allowed is not None:
        _require(set(values) <= allowed, field)


def _validate(item, *, pages, handlers, roles, contexts, capabilities):
    _require(isinstance(item, dict) and item.keys() == FIELDS, "command fields")
    _require(_identifier(item["id"]), "id")
    _require(_text(item["label"]), "label")
    for key, allowed in (("page", pages), ("handler", handlers)):
        _require(_identifier(item[key]) and item[key] in allowed, key)
    _names(item["roles"], "roles", roles)
    _names(item["hosts"], "hosts", HOSTS)
    _names(item["context"], "context", contexts | {"global"})

    risk = item["dangerClass"]
    _names(risk, "dangerClass", CLASSES)
    _names(item["qualifiers"], "qualifiers", {"lab-only", "illegal-tx"}, empty=True)
    standalone = "READ" in risk or "STOP" in risk
    if standalone:
        _require(len(risk) == 1 and not item["qualifiers"], "dangerClass")
    _require(item["confirmation"] == ("none" if standalone else "required"), "confirmation")

    path = item["menuPath"]
    _require(isinstance(path, list) and len(path) >= 2 and all(map(_text, path)), "menuPath")
    _require(path[0] in MENUS, "menuPath")
    chord = item["shortcut"]
    if chord is not None:
        _require(isinstance(chord, str) and chord in SHORTCUTS, "shortcut")
        if chord == "Ctrl+Shift+F12":
            _require(risk == ["STOP"] and path[0] == "Run" and item["context"] == ["global"]
                     and item["prerequisites"] == [], "shortcut")

    _require(isinstance(item["prerequisites"], list), "prerequisites")
    seen = set()
    for rule in item["prerequisites"]:
        _require(isinstance(rule, dict) and rule.keys() == {"capability", "equals", "reason"},
                 "prerequisites")
        name = rule["capability"]
        _require(_identifier(name) and name in capabilities and name not in seen, "capability")
        _require(type(rule["equals"]) is bool and _text(rule["reason"]), "prerequisites")
        seen.add(name)

    schema = item["requestSchema"]
    _require(isinstance(schema, dict), "requestSchema")
    for name, kind in schema.items():
        _require(_identifier(name) and isinstance(kind, str) and kind in TYPES, "requestSchema")
    _require(isinstance(item["outputs"], list), "outputs")
    for out in item["outputs"]:
        _require(isinstance(out, dict) and out.keys() == {"type", "redact"}, "outputs")
        _require(_identifier(out["type"]), "outputs")
        _names(out["redact"], "redact", empty=True)


class Registry:
    """Build once from approved manifest bundles and the shell's registered names."""

    def __init__(self, manifests, *, pages, handlers, roles, contexts, capabilities):
        self._commands = {}
        paths = set()
        shortcuts = {}
        for bundle in manifests:
            _require(isinstance(bundle, dict) and bundle.keys() == {"version", "commands"},
                     "manifest")
            _require(type(bundle["version"]) is int and bundle["version"] == VERSION, "version")
            _require(isinstance(bundle["commands"], list), "commands")
            for item in deepcopy(bundle["commands"]):
                _validate(item, pages=pages, handlers=handlers, roles=roles, contexts=contexts,
                          capabilities=capabilities)
                _require(item["id"] not in self._commands, "duplicate id")
                path = tuple(" ".join(part.lower().split()) for part in item["menuPath"])
                _require(path not in paths, "duplicate menuPath")
                paths.add(path)
                if item["shortcut"]:
                    used = shortcuts.setdefault(item["shortcut"], set())
                    focus = set(item["context"])
                    if used and ("global" in used | focus or used & focus):
                        raise ValueError("duplicate shortcut")
                    used.update(focus)
                self._commands[item["id"]] = item
        self._commands = dict(sorted(self._commands.items()))

    def _view(self, access: Access):
        commands = []
        disabled = {}
        for item in self._commands.values():
            if access.role not in item["roles"] or access.host not in item["hosts"]:
                continue
            commands.append(item)
            for rule in item["prerequisites"]:
                if access.capabilities.get(rule["capability"]) is not rule["equals"]:
                    disabled[item["id"]] = rule["reason"]
                    break
        view = {"version": VERSION, "commands": commands, "disabled": disabled}
        content = json.dumps([access.role, access.host, view], sort_keys=True).encode()
        view["revision"] = hashlib.sha256(content).hexdigest()
        return view

    def snapshot(self, access: Access):
        return deepcopy(self._view(access))

    def resolve(self, event, *, access: Access, context, document_id, revision):
        """Return a fresh descriptor for review. Consent and execution belong to the handler."""
        keys = {"id", "registryRevision", "documentId", "revision", "request"}
        _require(isinstance(event, dict) and event.keys() == keys, "event")
        _require(_text(document_id) and event["documentId"] == document_id, "stale document")
        _require(TYPES["integer"](event["revision"]) and event["revision"] == revision,
                 "stale revision")
        view = self._view(access)
        _require(view["revision"] == event["registryRevision"], "stale registry")
        item = next((c for c in view["commands"] if c["id"] == event["id"]), None)
        _require(item and item["id"] not in view["disabled"], "unavailable command")
        _require("global" in item["context"] or context in item["context"], "context")
        data = event["request"]
        schema = item["requestSchema"]
        _require(isinstance(data, dict) and data.keys() == schema.keys(), "request")
        _require(all(TYPES[kind](data[key]) for key, kind in schema.items()), "request")
        return deepcopy(item)


def register(app, *, requires_auth, registry: Registry, access):
    @app.route("/api/work/commands", methods=["GET"])
    @requires_auth
    def work_commands():
        response = jsonify(registry.snapshot(access()))
        response.cache_control.no_store = True
        return response
