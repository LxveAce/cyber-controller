"""The lines around a port, sync or chip failure in each supported release."""

import re

import pytest

from tests.golden.flash.proofs import table

GUIDE = ("For troubleshooting steps visit: "
         "https://docs.espressif.com/projects/esptool/en/latest/troubleshooting.html")
DETECT = "Detecting chip type..."
RETRY = DETECT + " Autodetection failed, trying again..."
OLD_RETRY = DETECT + " Unsupported detection protocol, switching and trying again..."
LINUX = "Hint: Try to add user into dialout or uucp group."
OLD_LINUX = "Hint: Try to add user into dialout group: sudo usermod -a -G dialout $USER"
RATE = "Note: Please set a higher baud rate{} if ESP32-C2 doesn't connect (at least 115200 Bd is recommended)."
WRONG = "A fatal error occurred: This chip is ESP32-S3, not ESP32. Wrong chip argument?"
OLD_WRONG = "A fatal error occurred: This chip is ESP32-S3 not ESP32. Wrong --chip argument?"


@pytest.fixture(scope="module")
def versions():
    return table.load(table.ROOT / "proofs/esptool.json").versions


@pytest.fixture(params=["5.6.0", "5.3.0", "4.7.0"])
def release(request, versions):
    return versions[request.param], request.param == "4.7.0"


def commands(rows, text):
    return {cmd for row in rows if re.fullmatch(row.pattern, text) for cmd in row.on}


def test_port_details_only_support_a_stop(release):
    version, old = release
    for text in (
        "(could not open port 'COM7': PermissionError(13, 'Access is denied.', None, 5))",
        "([Errno 2] could not open port /dev/ttyUSB0: [Errno 2] No such file or directory)",
        "Hint: Check if the port is correct and ESP connected",
        "Hint: Check if the port is not used by another task",
        OLD_LINUX if old else LINUX,
    ):
        assert commands(version.before, text) == set(version.commands), text
        assert not commands(version.stopped_before, text), text


def test_erase_explanations_do_not_clear_a_write(release):
    version, old = release
    for text in (
        GUIDE, RATE.format(" (--baud)" if old else ""),
        "Probably it is unsupported by this version of esptool.",
    ):
        assert commands(version.before, text) == {"erase_flash" if old else "erase-flash"}, text
        assert not commands(version.stopped_before, text), text


def test_detection_including_the_second_attempt(release):
    version, old = release
    for text in (DETECT, OLD_RETRY if old else RETRY):
        assert commands(version.before, text) == set(version.commands)
        assert not commands(version.stopped_before, text)


def test_only_initial_connection_can_show_the_wrong_chip_stopped_the_run(release):
    version, old = release
    initial = set(version.commands) if old else {"erase-flash"}
    assert commands(version.before, "Connecting.....") == initial
    assert commands(version.stopped_before, OLD_WRONG if old else WRONG) == initial


def test_first_failure_in_the_open_loop_is_no_final_stop(release):
    version, old = release
    for text in ("Could not open COM7, the port is busy or doesn't exist.",
                 "Retrying failed connection", "Retrying failed connection..."):
        assert commands(version.before, text) == (set() if old else set(version.commands))
        assert not commands(version.stopped_before, text)


def test_unfamiliar_output_or_another_versions_words_keep_the_result_open(release):
    version, old = release
    for text in (
        "(write timed out)", "Hint: Check the connection", GUIDE + "?more", GUIDE[:-1],
        "A serial exception error occurred: Write timeout", "Detecting chip type... ESP32",
        LINUX if old else OLD_LINUX, RETRY if old else OLD_RETRY,
        RATE.format("" if old else " (--baud)"), WRONG if old else OLD_WRONG,
    ):
        assert not commands(version.before + version.stopped_before, text), text
