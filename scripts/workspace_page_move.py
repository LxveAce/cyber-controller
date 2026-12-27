#!/usr/bin/env python3
"""Check that deleting a workspace page's files leaves nothing behind that still needs them.

    py scripts/workspace_page_move.py check <page> --delete <path>...
    py scripts/workspace_page_move.py record <page> --delete <path>...

`check` prints "clear" and exits 0, or prints one line per blocker, "<kind> <file>:<line>
<what>", and exits 1. `record` runs the same check and, when it is clear, appends the step to
tests/workspace/page_moves.json, with what the deleted files held, so the check can be run
again after they are gone.

The kinds of blocker:

    export    a remaining script of the page or the kit names a global a deleted script assigns
    kind      a remaining script compares a result's kind with a string only deleted handlers return
    slot      a remaining script reads requests[<id>] for an id only a deleted panel fills and no
              described panel owns
    id        a command id present before is, after, neither declared, nor in the step's
              --unbound list, nor in its --removed-alias list
    weaker    a replacement has fewer classes or qualifiers, a lower confirmation, more roles or
              hosts, or fewer prerequisites than what it replaces
    grid      a deleted page view is the only script of its page that mounts the document grid
    packaged  a handlers/*.json is deleted and --packaged-report does not carry the catalogue
              digest of the tree after the deletion

The tree is read as text. Nothing in it is imported or run, so a reference built from
strings at run time is not seen; the browser test of a mixed page covers that case.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORKSPACE = Path("src/ui/web/workspace")
MOVES = Path("tests/workspace/page_moves.json")
EXPORT = re.compile(r"\b(?:root|globalThis)\.(CC\w+)\s*=(?!=)")
SLOT_WRITE = re.compile(r"requests\[([^\]]+)\]\s*=(?!=)")
SLOT_READ = re.compile(r"requests\[([^\]]+)\](?!\s*=(?!=))")
KIND = re.compile(r"""["']kind["']\s*:\s*["']([\w.-]+)["']|\bkind\s*=\s*["']([\w.-]+)["']""")
CONST = re.compile(r"""\bconst\s+(\w+)\s*=\s*(\[[^\]]*\]|"[^"]*"|'[^']*')""")
LOOP = re.compile(r"\bfor\s*\(\s*const\s+(\w+)\s+of\s+(\w+)\s*\)")
STRING = re.compile(r"""["']([^"']+)["']""")
REVIEWED = {"WRITES", "ERASES", "SHARES", "TX", "ADMIN"}
GRADES = {"": [], "Lab": ["lab-only"], "Illegal": ["illegal-tx"]}


@dataclass
class Blocker:
    kind: str
    file: str
    line: int
    what: str

    def __str__(self):
        return f"{self.kind} {self.file}:{self.line} {self.what}"


@dataclass
class Facts:
    """What the deleted files held. Kept with a recorded step, so the check still knows it
    once the files are gone."""
    exports: list = field(default_factory=list)
    kinds: list = field(default_factory=list)
    slots: list = field(default_factory=list)
    ids: dict = field(default_factory=dict)
    grid: bool = False


def _text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def _rel(root, path):
    return path.relative_to(root).as_posix()


def _stage(root, page):
    routes = json.loads(_text(root / WORKSPACE / "kit/routes.json"))
    for stage in routes["stages"]:
        if any(item["slug"] == page for item in stage["pages"]):
            return stage["id"]
    raise SystemExit(f"Unknown page: {page}")


def _scripts(root, page):
    """The scripts of the page and of the kit, as paths relative to the tree."""
    base = root / WORKSPACE
    stage = _stage(root, page)
    found = [base / f"pages/{stage}/{page}.js"]
    folder = base / f"pages/{stage}/{page}"
    if folder.is_dir():
        found += sorted(folder.rglob("*.js"))
    found += sorted((base / "kit").glob("*.js"))
    return [_rel(root, path) for path in found if path.is_file()]


def _strings(text, expression):
    """The string ids a requests[...] key can name: a literal, a constant, or the element of
    a loop over a constant list."""
    expression = expression.strip()
    literal = STRING.fullmatch(expression)
    if literal:
        return [literal.group(1)]
    constants = {name: STRING.findall(value) for name, value in CONST.findall(text)}
    if expression in constants:
        return constants[expression]
    loops = dict(LOOP.findall(text))
    if expression in loops:
        return constants.get(loops[expression], [])
    return []


