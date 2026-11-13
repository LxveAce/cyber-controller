"""A tool that writes for a terminal, read through a pipe.

esptool 5 turns its terminal output on from ``TERM`` alone, also when its output is a pipe
(``esptool/logger.py`` of 5.3.0, ``_set_smart_features``). It then ends a stage by printing one
"line up, erase the line" for each line of the stage, with no line end, so the next line it
prints begins with those codes. The next line after a write is ``Wrote N bytes ... at 0x...``.

The child processes here are plain Python: no esptool is started and no port is opened.
"""
from __future__ import annotations

import os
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


def test_what_a_tool_is_told_does_not_change_this_process(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)

    told = flash_core._tool_environment()

    assert (told["NO_COLOR"], told["PYTHONIOENCODING"]) == ("1", "utf-8:replace")
    assert "NO_COLOR" not in os.environ and "PYTHONIOENCODING" not in os.environ


def test_a_tool_written_in_python_is_told_the_encoding_its_output_is_read_in():
    """esptool 5 prints the path of each file it writes. A letter in a folder's name that the
    system's code page does not have used to raise in the middle of the reading, and the
    handler then killed esptool as its first region began."""
    lines = _run("import sys; print(sys.stdout.encoding.lower(), chr(321) + 'ukasz', chr(1048))")

    assert lines[1] == "utf-8 \u0141ukasz \u0418"


def test_bytes_that_are_no_text_do_not_stop_the_reading():
    """A tool that is not written in Python prints in a code page of its own."""
    code = ("import sys; out = sys.stdout.buffer; "
            "out.write(b'Writing C:/Users/\\x81ngel/fw.bin at 0x1000\\n'); "
            "out.write(b'Hash of data verified.\\n')")

    lines = _run(code)

    assert lines[1].startswith("Writing C:/Users/") and lines[1].endswith("ngel/fw.bin at 0x1000")
    assert lines[2] == "Hash of data verified."


@pytest.mark.parametrize("code", ["\x1b[?25l", "\x1b[?25h", "\x1b[?2004h", "\x1b[38;5;208m",
                                  "\x1b[1;31m", "\x1b[0m", "\x1b[2K", "\x1b[1A", "\x1b[K",
                                  "\x1b[10;20H", "\x1b[ q"])
def test_every_shape_of_a_terminal_code_is_taken_out(code):
    """A code is ESC, a bracket, numbers with ; and ? between them, and one letter. Hiding the
    cursor while a bar is drawn is one with a question mark."""
    assert flash_core._plain(code + WROTE + code) == WROTE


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
