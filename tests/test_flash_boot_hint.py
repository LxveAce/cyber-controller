"""_run_stream appends a hold-BOOT recovery hint when — and only when — an esptool run fails because the
chip never entered download mode. That "Wrong boot mode / Failed to connect" case is the single most common
flashing snag on CP210x/CH340 boards that don't auto-reset, and the raw esptool error doesn't say what to do.

Hermetic: drives _run_stream with a plain Python subprocess (no esptool, no serial, no hardware).
"""

from __future__ import annotations

import sys

import pytest

flash_core = pytest.importorskip("src.core.flash_core")
from src.core import tool_process  # noqa: E402


def _run(argv):
    lines: list[str] = []
    rc = flash_core._run_stream(argv, lines.append)
    return rc, lines


def _has_hint(lines):
    return any("[hint]" in ln and "boot" in ln.lower() for ln in lines)


def test_hint_on_download_mode_failure():
    argv = [sys.executable, "-c",
            "import sys; print('A fatal error occurred: Failed to connect to ESP32: "
            "Wrong boot mode detected (0x13); perhaps a reset is needed?'); sys.exit(2)"]
    rc, lines = _run(argv)
    assert rc == 2
    assert _has_hint(lines), f"expected a hold-BOOT hint, got: {lines}"


def test_no_hint_on_success():
    argv = [sys.executable, "-c", "print('Hash of data verified.')"]
    rc, lines = _run(argv)
    assert rc == 0
    assert not _has_hint(lines)


# What esptool says when it cannot restart an ESP32-S2 or S3 over the chip's own USB. 4.7.0
# prints it and ends with 1 (targets/esp32s2.py:269-277). 4.8.1 ends with it as the word of
# its SystemExit, which goes to the error stream (the same function of the same file).
WORDS = ("ESP32-S2FH4 chip was placed into download mode using GPIO0.\\n"
         "esptool.py can not exit the download mode over USB. To run the app, reset the chip "
         "manually.\\nTo suppress this note, set --after option to 'no_reset'.")
PRINTS = 'print("WARNING: ' + WORDS + '")'
NOTE = ("[note] The work is done. esptool could not restart the board over its USB port. "
        "Press the board's reset button to start it.")


@pytest.mark.parametrize("prefix, chip", [("WARNING:", "esp32s2"), ("Error:", "esp32s3")],
                         ids=["as esptool 4.7 says it", "as esptool 4.8 says it"])
def test_a_flash_that_esptool_could_not_restart_the_board_after_is_a_flash_that_was_done(
        monkeypatch, prefix, chip):
    """esptool 4.7 and 4.8 end with 1 here, after "Hash of data verified." The app read a
    complete flash of an S2 or S3 over the chip's own USB as done."""
    monkeypatch.setattr(flash_core, "_warn_esptool_version_once", lambda _on_line: None)

    def tool(_argv, on_line, *, echo, **_kwargs):
        on_line(tool_process.CommandEcho(echo))
        on_line("Wrote 7 bytes at 0x00001000 in 0.1 seconds.")
        on_line("Hash of data verified.")
        on_line(f"{prefix} ESP32-S2FH4 chip was placed into download mode using GPIO0.")
        on_line("esptool.py can not exit the download mode over USB. To run the app, reset the "
                "chip manually.")
        on_line("To suppress this note, set --after option to 'no_reset'.")
        return 1

    monkeypatch.setattr(tool_process, "run", tool)
    rc, lines = _run(["python", "-m", "esptool", "--chip", chip, "write_flash", "0x1000",
                      "firmware.bin"])

    assert rc == 0
    assert lines[-2:] == ["[exit 1]", NOTE]
    assert "Hash of data verified." in lines
    assert ("esptool.py can not exit the download mode over USB. To run the app, reset the chip "
            "manually.") in lines
    assert not _has_hint(lines)


@pytest.mark.parametrize("code, said", [
    ("import sys; print('A fatal error occurred: no such thing'); sys.exit(1)", 1),
    (PRINTS + "; raise SystemExit(2)", 2),
    (PRINTS, 0),
], ids=["an exit of 1 for another reason", "the same words and another exit",
        "the same words and a good exit"])
def test_no_other_exit_is_taken_for_work_that_was_done(code, said):
    rc, lines = _run([sys.executable, "-c", code])

    assert rc == said and NOTE not in lines


def test_no_hint_on_unrelated_failure():
    # A verify/flash-size failure is NOT a download-mode problem — the hint would be misleading noise.
    argv = [sys.executable, "-c",
            "import sys; print('A fatal error occurred: MD5 of file does not match data in flash!'); sys.exit(2)"]
    rc, lines = _run(argv)
    assert rc == 2
    assert not _has_hint(lines)


def test_a_reset_phrase_in_a_non_esptool_argument_does_not_change_its_exit(monkeypatch):
    def failed(_argv, on_line, *, echo, **_kwargs):
        on_line(echo)
        on_line("Wrote 7 bytes at 0x00001000 in 0.1 seconds.")
        on_line("Hash of data verified.")
        on_line("esptool.py can not exit the download mode over USB. To run the app, reset the "
                "chip manually.")
        return 1

    monkeypatch.setattr(tool_process, "run", failed)
    code, _lines = _run(["fake-flasher", "can not exit the download mode over USB.dfu"])
    assert code == 1


USB_RESET_LINE = (
    "esptool.py can not exit the download mode over USB. "
    "To run the app, reset the chip manually."
)


@pytest.mark.parametrize("chip, command, output, expected", [
    ("esp32s2", "write_flash", [
        "Wrote 7 bytes at 0x00001000 in 0.1 seconds.", "Hash of data verified.",
        USB_RESET_LINE,
    ], 0),
    ("esp32s3", "write_flash", [
        USB_RESET_LINE,
        "Wrote 7 bytes at 0x00001000 in 0.1 seconds.", "Hash of data verified."
    ], 1),
    ("esp32", "write_flash", [
        "Wrote 7 bytes at 0x00001000 in 0.1 seconds.", "Hash of data verified.",
        USB_RESET_LINE,
    ], 1),
    ("esp32s2", "read_flash", [
        "Wrote 7 bytes at 0x00001000 in 0.1 seconds.", "Hash of data verified.",
        USB_RESET_LINE,
    ], 1),
    ("esp32s2", "write_flash", [
        "Wrote 7 bytes at 0x00001000 in 0.1 seconds.", "Hash of data verified.",
        tool_process.CommandEcho(USB_RESET_LINE),
    ], 1),
])
def test_only_a_verified_s2_or_s3_write_can_complete_at_usb_reset(
        monkeypatch, chip, command, output, expected):
    monkeypatch.setattr(flash_core, "_warn_esptool_version_once", lambda _on_line: None)

    def tool(_argv, on_line, *, echo, **_kwargs):
        on_line(tool_process.CommandEcho(echo))
        for line in output:
            on_line(line)
        return 1

    monkeypatch.setattr(tool_process, "run", tool)
    code, _lines = _run(["python", "-m", "esptool", "--chip", chip, command])
    assert code == expected
