"""Versioned, read-only command manifests for the workspace."""

import hashlib
import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from flask import jsonify

VERSION = 1
MENUS = {"File", "Edit", "View", "Go", "Run", "Statistics", "Tools", "Help"}
HOSTS = {"browser", "webview", "qtwebengine"}
CLOSE_COMMANDS = {"window.quit", "window.end"}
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
# Only a declared command may use these. A trailing "?" also accepts null, so an absent
# optional value still arrives under its key.
KINDS = {**TYPES, "list": lambda v: isinstance(v, list), "record": lambda v: isinstance(v, dict)}
KINDS.update({kind + "?": (lambda check: lambda v: v is None or check(v))(check)
              for kind, check in list(KINDS.items())})
BUNDLE_KINDS = {1: TYPES, 2: KINDS}


@dataclass(frozen=True)
class Access:
    """Current role, host and capability evidence supplied by the authenticated host."""

    role: str
    host: str
    capabilities: dict[str, bool]
    unavailable: dict[str, str] = field(default_factory=dict)
    audience: str = ""
    role_error: str = ""


class Unavailable(ValueError):
    def __init__(self, reason):
        super().__init__("unavailable command")
        self.reason = reason


def _require(condition, field):
    if not condition:
        raise ValueError(field)


def _unique_keys(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "duplicate manifest field")
    return result


def manifest_text(path, sources):
    if sources is not None and path in sources:
        return sources[path]
    try:
        text = path.read_text("utf-8")
    except (ValueError, OSError, RecursionError) as error:
        raise ValueError(f"{path.name}: {error}") from error
    if sources is not None:
        sources[path] = text
    return text


