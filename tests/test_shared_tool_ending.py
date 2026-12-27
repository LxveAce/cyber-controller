"""The engine and tool module share one decision for a flash tool's ending."""

import ast
from pathlib import Path

import pytest

from src.core import flash_core, tool_process
from src.core.flash_engine import FlashEngine
from tests.golden.flash.endings.tools_jobs import CASES


@pytest.mark.parametrize("job,ending", [
    (job, ending)
    for job in ("cc2538-bsl", "dfu-util", "hackrf-spiflash", "nrfutil", "qflipper", "realtek")
    for ending in ("silent-not-gone", "output-held-not-gone")
] + [("qflipper", "silent-not-gone-no-port"), ("realtek", "timed-out-not-gone")])
def test_unseen_end_leaves_the_board_in_doubt(monkeypatch, tmp_path, job, ending):
    result = CASES[job][ending].drive(monkeypatch, tmp_path)
    name = {
        "cc2538-bsl": "cc2538-bsl",
        "dfu-util": "dfu-util",
        "hackrf-spiflash": "hackrf_spiflash",
        "nrfutil": "adafruit-nrfutil",
        "qflipper": "qFlipper-cli",
        "realtek": "ImageTool.exe",
    }[job]
    if ending.startswith("silent-"):
        reason = f"{name} printed nothing for 10 minutes."
    elif ending == "output-held-not-gone":
        reason = f"Something {name} started kept its output open."
    else:
        reason = "ImageTool.exe ran longer than 5 minutes."
    # qFlipper can take a port even when the user did not select one.
    on_port = job not in ("dfu-util", "hackrf-spiflash")
    warning = tool_process.NOT_SEEN_GONE if on_port else tool_process.NOT_SEEN_END
    assert result.gave["message"] == f"{reason} {warning} What is on the board now is not known."
    assert result.last_said == result.said[-1]
    assert result.last_said[1] == result.gave["message"]
    assert result.gave["wrote"] is None
    assert not result.gave["ok"] and not result.gave["verified"]


def test_unseen_timeout_without_a_known_limit():
    result = flash_core.tool_ended(tool_process.TIMED_OUT, "C:/tools/ImageTool.exe",
                                   seen_gone=False)
    assert result.message == (f"ImageTool.exe ran too long. {tool_process.NOT_SEEN_GONE} "
                              "What is on the board now is not known.")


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
