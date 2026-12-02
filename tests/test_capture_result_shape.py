"""Owned capture outcomes keep the tree observation beside their output."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from src.core import tool_process


def _capture_call(node: ast.AST, path: Path) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    return (isinstance(fn, ast.Attribute) and fn.attr == "capture"
            and isinstance(fn.value, ast.Name) and fn.value.id == "tool_process"
            or path.name == "crack_pipeline.py" and isinstance(fn, ast.Name)
            and fn.id == "_run_tool")


def _captures_in(function: ast.FunctionDef, path: Path) -> set[str]:
    names = {arg.arg for arg in function.args.args
             if isinstance(arg.annotation, ast.Attribute)
             and arg.annotation.attr == "CaptureResult"}
    if path.name == "crack_pipeline.py" and function.name == "_tool_end":
        names.add("result")
    for node in ast.walk(function):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            if _capture_call(value, path) or isinstance(value, ast.Name) and value.id in names:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names.update(target.id for target in targets if isinstance(target, ast.Name))
    return names


def test_owned_capture_results_are_never_unpacked_or_indexed_under_src():
    root = Path(__file__).resolve().parents[1] / "src"
    bad = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
            names = _captures_in(function, path)
            for node in ast.walk(function):
                if isinstance(node, (ast.Assign, ast.AnnAssign)):
                    value = node.value
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if (_capture_call(value, path) or isinstance(value, ast.Name)
                            and value.id in names):
                        if any(isinstance(target, (ast.Tuple, ast.List)) for target in targets):
                            bad.append(f"{path.relative_to(root)}:{node.lineno} unpack")
                elif isinstance(node, ast.Subscript):
                    if (_capture_call(node.value, path) or isinstance(node.value, ast.Name)
                            and node.value.id in names) and isinstance(node.slice, ast.Constant):
                        if isinstance(node.slice.value, int):
                            bad.append(f"{path.relative_to(root)}:{node.lineno} index")
    assert bad == []


def test_capture_result_does_not_offer_a_triple_view():
    result = tool_process.CaptureResult(0, "out", "err", False)
    with pytest.raises(TypeError):
        tuple(result)
