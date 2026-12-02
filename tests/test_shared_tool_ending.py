"""The engine and tool module share one decision for a flash tool's ending."""

import ast
from pathlib import Path

import pytest

from src.core import flash_core, tool_process
from src.core.flash_engine import FlashEngine


@pytest.mark.parametrize("code,seen_gone,whole", [
    (0, True, None),
    (0, False, None),
    (1, True, None),
    (-1, True, None),
    (tool_process.NOT_STARTED, True, None),
    (tool_process.SILENT, True, None),
    (tool_process.CANCELLED, True, None),
    (tool_process.TIMED_OUT, False, 17),
    (tool_process.OUTPUT_HELD, True, None),
])
def test_engine_uses_the_shared_tool_ending(code, seen_gone, whole):
    shared = flash_core.tool_ended(code, "C:/tools/cli-stand-in.exe",
                                   seen_gone=seen_gone, whole=whole)
    engine = FlashEngine._tool_ended(code, "C:/tools/cli-stand-in.exe", None,
                                     seen_gone=seen_gone, whole=whole)

    assert (engine.ok, engine.message, engine.wrote, engine.stopped) == shared


def test_qflipper_tool_does_not_import_the_engine():
    source = Path("src/core/qflipper_tool.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert not any(isinstance(node, ast.ImportFrom) and node.module == "flash_engine"
                   for node in ast.walk(tree))
