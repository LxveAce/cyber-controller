import sys
from unittest.mock import Mock

import pytest

from src.core import flash_core, tool_process


@pytest.fixture
def run(monkeypatch):
    stream = Mock(return_value=7)
    monkeypatch.setattr(flash_core, "_run_stream", stream)
    return stream


@pytest.mark.parametrize("profile, options, baud, files", [
    pytest.param("custom", {"baud": 460800}, "460800", ["0x0", "mine.bin"], id="baud"),
    pytest.param("custom", {"app_offset": "0x20000"}, "921600",
                 ["0x20000", "mine.bin"], id="offset"),
    pytest.param("custom", {"app_offset": "0x10000",
                            "support": {"0x8000": "part.bin", "0x0": "boot.bin"}}, "921600",
                 ["0x8000", "part.bin", "0x0", "boot.bin", "0x10000", "mine.bin"], id="support"),
    pytest.param("custom", {"extra_args": ["--erase-all", "--flash_size", "16MB"]}, "921600",
                 ["--erase-all", "0x0", "mine.bin"], id="extra"),
    pytest.param("custom", {"flash_freq": "40m"}, "921600",
                 ["--flash_freq", "40m", "0x0", "mine.bin"], id="frequency"),
    pytest.param("esp32-div", {}, "921600", ["0x0", "mine.bin"], id="esp32-div"),
])
def test_local_command(run, profile, options, baud, files):
    mark = tool_process._write_mark("local file", lambda: True)
    on_line = Mock()

    result = flash_core.get_profile(profile).flash_local(
        "PORTX", "esp32s3", "mine.bin", on_line, mark=mark, **options)

    assert result == 7
    run.assert_called_once_with([
        sys.executable, "-m", "esptool", "--chip", "esp32s3", "--port", "PORTX", "--baud", baud,
        "--before", "default_reset", "--after", "hard_reset", "write_flash", "-z",
        "--flash_size", "detect", *files,
    ], on_line)
    assert run.call_args.args[0].touches is mark


def test_missing_mark(run):
    with pytest.raises(TypeError, match="missing 1 required keyword-only argument: 'mark'"):
        flash_core.get_profile("custom").flash_local("PORTX", "esp32s3", "mine.bin", print)
    run.assert_not_called()
