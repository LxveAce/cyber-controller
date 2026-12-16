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
LOCAL = {"palette"}
RESERVED = LOCAL | {"stop-all"}


@dataclass(frozen=True)
class Catalogue:
    modules: list
    registry: Registry
    names: dict
    declarations: dict
    owners: dict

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
    for path in _pairs(root):
        data = read_manifest(path)
        if (not isinstance(data, dict) or data.keys() != {"version", "bindings"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["bindings"], list) or not data["bindings"]):
            raise ValueError(f"{path.name}: invalid declaration")
        ids = set()
        for row in data["bindings"]:
            if (not isinstance(row, dict) or row.keys() != {"scope", "id", "handler", "classes"}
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
            ids.add(key)
            seen.add(key)
        declarations[path.stem] = ids
    for stem in declarations:
        spec = find_spec(f"{PACKAGE}.{stem}")
        if not spec or (not getattr(sys, "frozen", False)
                        and spec.origin != str((root / "handlers" / (stem + ".py")).resolve())):
            raise ValueError(f"{stem}.py: missing installed module")
    return declarations


def catalogue(root, *, preview=False, required=()):
    modules, owners, all_commands = [], {}, {}
    for module, bundle in module_bundles(root):
        modules.append(module)
        slug = module["slug"]
        for item in bundle["commands"]:
            try:
                validate_command(item)
                if module["page"] and item["page"] != module["page"]:
                    raise ValueError("command belongs to another page")
                if item["id"] in RESERVED and slug != {"stop-all": "frame", "palette": "palette"}[item["id"]]:
                    raise ValueError("reserved command")
            except ValueError as error:
                raise ValueError(f"{slug}.json: {error}") from error
            owners[item["id"]] = slug if module["page"] or slug in {"context", "startup"} else item["page"]
            all_commands[item["id"]] = item
    names = dict(pages=set(PAGES) | {"context", "palette"}, roles=ROLES, contexts=CONTEXTS,
                 capabilities=CAPABILITIES, handlers={item["handler"] for item in all_commands.values()})
    commands = {}
    for key, item in all_commands.items():
        fixture = any(rule["capability"] == "fixture" for rule in item["prerequisites"])
        if preview or not fixture:
            commands[key] = item
    try:
        registry = Registry([{"version": 1, "commands": list(all_commands.values())}], **names)
        if not preview:
            registry = Registry([{"version": 1, "commands": list(commands.values())}], **names)
    except ValueError as error:
        raise ValueError(f"Workspace command manifests: {error}") from error
    declarations = _declarations(root, commands, owners)
    missing = set(required).difference(RESERVED, *declarations.values())
    if missing:
        raise ValueError(f"Missing required bindings: {sorted(missing)}")
    return Catalogue(modules, registry, {k: sorted(v) for k, v in names.items()}, declarations, owners)
