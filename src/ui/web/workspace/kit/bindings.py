"""Validate the installed catalogue before running any binding factory."""

import hashlib
import json
import keyword
import re
import sys
from dataclasses import dataclass, field
from importlib import import_module
from importlib.util import find_spec
from pathlib import PureWindowsPath

from . import commands, envelope
from .registry import KINDS, TYPES, Registry, read_manifest, validate_command
from .routes import PAGES, _local, module_bundles

PACKAGE = "src.ui.web.workspace.handlers"
ROLES = {"operator", "viewer"}
CONTEXTS = {
    "document", "grid", "tree", "bytes", "terminal", "startup", "owed", "close",
    "filePath", "folderPath", "savePath", "tray", *PAGES,
}
CAPABILITIES = {
    "clipboard", "detach", "hostShell", "local", "localOnly", "madeHere", "owed",
    "picker", "serial", "fixture",
}
# Commands that act inside this browser only: the palette, the second document window and the
# Packets view's own focus and display filter, which read the capture through the table reader.
LOCAL = {"palette", "detach", "redock",
         "packets.view", "packets.focus", "packets.apply", "packets.clear"}
RESERVED = {"stop-all": "frame", "palette": "palette"}


@dataclass(frozen=True)
class Catalogue:
    modules: list
    registry: Registry
    names: dict
    declarations: dict
    owners: dict
    free_text: dict
    browser: frozenset = frozenset()
    fixture_only: frozenset = frozenset()
    # Modules that declare their commands in Python: stem to what commands.collect found.
    declared: dict = field(default_factory=dict)
    # Every bound command id: its handler name and the module that binds it.
    bound: dict = field(default_factory=dict)

    def digest(self):
        """Names exactly what this catalogue binds, so a packaged build can be compared with
        the source tree it came from."""
        rows = sorted([key, handler, stem] for key, (handler, stem) in self.bound.items())
        return hashlib.sha256(json.dumps(rows).encode()).hexdigest()

    def bind(self, services):
        bound = {}
        for stem, ids in self.declarations.items():
            try:
                module = import_module(f"{PACKAGE}.{stem}")
                exports = module.bind(services)
                if (not isinstance(exports, dict) or exports.keys() != ids
                        or not all(map(callable, exports.values()))):
                    raise ValueError("expected exactly the declared callables")
                bound.update(exports)
            except Exception as error:
                raise ValueError(f"{stem}.py: invalid binding") from error
        for found in self.declared.values():
            for declared in found:
                bound.update(dict.fromkeys(declared.ids, commands.legacy_callable(declared,
                                                                                   services)))
        outcomes = getattr(services, "outcomes", None)
        return envelope.wrap_all(bound, outcomes, commands.lane_of) if outcomes else bound

    def description(self, page, snapshot):
        """What GET /api/work/describe gives for *page*: its declared panels with the commands
        of this viewer's snapshot, in declaration order."""
        listed = {item["id"] for item in snapshot["commands"]}
        panels = {}
        for found in self.declared.values():
            for declared in found:
                if declared.panel.page != page:
                    continue
                shown = [commands.describe(declared, key) for key in declared.ids if key in listed]
                entry = panels.setdefault(declared.panel, {
                    "name": declared.panel.name, "title": declared.panel.title,
                    "note": declared.panel.note, "dock": declared.panel.dock, "views": [],
                    "commands": [], "absent": []})
                entry["absent"].extend(key for key in declared.ids if key not in listed)
                if not shown:
                    continue
                entry["commands"].extend(shown)
                entry["views"].extend(view for view in commands.views_of(declared)
                                      if view not in entry["views"])
        return {"version": 1, "page": page, "registryRevision": snapshot["revision"],
                "panels": [entry for entry in panels.values() if entry["commands"]]}


def _pairs(root):
    folder = _local(root, "handlers")
    frozen = getattr(sys, "frozen", False)
    files = set()
    for path in folder.iterdir():
        if path.name == "__pycache__":
            if path.is_symlink() or path.is_junction() or not path.is_dir():
                raise ValueError("Invalid handler cache directory")
            continue
        path = _local(folder, path.name)
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError(f"{path.name}: expected regular handler file")
        if path.name == "__init__.py" and not frozen:
            continue
        if (not re.fullmatch(r"[a-z][a-z0-9_]*\.(json|py)", path.name)
                or keyword.iskeyword(path.stem) or PureWindowsPath(path.name).is_reserved()
                or (frozen and path.suffix == ".py")):
            raise ValueError(f"{path.name}: invalid handler file")
        files.add(path.name)
    if not frozen and not _local(folder, "__init__.py").is_file():
        raise ValueError("Missing handlers/__init__.py")
    declared = _declared_stems()
    for stem in declared:
        if stem + ".json" in files:
            raise ValueError(f"{stem}: a declared module has no manifest; remove {stem}.json")
        # A frozen build holds no source to list. Its declared modules are imported by name.
        if not frozen and stem + ".py" not in files:
            raise ValueError(f"{stem}: declared in handlers/__init__.py but {stem}.py is missing")
    for stem in sorted({name.split(".")[0] for name in files} - set(declared)):
        if stem + ".json" not in files or not frozen and stem + ".py" not in files:
            raise ValueError(f"{stem}: missing handler peer")
        yield folder / (stem + ".json")


