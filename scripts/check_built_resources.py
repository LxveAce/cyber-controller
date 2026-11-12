#!/usr/bin/env python3
"""Check that a built app folder holds every resource the app looks for.

    python scripts/check_built_resources.py --source . --bundle dist/CyberController

The app finds its data files through ``resource_path("src", "config", "profiles")`` and the like.
PyInstaller follows imports, not these calls, so each data file has to be named in ``build.py``. A
file that is forgotten there is found by a user: an empty list, a page that will not load.

This reads every ``resource_path`` call out of the source, and for each one that names something
the source tree has, requires the same file, or every file of the same folder, in the built folder
with the same bytes. A call whose last part is worked out at run time, such as
``resource_path("assets", "icons", f"{name}.svg")``, asks for the whole folder before it. It fails
on anything missing, and on a call it cannot read, so a new call has to be written in a form this
check understands or be listed in ``PARTIAL`` below.

A resource the source tree itself does not have is only noted, because a checkout without the
Dead Man's Switch submodule is a legitimate build. ``--strict`` makes that a failure too, which is
what a release build wants.

A tool pack holds programs for one system. ``build.py`` adds a pack only to a build for that
system, so here a pack for another system must be absent, and finding one fails the check.

It checks a folder build. A one-file build has to be started to be checked (``smoke_web.py``).
Exit 0 only when nothing is missing. ``--out`` writes the report as JSON.
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

#: A call that names a folder of which only part is shipped: what is shipped of it.
PARTIAL: dict[tuple[str, ...], list[tuple[str, ...]]] = {
    ("deadmans-switch",): [("deadmans-switch", "host"),
                           ("deadmans-switch", "firmware", "partitions")],
}
SKIPPED_NAMES = {"__pycache__"}
SKIPPED_SUFFIXES = {".pyc"}
#: Where the tool packs are, and the name their manifests give the system this check runs on.
TOOL_PACKS = ("src", "config", "tools")
THIS_SYSTEM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def _literal_parts(call: ast.Call, constants: dict[str, tuple[str, ...]]) -> tuple[str, ...] | None:
    """The path parts of one call, or None when they cannot be read from the source.

    When only the last argument is worked out at run time, the parts before it are returned: the
    file is one of that folder's, and which one is not known here.
    """
    if call.keywords:
        return None
    parts: list[str] = []
    for place, arg in enumerate(call.args):
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            parts.append(arg.value)
        elif (isinstance(arg, ast.Starred) and isinstance(arg.value, ast.Name)
              and arg.value.id in constants):
            parts.extend(constants[arg.value.id])
        elif place == len(call.args) - 1 and parts and not isinstance(arg, ast.Starred):
            break
        else:
            return None
    return tuple(parts) if parts else None


def _strings(node: ast.expr) -> tuple[str, ...] | None:
    """The values of a tuple of string constants, or None for anything else."""
    if not isinstance(node, ast.Tuple):
        return None
    values: list[str] = []
    for item in node.elts:
        if not (isinstance(item, ast.Constant) and isinstance(item.value, str)):
            return None
        values.append(item.value)
    return tuple(values)


def _string_tuples(tree: ast.Module) -> dict[str, tuple[str, ...]]:
    """Module-level names bound to a tuple of strings: ``_PARTS = ("src", "config", "x.json")``."""
    found: dict[str, tuple[str, ...]] = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)):
            values = _strings(node.value)
            if values is not None:
                found[node.targets[0].id] = values
    return found


def wanted(source: Path) -> tuple[dict[tuple[str, ...], list[str]], list[str]]:
    """Every resource the source asks for, as path parts mapped to where it is asked for, and
    the calls that could not be read."""
    asked: dict[tuple[str, ...], list[str]] = {}
    unreadable: list[str] = []
    for path in sorted((source / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        constants = _string_tuples(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(
                node.func, "id", None)
            if name != "resource_path":
                continue
            where = f"{path.relative_to(source).as_posix()}:{node.lineno}"
            parts = _literal_parts(node, constants)
            if parts is None:
                unreadable.append(where)
            else:
                asked.setdefault(parts, []).append(where)
    return asked, unreadable


def _files(folder: Path):
    for path in sorted(folder.rglob("*")):
        if (path.is_file() and path.suffix not in SKIPPED_SUFFIXES
                and not SKIPPED_NAMES.intersection(path.relative_to(folder).parts)):
            yield path


def _pack_system(path: Path) -> str | None:
    """The system a tool pack, or its manifest, was made for. None for any other file."""
    for ending in (".manifest.json", ".pack"):
        if path.name.endswith(ending):
            manifest = path.with_name(path.name[:-len(ending)] + ".manifest.json")
            try:
                return json.loads(manifest.read_text(encoding="utf-8")).get("platform")
            except (OSError, ValueError):
                return None
    return None


def _same_bytes(one: Path, other: Path) -> bool:
    if one.stat().st_size != other.stat().st_size:
        return False
    with one.open("rb") as left, other.open("rb") as right:
        while True:
            block = left.read(1 << 20)
            if block != right.read(1 << 20):
                return False
            if not block:
                return True


def check(source: Path, bundle: Path, *, strict: bool = False, system: str | None = None) -> dict:
    """Compare what the source asks for with what *bundle* holds. ``report["ok"]`` is the verdict.

    *strict* also fails a resource the source tree itself does not have, which is how a release
    build made without its submodule is caught. *system* is the system the build is for, as a tool
    pack's manifest names it: this one by default.
    """
    inner = bundle / "_internal"
    root = inner if inner.is_dir() else bundle
    system = system or THIS_SYSTEM
    asked, unreadable = wanted(source)
    report: dict = {"source": str(source), "bundle_root": str(root), "strict": strict,
                    "system": system, "resources": len(asked), "files_checked": 0,
                    "missing": [], "different": [], "unwanted": [], "absent_in_source": [],
                    "unreadable_calls": unreadable}
    for parts, places in sorted(asked.items()):
        for shipped in PARTIAL.get(parts, [parts]):
            original = source.joinpath(*shipped)
            if not original.exists() or (original.is_dir() and not any(_files(original))):
                report["absent_in_source"].append({"resource": "/".join(shipped),
                                                   "asked_at": places})
                continue
            pairs = ([(original, root.joinpath(*shipped))] if original.is_file() else
                     [(item, root.joinpath(*shipped) / item.relative_to(original))
                      for item in _files(original)])
            for have, built in pairs:
                shown = built.relative_to(root).as_posix()
                if shipped == TOOL_PACKS and _pack_system(have) not in (None, system):
                    if built.is_file():
                        report["unwanted"].append({"file": shown, "made_for": _pack_system(have)})
                    continue
                report["files_checked"] += 1
                if not built.is_file():
                    report["missing"].append({"file": shown, "asked_at": places})
                elif not _same_bytes(have, built):
                    report["different"].append({"file": shown, "source": have.stat().st_size,
                                                "built": built.stat().st_size})
    report["ok"] = not (report["missing"] or report["different"] or report["unwanted"]
                        or unreadable or (strict and report["absent_in_source"]))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--source", type=Path, default=Path("."), help="the repository root")
    parser.add_argument("--bundle", type=Path, required=True,
                        help="the built folder, the one that holds the executable")
    parser.add_argument("--strict", action="store_true",
                        help="also fail when the source tree itself lacks a resource the app "
                             "asks for (a release build: the submodule must be checked out)")
    parser.add_argument("--system", choices=("windows", "linux", "macos"),
                        help="the system the build is for (default: this one)")
    parser.add_argument("--out", type=Path, help="write the report here as JSON")
    args = parser.parse_args(argv)
    if not args.bundle.is_dir():
        print(f"RESOURCE CHECK FAIL: {args.bundle} is not a folder")
        return 1
    report = check(args.source.resolve(), args.bundle.resolve(), strict=args.strict,
                   system=args.system)
    if args.out:
        args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for item in report["missing"]:
        print(f"RESOURCE CHECK FAIL: {item['file']} is not in the build "
              f"(asked for at {', '.join(item['asked_at'])})")
    for item in report["different"]:
        print(f"RESOURCE CHECK FAIL: {item['file']} is not the source's file "
              f"({item['built']} bytes in the build, {item['source']} in the source)")
    for item in report["unwanted"]:
        print(f"RESOURCE CHECK FAIL: {item['file']} is in the build and is for "
              f"{item['made_for']}, not {report['system']}")
    for where in report["unreadable_calls"]:
        print(f"RESOURCE CHECK FAIL: the resource_path call at {where} cannot be read from the "
              "source. Give it string arguments, or a computed last part after them.")
    for item in report["absent_in_source"]:
        print(("RESOURCE CHECK FAIL: " if args.strict else "note: ")
              + f"{item['resource']} is not in this source tree, so it cannot be in the build")
    print(f"{report['resources']} resources, {report['files_checked']} files checked: "
          + ("all present" if report["ok"] else "NOT all present"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
