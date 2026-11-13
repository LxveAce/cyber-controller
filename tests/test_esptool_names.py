"""The names the app hands esptool, by the version that is installed.

esptool 5 renamed its commands, three of its options and its ways to reset: an underscore
became a dash. It still takes the old names and prints a warning for each one
(``esptool/cli_util.py`` of 5.3.0: ``Group.get_command``, ``DEPRECATED_OPTIONS`` and
``ResetModeType``). esptool 4.7 knows only the old names. The app writes the old names
everywhere, and the one function that builds every esptool command, ``flash_core.esptool_argv``,
hands esptool 5 its own.

No esptool is started and no port is opened.
"""
from __future__ import annotations

import sys

import conftest
import pytest

flash_core = pytest.importorskip("src.core.flash_core")
PORT = "PORT-OF-A-TEST"
WRITE = ("--chip", "esp32", "--port", PORT, "--baud", "921600", "--before", "default_reset",
         "--after", "hard_reset", "write_flash", "-z", "--flash_size", "detect", "--erase-all",
         "0x0", "C:/my_fw/app_v1.bin")
WRITE_5 = ["--chip", "esp32", "--port", PORT, "--baud", "921600", "--before", "default-reset",
           "--after", "hard-reset", "write-flash", "-z", "--flash-size", "detect", "--erase-all",
           "0x0", "C:/my_fw/app_v1.bin"]


@pytest.fixture
def esptool_5(monkeypatch):
    monkeypatch.setattr(flash_core, "esptool_major", lambda: 5)


def words(*args) -> list:
    """What esptool is handed, without the Python and the module that start it."""
    command = flash_core.esptool_argv(*args)
    assert command[:3] == [sys.executable, "-m", "esptool"]
    return command[3:]


def test_esptool_4_is_handed_the_names_the_app_writes():
    assert words(*WRITE) == list(WRITE)


def test_esptool_5_is_handed_its_own_names(esptool_5):
    assert words(*WRITE) == WRITE_5


@pytest.mark.parametrize("major, named", [(4, list(WRITE)), (5, WRITE_5), (6, WRITE_5),
                                          (None, list(WRITE)), (0, list(WRITE)), (3, list(WRITE))])
def test_the_names_go_by_the_first_number_of_the_version(monkeypatch, major, named):
    """Where the version cannot be learned the old names are kept: every esptool from 4.7 to 5
    takes them."""
    monkeypatch.setattr(flash_core, "esptool_major", lambda: major)

    assert words(*WRITE) == named


@pytest.mark.parametrize("old, new", [
    ("chip_id", "chip-id"), ("flash_id", "flash-id"), ("erase_flash", "erase-flash"),
    ("write_flash", "write-flash"), ("read_flash", "read-flash"), ("verify_flash", "verify-flash"),
    ("version", "version"),
])
def test_every_command_the_app_asks_for_has_its_name_in_5(esptool_5, old, new):
    assert words("--port", PORT, old) == ["--port", PORT, new]
    assert words(old) == [new]


@pytest.mark.parametrize("old, new", [
    (("--flash_size", "detect"), ["--flash-size", "detect"]),
    (("--flash_size=16MB",), ["--flash-size=16MB"]),
    (("--flash_mode", "dio"), ["--flash-mode", "dio"]),
    (("--flash_freq", "40m"), ["--flash-freq", "40m"]),
    (("--flash_freq=80m", "--flash_mode=qio"), ["--flash-freq=80m", "--flash-mode=qio"]),
    (("--erase-all", "-z", "-e"), ["--erase-all", "-z", "-e"]),
    (("--flash-size", "keep"), ["--flash-size", "keep"]),
    (("--some_other_option", "a_value=b_c"), ["--some_other_option", "a_value=b_c"]),
])
def test_the_three_options_have_their_names_in_5_and_no_other_word_is_touched(esptool_5, old, new):
    assert words("write_flash", *old) == ["write-flash", *new]


@pytest.mark.parametrize("option, old, new", [
    ("--before", "default_reset", "default-reset"),
    ("--before", "no_reset_no_sync", "no-reset-no-sync"),
    ("--before", "usb_reset", "usb-reset"), ("--after", "hard_reset", "hard-reset"),
    ("--after", "no_reset_stub", "no-reset-stub"), ("-a", "soft_reset", "soft-reset"),
    ("--after", "watchdog-reset", "watchdog-reset"),
])
def test_a_way_to_reset_is_turned_the_way_esptool_turns_it(esptool_5, option, old, new):
    assert words(option, old, "flash_id") == [option, new, "flash-id"]


