"""Windowed PyInstaller builds can leave stdout and stderr unset. The dispatcher must supply
working streams so progress output cannot obscure the actual result.
"""

from __future__ import annotations

import sys
import types


def _fake_esptool(monkeypatch, recorder=None):
    """Write progress to both streams as esptool does."""
    def _main(argv):
        if recorder is not None:
            recorder["argv"] = argv
            recorder["stdout_none"] = sys.stdout is None
        print(".", end="", flush=True)   # the exact call that raised OSError [Errno 22]
        print("Chip is ESP32")
        sys.stderr.write("connecting...\n")
        sys.stderr.flush()
        return 0
    fake = types.ModuleType("esptool")
    fake.main = _main
    monkeypatch.setitem(sys.modules, "esptool", fake)


def test_dispatcher_survives_none_stdout(monkeypatch):
    import src.app as app
    rec = {}
    _fake_esptool(monkeypatch, rec)
    saved = (sys.stdout, sys.stderr)
    try:
        sys.stdout = None   # windowed frozen build: no console
        sys.stderr = None
        rc = app.main(["--_run-esptool", "write_flash", "0x0", "fw.bin"])
    finally:
        sys.stdout, sys.stderr = saved
    assert rc == 0
    assert rec["argv"] == ["write_flash", "0x0", "fw.bin"]
    # esptool saw a usable stream, not None -> its progress print() could not have crashed.
    assert rec["stdout_none"] is False


def test_dispatcher_leaves_esptool_argv_intact(monkeypatch):
    import src.app as app
    rec = {}
    _fake_esptool(monkeypatch, rec)
    saved = (sys.stdout, sys.stderr)
    try:
        rc = app.main(["--_run-esptool", "--chip", "esp32", "--port", "COM7", "chip_id"])
    finally:
        sys.stdout, sys.stderr = saved
    assert rc == 0
    assert rec["argv"] == ["--chip", "esp32", "--port", "COM7", "chip_id"]


# A packaged build shows a traceback in a dialog and waits for a click, so the flash that failed
# never came back. The esptool command itself catches its errors; the app has to run it that way.

import pytest  # noqa: E402


def _command_that(monkeypatch, does):
    fake = types.ModuleType("esptool")
    fake.main = lambda argv=None: pytest.fail("the bare function was called, not the command")
    fake._main = does
    monkeypatch.setitem(sys.modules, "esptool", fake)


def test_the_bundled_esptool_is_run_as_its_command_with_the_arguments(monkeypatch):
    import src.app as app
    seen = {}
    _command_that(monkeypatch, lambda: seen.update(argv=sys.argv[1:]))
    before = list(sys.argv)

    assert app.main(["--_run-esptool", "--port", "COM7", "chip-id"]) == 0
    assert seen["argv"] == ["--port", "COM7", "chip-id"]
    assert sys.argv == before, "the arguments of this process were left changed"


@pytest.mark.parametrize("code, expected", [(2, 2), (0, 0), (None, 0), ("no such port", 1)])
def test_the_exit_code_of_the_command_is_returned(monkeypatch, capsys, code, expected):
    import src.app as app
    _command_that(monkeypatch, lambda: sys.exit(code))

    assert app.main(["--_run-esptool", "chip-id"]) == expected
    if isinstance(code, str):
        assert code in capsys.readouterr().out


def test_an_error_the_command_does_not_catch_still_ends_with_a_line(monkeypatch, capsys):
    import src.app as app

    def breaks():
        raise RuntimeError("the stub answered with nothing")

    _command_that(monkeypatch, breaks)

    assert app.main(["--_run-esptool", "write-flash", "0x0", "fw.bin"]) == 2
    assert ("A fatal error occurred: RuntimeError: the stub answered with nothing"
            in capsys.readouterr().out)


def test_the_real_esptool_fails_on_a_file_that_is_no_image_with_its_own_line(monkeypatch,
                                                                             tmp_path, capsys):
    # image-info reads a file without opening a port.
    import src.app as app
    pytest.importorskip("esptool")
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    not_an_image = tmp_path / "not-an-image.bin"
    not_an_image.write_bytes(b"this is not a firmware image\n" * 64)

    code = app.main(["--_run-esptool", "image-info", str(not_an_image)])

    said = capsys.readouterr()
    assert code == 2, said
    assert "A fatal error occurred" in said.out + said.err