def _lines(text):
    return enumerate(text.splitlines(), start=1)


def _slots(text, pattern):
    for number, line in _lines(text):
        for match in pattern.finditer(line):
            for id in _strings(text, match.group(1)):
                yield id, number


def _manifest_items(root, rel):
    """Command items a manifest holds: a page's own manifest or an extension's."""
    if not rel.endswith(".json"):
        return {}
    path = root / rel
    if not path.is_file():
        return {}
    data = json.loads(_text(path))
    if not isinstance(data, dict):
        return {}
    return {item["id"]: item for item in data.get("commands", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)}


def _declared_stems(root):
    tree = ast.parse(_text(root / WORKSPACE / "handlers/__init__.py"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "DECLARED"
                                                 for t in node.targets):
            return [item.value for item in node.value.elts if isinstance(item, ast.Constant)]
    return []


def _literal(node, default=None):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError):
        return default


def _declared_items(root, rel):
    """The registry facts of each command a declared module declares, read from its source
    without importing it: classes, qualifiers, confirmation, roles, hosts, prerequisites, and
    the handler the catalogue binds."""
    path = root / rel
    if not (rel.endswith(".py") and path.is_file()):
        return {}
    tree = ast.parse(_text(path))
    pages = {}
    named = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            named.update((target.id, node.value) for target in node.targets
                         if isinstance(target, ast.Name))
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                and getattr(node.value.func, "id", "") == "Panel" and node.value.args):
            for target in node.targets:
                pages[getattr(target, "id", "")] = _literal(node.value.args[0])
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            func = getattr(call, "func", None)
            if not isinstance(func, ast.Attribute) or func.attr not in ("query", "action"):
                continue
            if getattr(func.value, "id", "") not in pages or not call.args:
                continue
            id = _literal(call.args[0])
            # A module may name a value its commands share, such as needs=LOCAL.
            words = {kw.arg: named.get(getattr(kw.value, "id", None), kw.value)
                     for kw in call.keywords}
            classes = (["READ"] if func.attr == "query"
                       else [getattr(arg, "id", _literal(arg)) for arg in call.args[1:]])
            needs = []
            for need in getattr(words.get("needs"), "elts", []):
                if isinstance(need, ast.Call) and need.args:
                    needs.append(_literal(need.args[0]))
            confirmation = _literal(words["confirmation"]) if "confirmation" in words else (
                "required" if REVIEWED & set(classes) else "none")
            roles = _literal(words["roles"]) if "roles" in words else (
                ("operator", "viewer") if func.attr == "query" else ("operator",))
            hosts = _literal(words["hosts"]) if "hosts" in words else (
                "browser", "webview", "qtwebengine")
            graded = _literal(words.get("graded"), False) if "graded" in words else False
            handler = _literal(words["handler"]) if "handler" in words else None
            for suffix in (("", "Lab", "Illegal") if graded else ("",)):
                key = id + suffix
                found[key] = {
                    "id": key, "page": pages[func.value.id], "dangerClass": classes,
                    "qualifiers": GRADES[suffix], "confirmation": confirmation,
                    "roles": list(roles), "hosts": list(hosts), "handler": handler or id,
                    "prerequisites": [{"capability": name, "equals": True} for name in needs],
                    "line": node.lineno,
                }
    return found


def _sources(root, removed):
    """Every command item of the tree, by id, with the file that holds it, leaving out the
    files in *removed*."""
    base = root / WORKSPACE
    items = {}
    for path in sorted((base / "pages").rglob("*.json")):
        rel = _rel(root, path)
        if rel in removed:
            continue
        for id, item in _manifest_items(root, rel).items():
            items[id] = (rel, item)
    for stem in _declared_stems(root):
        rel = _rel(root, base / f"handlers/{stem}.py")
        if rel in removed:
            continue
        for id, item in _declared_items(root, rel).items():
            items[id] = (rel, item)
    return items


