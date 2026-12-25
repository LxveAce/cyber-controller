"""A process exit code must not be mistaken for a runner decision."""

import ast
from pathlib import Path

import pytest

from src.core import cyd_detect, tool_process
from src.core.backends import adb_backend, rtl8720_backend

ANSWERS = {"NOT_STARTED", "SILENT", "CANCELLED", "TIMED_OUT"}


def test_no_source_compares_runner_answers_by_value():
    root = Path(__file__).resolve().parents[1] / "src"
    found = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Compare):
                continue
            values = [node.left, *node.comparators]
            if not any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
                continue
            if any(isinstance(value, ast.Attribute)
                   and isinstance(value.value, ast.Name)
                   and value.value.id == "tool_process" and value.attr in ANSWERS
                   for value in values):
                found.append(f"{path.relative_to(root)}:{node.lineno}")
    assert found == []


@pytest.mark.parametrize("module,call", [
    (rtl8720_backend, lambda lines: rtl8720_backend._run_stream(["tool"], lines.append, 10)),
    (adb_backend, lambda lines: adb_backend._run_adb(["adb"], lines.append)),
])
def test_signal_exit_is_not_a_runner_timeout(monkeypatch, module, call):
    monkeypatch.setattr(module.tool_process, "run", lambda argv, on_line, **kw: -3)
    lines = []
    call(lines)
    assert not any("timed out" in line for line in lines)


@pytest.mark.parametrize("code", [-3, -2])
def test_probe_signal_exit_is_not_a_runner_decision(monkeypatch, code):
    monkeypatch.setattr(cyd_detect.tool_process, "run", lambda argv, on_line, **kw: code)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    with pytest.raises(RuntimeError) as error:
        cyd_detect._flash_probe("PORT-OF-A-TEST", tool_process._write_mark("a write of the test", lambda: True))
    assert "timed out" not in str(error.value)
    assert "cancelled" not in str(error.value)