@pytest.mark.parametrize("option", ["--port", "-p", "--chip", "-c", "--baud", "-b"])
@pytest.mark.parametrize("value", ["flash_id", "write_flash", "default_reset", "--flash_size"])
def test_a_word_that_follows_the_port_the_chip_or_the_baud_is_left_as_it_is(
        esptool_5, option, value):
    """A port can be called anything, a command's name among it."""
    assert words(option, value, "flash_id") == [option, value, "flash-id"]


def test_only_the_first_word_that_is_a_command_is_one(esptool_5):
    """What follows a command is for the command: an address, a file, an option."""
    assert words("--port", PORT, "write_flash", "0x0", "write_flash", "0x1000", "flash_id") == [
        "--port", PORT, "write-flash", "0x0", "write_flash", "0x1000", "flash_id"]


def test_an_option_at_the_end_with_nothing_after_it_is_kept(esptool_5):
    assert words("flash_id", "--port") == ["flash-id", "--port"]
    assert words("--after") == ["--after"]


def test_a_word_that_is_no_text_is_handed_on_as_text(esptool_5):
    assert words("--baud", 921600, "flash_id") == ["--baud", "921600", "flash-id"]


def test_a_packaged_build_hands_its_own_esptool_the_same_names(esptool_5, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert flash_core.esptool_argv("--port", PORT, "flash_id") == [
        sys.executable, "--_run-esptool", "--port", PORT, "flash-id"]


# -- which esptool is installed --------------------------------------------------------------------

@pytest.mark.parametrize("version, major", [
    ("5.3.0", 5), ("5.6.0", 5), ("4.7.0", 4), ("4.11.0", 4), ("6.0.0", 6), ("5", 5),
    ("5.3.0+dev1", 5), ("10.1", 10), (None, None), ("", None), ("five", None), ("v5.3.0", None),
])
def test_the_first_number_of_the_installed_version(monkeypatch, _esptool_of_the_old_names,
                                                   version, major):
    monkeypatch.setattr(flash_core, "esptool_version", lambda: version)

    assert _esptool_of_the_old_names() == major


def test_every_test_sees_an_esptool_4_whatever_is_installed(_esptool_of_the_old_names):
    """The fixture of ``tests/conftest.py``. It gives back the question it stands in for."""
    assert flash_core.esptool_major() == 4
    assert _esptool_of_the_old_names.__name__ == "esptool_major"
    assert _esptool_of_the_old_names() in (None, 4, 5, 6), "what this machine has"


# -- the commands the app builds, as esptool 5 gets them -----------------------------------------

@pytest.fixture
def ran(monkeypatch):
    """Stand in for the tool, and give the commands it was started with."""
    commands: list = []

    def run_stream(argv, on_line):
        commands.append(list(argv[3:]))
        on_line("Detecting chip type... ESP32-S3")
        on_line("Detected flash size: 8MB")
        return 0

    monkeypatch.setattr(flash_core, "_run_stream", run_stream)
    return commands


def test_the_reading_of_a_board_asks_esptool_5_by_its_name(esptool_5, ran):
    assert flash_core.read_board(PORT, lambda line: None) == flash_core.Board("esp32s3", 8)
    assert flash_core.detect_chip(PORT, lambda line: None) == "esp32s3"
    flash_core.erase(PORT, "esp32s3", lambda line: None)

    assert ran == [["--port", PORT, "flash-id"], ["--port", PORT, "chip-id"],
                   ["--chip", "esp32s3", "--port", PORT, "erase-flash"]]


def test_the_suites_guard_knows_esptool_by_either_name(esptool_5):
    """The guard reads what esptool is asked. It lets a question for the version through and
    nothing else, under the old names and the new."""
    assert conftest.esptool_on_a_port(flash_core.esptool_argv("--port", PORT, "flash_id"))
    assert conftest.esptool_on_a_port(flash_core.esptool_argv("--port", PORT, "write_flash", "0x0"))
    assert not conftest.esptool_on_a_port(flash_core.esptool_argv("version"))