def _handler_kinds(root, rel):
    path = root / rel
    if not (rel.endswith(".py") and path.is_file()):
        return set()
    return {first or second for first, second in KIND.findall(_text(path))}


def _bound(root, removed):
    """The rows Catalogue.digest() hashes: [id, handler, module] of every bound command."""
    base = root / WORKSPACE / "handlers"
    rows = []
    declared = set(_declared_stems(root))
    for path in sorted(base.glob("*.json")):
        rel = _rel(root, path)
        if rel in removed or path.stem in declared:
            continue
        data = json.loads(_text(path))
        rows += [[row["id"], row["handler"], path.stem] for row in data.get("bindings", [])]
    for stem in sorted(declared):
        rel = _rel(root, base / f"{stem}.py")
        if rel in removed:
            continue
        rows += [[id, item["handler"], stem] for id, item in _declared_items(root, rel).items()]
    return sorted(rows)


def digest(root, removed=()):
    return hashlib.sha256(json.dumps(_bound(root, set(removed))).encode()).hexdigest()


def facts_of(root, page, deleted):
    """What the deleted files export, which kinds their handlers return, which request slots
    they fill, and which command ids they hold."""
    facts = Facts()
    stage = _stage(root, page)
    view = (WORKSPACE / f"pages/{stage}/{page}.js").as_posix()
    for rel in deleted:
        path = root / rel
        if not path.is_file():
            continue
        text = _text(path)
        if rel.endswith(".js"):
            facts.exports += [name for name in EXPORT.findall(text) if name not in facts.exports]
            facts.slots += [id for id, _ in _slots(text, SLOT_WRITE) if id not in facts.slots]
            if rel == view and "CCGrid.mount" in text:
                facts.grid = True
        facts.kinds += [kind for kind in _handler_kinds(root, rel) if kind not in facts.kinds]
        for id, item in {**_manifest_items(root, rel), **_declared_items(root, rel)}.items():
            facts.ids[id] = {**item, "file": rel}
    return facts


def _weaker(old, new):
    """The rule bindings.catalogue applies to a fixture replacement, for any replacement."""
    risk = set(old["dangerClass"])
    needed = {(rule["capability"], rule["equals"]) for rule in old.get("prerequisites", [])
              if rule["capability"] != "fixture"}
    given = {(rule["capability"], rule["equals"]) for rule in new.get("prerequisites", [])}
    reasons = []
    if risk != {"READ"} and not risk <= set(new["dangerClass"]):
        reasons.append("fewer classes")
    if not set(old.get("qualifiers", [])) <= set(new.get("qualifiers", [])):
        reasons.append("fewer qualifiers")
    if old.get("confirmation") == "required" and new.get("confirmation") != "required":
        reasons.append("no confirmation")
    if not set(new.get("roles", [])) <= set(old.get("roles", [])):
        reasons.append("more roles")
    if not set(new.get("hosts", [])) <= set(old.get("hosts", [])):
        reasons.append("more hosts")
    if not given >= needed:
        reasons.append("fewer prerequisites")
    return reasons


