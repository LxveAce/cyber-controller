"""Validate the installed catalogue before running any binding factory."""

import keyword
import re
import sys
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from pathlib import PureWindowsPath

from .registry import Registry, read_manifest, validate_command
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
        return bound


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
    for stem in sorted({name.split(".")[0] for name in files}):
        if stem + ".json" not in files or not frozen and stem + ".py" not in files:
            raise ValueError(f"{stem}: missing handler peer")
        yield folder / (stem + ".json")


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


def catalogue(root, *, preview=False, required=()):
    modules, owners, all_commands = [], {}, {}
    replacements = {}
    for module, bundle in module_bundles(root, replacements=replacements):
        modules.append(module)
        slug = module["slug"]
        for item in bundle["commands"]:
            try:
                validate_command(item)
                if item["handler"] == "browser" and item["dangerClass"] != ["READ"]:
                    raise ValueError("browser handler requires READ")
                if not set(item["roles"]) <= ROLES:
                    raise ValueError("unknown role")
                if not set(item["context"]) <= CONTEXTS | {"global"}:
                    raise ValueError("unknown context")
                if any(r["capability"] not in CAPABILITIES for r in item["prerequisites"]):
                    raise ValueError("unknown capability")
                if module["page"] and item["page"] != module["page"]:
                    raise ValueError("command belongs to another page")
                if item["id"] in RESERVED and slug != RESERVED[item["id"]]:
                    raise ValueError("reserved command")
            except ValueError as error:
                raise ValueError(f"{slug}.json: {error}") from error
            scoped = module["page"] or slug in {"context", "startup"}
            owners[item["id"]] = slug if scoped else item["page"]
            all_commands[item["id"]] = item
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
    sample = [item for key, item in all_commands.items() if key not in replacements]
    sample_registry = Registry([{"version": 1, "commands": sample}], **names)
    registry = Registry([{"version": 1, "commands": list(production.values())}], **names)
    declarations, free_text = _declarations(root, production, owners)
    missing = (set(required) | replacements.keys()).difference(RESERVED, *declarations.values())
    if missing:
        raise ValueError(f"Missing required bindings: {sorted(missing)}")
    return Catalogue(modules, sample_registry if preview else registry,
                     {k: sorted(v) for k, v in names.items()}, declarations, owners, free_text,
                     browser, frozenset(fixture_only) if not preview else frozenset())