def read_manifest(path, *, sources=None):
    text = manifest_text(path, sources)
    try:
        return json.loads(text, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{path.name}: {error}") from error


def load_manifests(approved: set[str], *, root=Path(__file__).resolve().parents[1]):
    """Include declared extensions only through their approved host module."""
    from .routes import module_bundles

    found = {}
    for module, bundle in module_bundles(root, approved):
        base = (module["script"] or module["extensions"][0].rsplit("/", 1)[0] + ".js")
        found[base[:-3] + ".json"] = bundle
    _require(found.keys() == approved, "unknown manifest")
    return [found[name] for name in sorted(found)]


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


def validate_command(item, kinds=TYPES):
    _require(isinstance(item, dict) and item.keys() == FIELDS, "command fields")
    _require(_identifier(item["id"]), "id")
    _require(_text(item["label"]), "label")
    for key in ("page", "handler"):
        _require(_identifier(item[key]), key)
    _names(item["roles"], "roles")
    _names(item["hosts"], "hosts", HOSTS)
    _names(item["context"], "context")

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
        _require(_identifier(name) and name not in seen, "capability")
        _require(type(rule["equals"]) is bool and _text(rule["reason"]), "prerequisites")
        seen.add(name)

    schema = item["requestSchema"]
    _require(isinstance(schema, dict), "requestSchema")
    for name, kind in schema.items():
        _require(_identifier(name) and isinstance(kind, str) and kind in kinds, "requestSchema")
    _require(isinstance(item["outputs"], list), "outputs")
    for out in item["outputs"]:
        _require(isinstance(out, dict) and out.keys() == {"type", "redact"}, "outputs")
        _require(_identifier(out["type"]), "outputs")
        _names(out["redact"], "redact", empty=True)


class Registry:
    """Build once from approved manifest bundles and the shell's registered names."""

    def __init__(self, manifests, *, pages, handlers, roles, contexts, capabilities):
        self._commands = {}
        menu = {}
        shortcuts = {}
        for bundle in manifests:
            _require(isinstance(bundle, dict) and bundle.keys() == {"version", "commands"},
                     "manifest")
            _require(type(bundle["version"]) is int and bundle["version"] in BUNDLE_KINDS,
                     "version")
            _require(isinstance(bundle["commands"], list), "commands")
            for item in deepcopy(bundle["commands"]):
                validate_command(item, BUNDLE_KINDS[bundle["version"]])
                _require(item["page"] in pages, "page")
                _require(item["handler"] in handlers, "handler")
                _require(set(item["roles"]) <= roles, "roles")
                _require(set(item["context"]) <= contexts | {"global"}, "context")
                for rule in item["prerequisites"]:
                    _require(rule["capability"] in capabilities, "capability")
                _require(item["id"] not in self._commands, "duplicate id")
                # None marks a command. It cannot also be a submenu in either order.
                branch = menu
                for part in item["menuPath"]:
                    _require(None not in branch, "duplicate menuPath")
                    branch = branch.setdefault(" ".join(part.lower().split()), {})
                _require(not branch, "duplicate menuPath")
                branch[None] = item["id"]
                if item["shortcut"]:
                    used = shortcuts.setdefault(item["shortcut"], set())
                    focus = set(item["context"])
                    if used and ("global" in used | focus or used & focus):
                        raise ValueError("duplicate shortcut")
                    used.update(focus)
                self._commands[item["id"]] = item
        self._commands = dict(sorted(self._commands.items()))

    def reviewed(self, name: str) -> bool:
        """Whether the command *name* waits for a person's review before it runs."""
        item = self._commands.get(name)
        return item is not None and item["confirmation"] == "required"

    def _view(self, access: Access):
        commands = []
        disabled = {}
        for item in self._commands.values():
            if (access.host == "browser" and access.capabilities.get("canQuitFallback")
                    and item["id"] in CLOSE_COMMANDS):
                item = {**item, "hosts": [*item["hosts"], "browser"]}
            if access.host not in item["hosts"]:
                continue
            if access.role not in item["roles"]:
                if access.role_error:
                    commands.append(item)
                    disabled[item["id"]] = access.role_error
                continue
            commands.append(item)
            if item["id"] in access.unavailable:
                disabled[item["id"]] = access.unavailable[item["id"]]
                continue
            for rule in item["prerequisites"]:
                # Only the browser can establish window support. Keep explicit host restrictions.
                if (item["id"] == "detach" and rule["capability"] == "detach"
                        and "detach" not in access.capabilities):
                    continue
                if access.capabilities.get(rule["capability"]) is not rule["equals"]:
                    disabled[item["id"]] = rule["reason"]
                    break
        extended = any(kind not in TYPES for item in commands
                       for kind in item["requestSchema"].values())
        view = {"version": 2 if extended else VERSION, "commands": commands, "disabled": disabled}
        state = [access.role, access.host, access.audience, access.capabilities, view]
        content = json.dumps(state, sort_keys=True).encode()
        view["revision"] = hashlib.sha256(content).hexdigest()
        return view

    def snapshot(self, access: Access):
        return deepcopy(self._view(access))

    def resolve(self, event, *, access: Access, context, document_id, revision):
        """Return a fresh descriptor for review. Consent and execution belong to the handler."""
        keys = {"id", "registryRevision", "documentId", "revision", "request"}
        _require(isinstance(event, dict) and event.keys() == keys, "event")
        _require(_text(document_id) and event["documentId"] == document_id, "stale document")
        _require(TYPES["integer"](event["revision"]) and _text(event["registryRevision"]),
                 "invalid revision")
        view = self._view(access)
        item = next((c for c in view["commands"] if c["id"] == event["id"]), None)
        if not item or item["id"] in view["disabled"]:
            raise Unavailable(view["disabled"].get(event["id"]) if item else None)
        if item["confirmation"] == "required":
            _require(event["revision"] == revision, "stale revision")
            _require(view["revision"] == event["registryRevision"], "stale registry")
        _require("global" in item["context"] or context in item["context"], "context")
        data = event["request"]
        schema = item["requestSchema"]
        _require(isinstance(data, dict) and data.keys() == schema.keys(), "request")
        _require(all(KINDS[kind](data[key]) for key, kind in schema.items()), "request")
        return deepcopy(item)


def register(app, *, requires_auth, registry: Registry, access):
    @app.route("/api/work/commands", methods=["GET"])
    @requires_auth
    def work_commands():
        response = jsonify(registry.snapshot(access()))
        response.cache_control.no_store = True
        return response
