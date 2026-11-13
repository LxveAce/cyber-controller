"""The suite's guard against esptool on a real serial port (``tests/conftest.py``).

esptool resets the board on the port it is given and writes to it when told to, and with no
port given it tries every port there is. No test may start it so. These tests start no esptool:
the guard refuses before a process exists.
"""
from __future__ import annotations

import subprocess
import sys

import pytest
from conftest import esptool_on_a_port, refusing_device_tools

flash_core = pytest.importorskip("src.core.flash_core")
#: The only port a command of these tests names when it is handed to a real start. Should the
#: guard ever fail, esptool finds no such port and ends. No name a real port can have is used.
PORT = "NO-SUCH-PORT-FOR-A-TEST"


@pytest.mark.parametrize("command, is_one", [
    ([sys.executable, "-m", "esptool", "--port", "COM5", "chip_id"], True),
    ([sys.executable, "-m", "esptool", "--chip", "esp32", "-p", "COM5", "erase_flash"], True),
    (["CyberController.exe", "--_run-esptool", "--port", "COM5", "write_flash", "0x0", "a.bin"],
     True),
    (["esptool.py", "--port", "/dev/ttyUSB0", "flash_id"], True),
    (["C:/tools/esptool.exe", "--port", "COM7", "read_mac"], True),
    ("python -m esptool --port COM5 flash_id", True),
    ([sys.executable, "-m", "esptool", "chip_id"], True),
    ([sys.executable, "-m", "esptool"], True),
    (["esptool", "--chip", "esp32", "erase_flash"], True),
    (["CyberController.exe", "--_run-esptool", "flash_id"], True),
    ([sys.executable, "-m", "esptool", "version"], False),
    ([sys.executable, "-m", "esptool", "--help"], False),
    (["esptool.exe", "-h"], False),
    (["CyberController.exe", "--_run-esptool", "version"], False),
    ([sys.executable, "-m", "pip", "--port", "x"], False),
    ([sys.executable, "-c", "print('esptool --port COM5')"], False),
    (["git", "status"], False),
    # Tools the guard refuses too, and that are not esptool.
    (["adb", "devices"], False),
    (["dfu-util", "-D", "fw.bin"], False),
    ([], False),
])
def test_which_commands_start_esptool_where_it_can_open_a_port(command, is_one):
    assert esptool_on_a_port(command) is is_one


def test_the_one_esptool_command_the_app_runs_without_a_board_is_let_through():
    """``esptool_available`` asks for the version, to see whether the tool is there."""
    assert not esptool_on_a_port(flash_core.esptool_argv("version"))


def test_the_app_builds_the_commands_the_guard_knows(monkeypatch):
    """Every esptool command of the app comes out of one function. Both of its shapes are
    known to the guard: the one of a source run and the one of a packaged build."""
    assert esptool_on_a_port(flash_core.esptool_argv("--port", PORT, "chip_id"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    packaged = flash_core.esptool_argv("--port", PORT, "chip_id")
    assert "--_run-esptool" in packaged and esptool_on_a_port(packaged)


def test_a_start_of_esptool_on_a_port_is_refused(_no_tool_near_a_device):
    """The one test that is meant to try. It takes back what the guard noted, or the guard
    would fail it."""
    refused, lines = _no_tool_near_a_device, []

    code = flash_core._run_stream(flash_core.esptool_argv("--port", PORT, "chip_id"), lines.append)

    assert code == 127, "the start is refused the way a missing program is"
    assert any("does not start esptool near a device" in line for line in lines)
    with pytest.raises(FileNotFoundError):
        subprocess.run(flash_core.esptool_argv("--port", PORT, "flash_id"), capture_output=True)
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(f"python -m esptool --port {PORT} flash_id")
    assert len(refused) == 3 and all(PORT in command for command in refused)
    assert refused[2] == f"python -m esptool --port {PORT} flash_id"
    refused.clear()


def test_a_test_that_tried_fails_when_it_ends():
    """The guard, driven by hand: what it noted makes its end an assertion that fails."""
    guard = refusing_device_tools()
    refused = next(guard)
    with pytest.raises(FileNotFoundError):
        subprocess.Popen(flash_core.esptool_argv("--port", PORT, "erase_flash"))

    with pytest.raises(AssertionError) as failed:
        next(guard)

    assert str(failed.value).startswith("the test started a tool that reaches a device: ")
    assert f"--port {PORT} erase_flash" in str(failed.value)
    assert len(refused) == 1


def test_a_test_that_did_not_try_ends_well():
    guard = refusing_device_tools()
    assert next(guard) == []
    subprocess.run([sys.executable, "-c", "pass"], check=True)

    with pytest.raises(StopIteration):
        next(guard)


def test_other_programs_start_as_always():
    ran = subprocess.run([sys.executable, "-c", "print('started')"], capture_output=True, text=True)

    assert ran.returncode == 0 and ran.stdout.strip() == "started"
    assert isinstance(subprocess.Popen, type), (
        "the guard has to stay a class: other code makes subclasses of Popen")