def _declared_stems():
    """The handler modules that declare their commands in Python, as handlers/__init__.py
    names them. A folder listing cannot find them in a frozen build."""
    stems = getattr(import_module(PACKAGE), "DECLARED", ())
    if (not isinstance(stems, tuple) or len(set(stems)) != len(stems)
            or not all(isinstance(stem, str) and re.fullmatch(r"[a-z][a-z0-9_]*", stem)
                       and not keyword.iskeyword(stem) for stem in stems)):
        raise ValueError("handlers/__init__.py: DECLARED is a tuple of distinct module names")
    return stems


def _declared(root):
    """Import each declared module by name and collect its commands."""
    # The folder's own checks name a missing or doubled file before an import can fail on it.
    for _ in _pairs(root):
        pass
    found = {}
    for stem in _declared_stems():
        try:
            module = import_module(f"{PACKAGE}.{stem}")
        except ValueError:
            raise
        except Exception as error:
            raise ValueError(f"{stem}.py: cannot be imported: {error}") from error
        origin = getattr(module, "__file__", None)
        try:
            installed = getattr(sys, "frozen", False) or (
                origin and (root / "handlers" / (stem + ".py")).samefile(origin))
        except (OSError, ValueError):
            installed = False
        if not installed:
            raise ValueError(f"{stem}.py: missing installed module")
        found[stem] = commands.collect(module)
        if not found[stem]:
            raise ValueError(f"{stem}.py: declares no command")
    return found


def _declarations(root, commands, owners):
    seen = set(RESERVED)
    declarations = {}
    free_text = {}
    for path in _pairs(root):
        data = read_manifest(path)
        if (not isinstance(data, dict) or data.keys() != {"version", "bindings"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["bindings"], list) or not data["bindings"]):
            raise ValueError(f"{path.name}: invalid declaration")
        ids = set()
        for row in data["bindings"]:
            if (not isinstance(row, dict)
                    or row.keys() - {"freeText"} != {"scope", "id", "handler", "classes"}
                    or not isinstance(row["id"], str) or row["id"] not in commands
                    or row["id"] in seen or owners[row["id"]] != row["scope"]):
                raise ValueError(f"{path.name}: unknown, reserved or duplicate binding")
            key = row["id"]
            item = commands[key]
            classes = row["classes"]
            if (item["handler"] != row["handler"] or not isinstance(classes, list)
                    or not all(isinstance(name, str) for name in classes)
                    or sorted(classes) != sorted(item["dangerClass"])):
                raise ValueError(f"{path.name}: handler or class mismatch")
            strings = {name for name, kind in item["requestSchema"].items() if kind == "string"}
            fields = row.get("freeText", [])
            if (not isinstance(fields, list)
                    or not all(isinstance(name, str) and name in strings for name in fields)
                    or len(fields) != len(set(fields))):
                raise ValueError(f"{path.name}: invalid freeText for {key}")
            # READ and STOP cannot use unchecked strings to choose an operation.
            targets = {"port"}
            if item["confirmation"] == "required":
                targets.update({"file", "name", "path", "record"})
            if strings - targets - set(fields):
                raise ValueError(f"{path.name}: undeclared freeText for {key}")
            if fields:
                free_text[key] = tuple(fields)
            ids.add(key)
            seen.add(key)
        declarations[path.stem] = ids
    for stem in declarations:
        spec = find_spec(f"{PACKAGE}.{stem}")
        try:
            installed = spec and (getattr(sys, "frozen", False) or (
                spec.origin and (root / "handlers" / (stem + ".py")).samefile(spec.origin)
            ))
        except (OSError, ValueError):
            installed = False
        if not installed:
            raise ValueError(f"{stem}.py: missing installed module")
    return declarations, free_text


def _check_item(item, slug, page, kinds=TYPES):
    validate_command(item, kinds)
    if item["handler"] == "browser" and item["dangerClass"] != ["READ"]:
        raise ValueError("browser handler requires READ")
    if not set(item["roles"]) <= ROLES:
        raise ValueError("unknown role")
    if not set(item["context"]) <= CONTEXTS | {"global"}:
        raise ValueError("unknown context")
    if any(r["capability"] not in CAPABILITIES for r in item["prerequisites"]):
        raise ValueError("unknown capability")
    if page and item["page"] != page:
        raise ValueError("command belongs to another page")
    if item["id"] in RESERVED and slug != RESERVED[item["id"]]:
        raise ValueError("reserved command")


