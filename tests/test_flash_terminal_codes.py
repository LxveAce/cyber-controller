"""A tool that writes for a terminal, read through a pipe.

esptool 5 turns its terminal output on from ``TERM`` alone, also when its output is a pipe
(``esptool/logger.py`` of 5.3.0, ``_set_smart_features``). It then ends a stage by printing one
"line up, erase the line" for each line of the stage, with no line end, so the next line it
prints begins with those codes. The next line after a write is ``Wrote N bytes ... at 0x...``.

The child processes here are plain Python: no esptool is started and no port is opened.
"""
from __future__ import annotations

import sys

import pytest

flash_core = pytest.importorskip("src.core.flash_core")

#: One line up, erase the line: what esptool 5.3.0 prints when a stage ends, once for each line.
TAKEN_BACK = "\x1b[1A\x1b[2K"
WROTE = "Wrote 1052672 bytes (642318 compressed) at 0x00010000 in 9.6 seconds (877.2 kbit/s)."


def _run(code: str) -> list[str]:
    lines: list[str] = []
    assert flash_core._run_stream([sys.executable, "-c", code], lines.append) == 0
    return lines


def test_the_codes_of_a_terminal_do_not_reach_what_is_read():
    code = ("import sys; up = chr(27) + '[1A' + chr(27) + '[2K'; "
            "sys.stdout.write(up + up + 'Wrote 16 bytes at 0x00008000 in 0.1 seconds.\\n'); "
            "sys.stdout.write(chr(27) + '[0;33mWarning:' + chr(27) + '[0m odd\\n')")

    lines = _run(code)

    assert lines[1:3] == ["Wrote 16 bytes at 0x00008000 in 0.1 seconds.", "Warning: odd"]


def test_a_tool_is_told_that_nobody_watches_a_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)

    lines = _run("import os; print(os.environ.get('NO_COLOR'), os.environ.get('TERM'))")

    assert lines[1] == "1 xterm-256color", "the rest of the environment is handed on as it is"


def test_a_plain_line_is_left_as_it_is():
    assert flash_core._plain(WROTE) == WROTE
    assert flash_core._plain("Writing at 0x00010000 [=>      ]   3.0% 32768/1052672 bytes...") == (
        "Writing at 0x00010000 [=>      ]   3.0% 32768/1052672 bytes...")
    assert flash_core._plain("") == ""


@pytest.mark.parametrize("line", [TAKEN_BACK + WROTE, TAKEN_BACK * 3 + WROTE,
                                  "\x1b[K" + WROTE, "\r\x1b[K" + WROTE])
def test_a_region_written_behind_cursor_codes_is_counted_and_verified(line):
    regions = flash_core.WrittenRegions()

    regions.line(line)
    regions.line(TAKEN_BACK + "Hash of data verified.")

    assert (regions.count, regions.verified) == (1, True)


def test_a_chip_stated_behind_cursor_codes_is_read():
    lines = [TAKEN_BACK + "Detecting chip type... ESP32-S3",
             "Chip type:          ESP32-S3 (QFN56) (revision v0.2)"]

    assert flash_core._chip_said(lines) == "esp32s3"
    assert flash_core._chip_said([TAKEN_BACK + "Chip type:          ESP32-C3 (QFN32)"]) == "esp32c3"