def check(root, page, deleted, *, aliases=(), unbound=(), packaged=None, facts=None):
    root = Path(root)
    deleted = [Path(rel).as_posix() for rel in deleted]
    removed = set(deleted)
    if facts is None:
        facts = facts_of(root, page, deleted)
    blockers = []
    remaining = [rel for rel in _scripts(root, page) if rel not in removed]
    texts = {rel: _text(root / rel) for rel in remaining}

    for rel, text in texts.items():
        for name in facts.exports:
            if any(name in found for found in EXPORT.findall(text)):
                continue
            pattern = re.compile(r"\b" + re.escape(name) + r"(?:\.\w+)?")
            for number, line in _lines(text):
                for match in pattern.finditer(line):
                    blockers.append(Blocker("export", rel, number, match.group(0)))

    kept = set()
    base = root / WORKSPACE / "handlers"
    for path in sorted(base.glob("*.py")):
        rel = _rel(root, path)
        if rel not in removed:
            kept |= _handler_kinds(root, rel)
    for kind in [kind for kind in facts.kinds if kind not in kept]:
        quoted = re.compile(r"""["']""" + re.escape(kind) + r"""["']""")
        for rel, text in texts.items():
            for number, line in _lines(text):
                if "kind" in line and quoted.search(line):
                    blockers.append(Blocker("kind", rel, number, f'"{kind}"'))

    after = _sources(root, removed)
    filled = {id for text in texts.values() for id, _ in _slots(text, SLOT_WRITE)}
    owned = {id for rel, item in after.values() if rel.endswith(".py") for id in [item["id"]]}
    orphans = [id for id in facts.slots if id not in filled and id not in owned]
    for rel, text in texts.items():
        for id, number in _slots(text, SLOT_READ):
            if id in orphans:
                blockers.append(Blocker("slot", rel, number, f"requests[{id}]"))

    renamed = dict(alias.split("=", 1) if "=" in alias else (alias, None) for alias in aliases)
    for id, old in sorted(facts.ids.items()):
        new = after.get(renamed.get(id) or id)
        if new is None:
            if id not in renamed and id not in unbound:
                blockers.append(Blocker("id", old["file"], old.get("line", 1), id))
            continue
        reasons = _weaker(old, new[1])
        if reasons:
            blockers.append(Blocker("weaker", new[0], new[1].get("line", 1),
                                    f"{new[1]['id']} replaces {id} with " + ", ".join(reasons)))

    if facts.grid and not any("CCGrid.mount" in text for rel, text in texts.items()
                              if rel.startswith((WORKSPACE / "pages").as_posix())):
        view = next((rel for rel in deleted if rel.endswith(f"/{page}.js")), deleted[0])
        line = 1
        if (root / view).is_file():
            line = next((number for number, text in _lines(_text(root / view))
                         if "CCGrid.mount" in text), 1)
        blockers.append(Blocker("grid", view, line, "the page's only document grid"))

    handlers = [rel for rel in deleted
                if rel.startswith((WORKSPACE / "handlers").as_posix()) and rel.endswith(".json")]
    if handlers:
        wanted = digest(root, removed)
        report = _text(Path(packaged)) if packaged and Path(packaged).is_file() else ""
        if not re.search(r'"workspace_digest"\s*:\s*"' + wanted + '"', report):
            blockers.append(Blocker("packaged", handlers[0], 1,
                                    f"no packaged report carries digest {wanted}"))
    return blockers


def _facts_from_step(step):
    return Facts(exports=step.get("exports", []), kinds=step.get("kinds", []),
                 slots=step.get("slots", []), ids=step.get("ids", {}), grid=step.get("grid", False))


def check_step(root, step):
    """The check of a recorded step, against the tree as it is now."""
    return check(root, step["page"], step["delete"], aliases=step.get("removedAliases", []),
                 unbound=step.get("unbound", []), facts=_facts_from_step(step),
                 packaged=step.get("packagedReport"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("check", "record"))
    parser.add_argument("page")
    parser.add_argument("--delete", nargs="+", required=True, metavar="PATH")
    parser.add_argument("--removed-alias", nargs="*", default=[], metavar="ID[=NEW]",
                        help="an id this step removes on purpose, or renames to NEW")
    parser.add_argument("--unbound", nargs="*", default=[], metavar="ID",
                        help="an id this step keeps listed but leaves without a handler")
    parser.add_argument("--packaged-report", metavar="FILE")
    parser.add_argument("--root", default=str(REPO), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = Path(args.root)
    facts = facts_of(root, args.page, args.delete)
    blockers = check(root, args.page, args.delete, aliases=args.removed_alias,
                     unbound=args.unbound, packaged=args.packaged_report, facts=facts)
    if blockers:
        for blocker in blockers:
            print(blocker)
        return 1
    print("clear")
    if args.action == "record":
        path = root / MOVES
        steps = json.loads(_text(path)) if path.is_file() else []
        steps.append({"page": args.page, "delete": [Path(rel).as_posix() for rel in args.delete],
                      "removedAliases": args.removed_alias, "unbound": args.unbound,
                      **({"packagedReport": args.packaged_report} if args.packaged_report else {}),
                      "exports": facts.exports, "kinds": facts.kinds, "slots": facts.slots,
                      "ids": facts.ids, "grid": facts.grid})
        path.write_text(json.dumps(steps, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