def catalogue(root, *, preview=False, required=()):
    modules, owners, all_commands = [], {}, {}
    replacements = {}
    listed = []
    for module, bundle in module_bundles(root, replacements=replacements):
        modules.append(module)
        slug = module["slug"]
        for item in bundle["commands"]:
            try:
                _check_item(item, slug, module["page"])
            except ValueError as error:
                raise ValueError(f"{slug}.json: {error}") from error
            scoped = module["page"] or slug in {"context", "startup"}
            owners[item["id"]] = slug if scoped else item["page"]
            all_commands[item["id"]] = item
        listed.append((module, [item["id"] for item in bundle["commands"]]))
    declared = _declared(root)
    derived, declared_text, origin = {}, {}, {}
    pages = {module["slug"] for module in modules if module["page"] == module["slug"]}
    for stem, found in declared.items():
        for command in found:
            page = command.panel.page
            for key in command.ids:
                item = commands.item_of(command, key)
                try:
                    if page not in pages:
                        raise ValueError("the page has no module to hold it")
                    if key in all_commands:
                        raise ValueError("duplicate id")
                    _check_item(item, page, page, KINDS)
                except ValueError as error:
                    raise ValueError(f"{stem}.py: {key}: {error}") from error
                owners[key] = page
                all_commands[key] = item
                derived.setdefault(page, []).append(key)
                origin[key] = stem
                # The core runs a command's classify only for an id in this set.
                if commands.free_text(command) or command.classify is not None:
                    declared_text[key] = tuple(sorted(commands.free_text(command)))
    names = dict(
        pages=set(PAGES) | {"context", "palette"}, roles=ROLES, contexts=CONTEXTS,
        capabilities=CAPABILITIES, handlers={item["handler"] for item in all_commands.values()},
    )
    fixtures = {key for key, item in all_commands.items()
                if any(rule["capability"] == "fixture" for rule in item["prerequisites"])}
    replaced = set()
    for new, old in replacements.items():
        if (old not in fixtures or new in fixtures or old in replaced
                or owners[old] != owners[new]):
            raise ValueError(f"{new}: invalid fixture replacement")
        source, target = all_commands[old], all_commands[new]
        risk = set(source["dangerClass"])
        prerequisites = [(r["capability"], r["equals"]) for r in source["prerequisites"]
                         if r["capability"] != "fixture"]
        supplied = {(r["capability"], r["equals"]) for r in target["prerequisites"]}
        if (not supplied.issuperset(prerequisites)
                or (risk != {"READ"} and not risk <= set(target["dangerClass"]))
                or not set(source["qualifiers"]) <= set(target["qualifiers"])
                or not set(target["roles"]) <= set(source["roles"])
                or not set(target["hosts"]) <= set(source["hosts"])):
            raise ValueError(f"{new}: weaker fixture replacement")
        replaced.add(old)
    production = {key: item for key, item in all_commands.items() if key not in fixtures}
    browser = frozenset(key for key, item in production.items() if item["handler"] == "browser")
    fixture_only = {all_commands[key]["page"] for key in fixtures} - {
        item["page"] for item in production.values()}
    def bundles(keep):
        # A page's declared commands follow its own bundle, so they stay within its run.
        found = []
        for module, ids in listed:
            found.append({"version": 1, "commands": [all_commands[k] for k in ids if keep(k)]})
            if module["page"] == module["slug"]:
                own = [all_commands[k] for k in derived.get(module["slug"], ()) if keep(k)]
                if own:
                    found.append({"version": 2, "commands": own})
        return found

    sample_registry = Registry(bundles(lambda key: key not in replacements), **names)
    registry = Registry(bundles(lambda key: key not in fixtures), **names)
    declarations, free_text = _declarations(root, production, owners)
    twice = origin.keys() & set().union(*declarations.values())
    if twice:
        raise ValueError(f"Declared and also bound by a manifest: {sorted(twice)}")
    free_text.update(declared_text)
    missing = (set(required) | replacements.keys()).difference(
        RESERVED, origin, *declarations.values())
    if missing:
        raise ValueError(f"Missing required bindings: {sorted(missing)}")
    bound = {key: (all_commands[key]["handler"], stem)
             for stem, ids in declarations.items() for key in ids}
    bound.update({key: (all_commands[key]["handler"], stem) for key, stem in origin.items()})
    return Catalogue(modules, sample_registry if preview else registry,
                     {k: sorted(v) for k, v in names.items()}, declarations, owners, free_text,
                     browser, frozenset(fixture_only) if not preview else frozenset(),
                     declared, bound)
