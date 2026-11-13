"""Compare literal resource_path calls and required build inputs with the checkout. Frozen
builds mirror its relative layout. Dynamic arguments cannot be resolved statically, and
guarded inputs can be absent.

Check the release manifests separately. They can require files the build skips or demand
more files than a directory contains. No build runs here.
"""
from __future__ import annotations

import ast
from pathlib import Path

from scripts import gen_frozen_resource_manifest, verify_distribution_resources

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC = _REPO_ROOT / "src"
_BUILD_PY = _REPO_ROOT / "build.py"


def _root_relative_parts(node: ast.AST) -> list[str] | None:
    """Resolve literal paths under _ROOT. An empty list denotes the root itself. Ignore
    computed segments and output paths based elsewhere.
    """
    if isinstance(node, ast.Name):
        return [] if node.id == "_ROOT" else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _root_relative_parts(node.left)
        if left is None:
            return None
        right = node.right
        if isinstance(right, ast.Constant) and isinstance(right.value, str):
            return left + [right.value]
        return None
    return None


def _iter_resource_path_targets() -> list[tuple[tuple[str, ...], Path, str]]:
    """Yield literal resource paths with their resolved locations and call sites."""
    found: list[tuple[tuple[str, ...], Path, str]] = []
    for py in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Name) and func.id == "resource_path"):
                continue
            if node.keywords:
                continue
            parts: list[str] = []
            literal = True
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    parts.append(arg.value)
                else:
                    literal = False
                    break
            if not literal or not parts:
                continue
            resolved = _REPO_ROOT.joinpath(*parts)
            rel = py.relative_to(_REPO_ROOT).as_posix()
            origin = f"{rel}:{node.lineno}"
            found.append((tuple(parts), resolved, origin))
    return found


def test_resource_path_targets_exist():
    targets = _iter_resource_path_targets()
    # Known calls catch a traversal that silently stops matching.
    assert targets, "no literal resource_path(...) calls found under src/ — parser broke?"

    unique: dict[Path, list[str]] = {}
    for _parts, resolved, origin in targets:
        unique.setdefault(resolved, []).append(origin)

    missing = {
        path: origins for path, origins in unique.items() if not path.exists()
    }
    assert not missing, "resource_path() targets that do not exist on disk:\n" + "\n".join(
        f"  {path}  (read at {', '.join(sorted(callers))})"
        for path, callers in sorted(missing.items(), key=lambda kv: str(kv[0]))
    )


def _bundled_sources() -> list[tuple[Path, str, bool]]:
    """Read --add-data arguments and DATA_FILES or datas pairs. Sources may reference
    _ROOT directly, through an assignment or through a glob loop.
    """
    tree = ast.parse(_BUILD_PY.read_text(encoding="utf-8"), filename=str(_BUILD_PY))

    # name -> repo-relative parts, for `name = _ROOT / "a" / "b" ...`
    var_parts: dict[str, list[str]] = {}
    # glob loop target -> the base variable it iterates (`for qss in theme_dir.glob(...)`)
    glob_base: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            parts = _root_relative_parts(node.value)
            if parts is not None:
                var_parts[node.targets[0].id] = parts
        elif isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            it = node.iter
            if (
                isinstance(it, ast.Call)
                and isinstance(it.func, ast.Attribute)
                and it.func.attr == "glob"
                and isinstance(it.func.value, ast.Name)
            ):
                glob_base[node.target.id] = it.func.value.id

    # Guarded inputs can be absent, for example an optional submodule on a fresh checkout.
    guarded_names: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"is_dir", "exists", "is_file"}
            and isinstance(node.func.value, ast.Name)
        ):
            guarded_names.add(node.func.value.id)

    def _base_name(expr: ast.AST) -> str | None:
        """The leading Name id of a source expr (direct, or the FormattedValue of an f-string)."""
        if isinstance(expr, ast.JoinedStr):
            for piece in expr.values:
                if isinstance(piece, ast.FormattedValue):
                    return _base_name(piece.value)
            return None
        return expr.id if isinstance(expr, ast.Name) else None

    def _is_guarded(expr: ast.AST) -> bool:
        n = _base_name(expr)
        return n is not None and (n in guarded_names or glob_base.get(n, n) in guarded_names)

    def _parts_from_source_expr(expr: ast.AST) -> list[str] | None:
        if isinstance(expr, ast.Name):
            name = glob_base.get(expr.id, expr.id)
            return var_parts.get(name)
        return _root_relative_parts(expr)

    def _parts_from_add_data_value(value: ast.AST) -> list[str] | None:
        """The source is the leading interpolation of ``f"{src}{sep}dest"``."""
        if not isinstance(value, ast.JoinedStr):
            return None
        for piece in value.values:
            if isinstance(piece, ast.FormattedValue):
                return _parts_from_source_expr(piece.value)
        return None

    sources: list[tuple[Path, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.List):
            elts = node.elts
            for i, elt in enumerate(elts):
                if (
                    isinstance(elt, ast.Constant)
                    and elt.value == "--add-data"
                    and i + 1 < len(elts)
                ):
                    parts = _parts_from_add_data_value(elts[i + 1])
                    if parts is not None:
                        sources.append((_REPO_ROOT.joinpath(*parts), "--add-data", _is_guarded(elts[i + 1])))

        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"DATA_FILES", "datas", "DATAS", "_DATA_FILES"}
            and isinstance(node.value, (ast.List, ast.Tuple))
        ):
            for entry in node.value.elts:
                if isinstance(entry, (ast.Tuple, ast.List)) and entry.elts:
                    parts = _parts_from_source_expr(entry.elts[0])
                    if parts is not None:
                        sources.append(
                            (_REPO_ROOT.joinpath(*parts), node.targets[0].id, _is_guarded(entry.elts[0]))
                        )

    return sources


def test_build_data_sources_exist():
    sources = _bundled_sources()
    assert sources, "no --add-data / DATA_FILES sources parsed from build.py — parser broke?"

    missing = {path: label for path, label, guarded in sources if not guarded and not path.exists()}
    assert not missing, "build.py bundles (unconditionally) data sources that do not exist on disk:\n" + "\n".join(
        f"  {path}  (declared via {label})"
        for path, label in sorted(missing.items(), key=lambda kv: str(kv[0]))
    )


def test_release_checker_files_exist():
    named = [*gen_frozen_resource_manifest.DECLARED_FILES,
             *(suffix.removeprefix("share/cyber-controller/")
               for suffix in verify_distribution_resources.REQUIRED_SUFFIXES)]
    missing = sorted({rel for rel in named if not (_REPO_ROOT / rel).is_file()})
    assert not missing, "release checkers name files that do not exist in the repo:\n" + "\n".join(
        f"  {rel}" for rel in missing
    )


def test_the_wheel_verifier_asks_for_no_more_files_than_the_repo_has():
    assert verify_distribution_resources.MINIMUM_PREFIX_COUNTS, "no folder is counted any more"
    for prefix, minimum in verify_distribution_resources.MINIMUM_PREFIX_COUNTS.items():
        folder = _REPO_ROOT / prefix
        have = sum(1 for path in folder.iterdir() if path.is_file()) if folder.is_dir() else 0
        assert 0 < minimum <= have, (
            f"the wheel verifier asks for {minimum} files under {prefix} and the repo has {have}")
