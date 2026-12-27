"""Check every line from esptool on simulated boards against its release table."""

import re

import pytest

from src.core.firmware.backends.esptool import BACKEND
from src.core.flash_core import _plain
from tests.golden.flash.proofs import table

RELEASES = ("5.6.0", "5.3.0", "4.7.0")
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


@pytest.fixture(params=RELEASES)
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
        assert commands(version.before, text) == (set() if old else set(version.commands)), text
        assert commands(version.after_stop, text) == set(version.commands), text
        assert not commands(version.stopped_before, text), text


def test_lock_and_driver_details_follow_the_port_open_error(release):
    version, old = release
    lock = ("([Errno 11] Could not exclusively lock port /dev/ttyUSB0: "
            "[Errno 11] Resource temporarily unavailable)")
    driver = ("(Cannot configure port, something went wrong. Original message: "
              "PermissionError(13, 'A device attached to the system is not functioning.', "
              "None, 31))")
    both = set(version.commands)
    assert commands(version.after_stop, driver) == both
    assert commands(version.after_stop, lock) == (set() if old else both)
    for text in (driver, lock):
        assert commands(version.before, text) == (set() if old else both)


def test_explanations_alone_do_not_establish_a_stop(release):
    version, old = release
    for text in (
        GUIDE, RATE.format(" (--baud)" if old else ""),
        "Probably it is unsupported by this version of esptool.",
    ):
        assert not commands(version.before, text), text
        assert commands(version.after_stop, text) == set(version.commands), text
        assert not commands(version.stopped_before, text), text


def test_detection_including_the_second_attempt(release):
    version, old = release
    for text in (DETECT, OLD_RETRY if old else RETRY):
        assert commands(version.before, text) == set(version.commands)
        assert not commands(version.stopped_before, text)


def test_reconnect_cannot_be_mistaken_for_initial_sync(release):
    version, _ = release
    for text in ("Lost connection, retrying...", "Waiting for the chip to reconnect...."):
        assert not commands(version.before + version.stopped_before + version.after_stop, text)


def test_fatal_prefix_depends_on_the_logger(versions):
    for number in RELEASES:
        version = versions[number]
        for row in version.stopped_before:
            bare = row.example.removeprefix("ERROR: ")
            assert bare.startswith("A fatal error occurred: ")
            assert row.example == ("ERROR: " if number == "5.6.0" else "") + bare
            other = bare if number == "5.6.0" else "ERROR: " + bare
            assert not commands(version.stopped_before, other)


def test_logger_labels_are_uppercase_in_560(versions):
    examples = versions["5.6.0"].proves_nothing
    assert not any(line.startswith(("Note: ", "Warning: ")) for line in examples)
    for label in ("NOTE: ", "WARNING: "):
        assert any(line.startswith(label) for line in examples)


def test_zero_bytes_are_no_evidence_of_writing(release):
    version, _ = release
    for row in version.writing:
        if row.example.startswith("Wrote "):
            zero = re.sub(r"^Wrote [0-9]+", "Wrote 0", row.example)
            assert not commands(version.writing, zero)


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
        rows = version.before + version.stopped_before + version.after_stop
        assert not commands(rows, text), text


RUNS = [run for run in table.simulations() if run.tool == "esptool"]


def test_published_patterns_match_the_evidence(versions):
    if not BACKEND.stages:
        pytest.skip("No esptool version has published patterns yet")
    for number, published in BACKEND.stages.items():
        expected = versions[number].stages()
        assert published.keys() == expected.keys()
        for command, stages in published.items():
            for group in table.GROUPS:
                assert getattr(stages, group) == getattr(expected[command], group)


@pytest.mark.parametrize("number", RELEASES)
def test_runs_cover_each_answer_and_stop(versions, number):
    runs = [run for run in RUNS if run.version == number]
    assert versions[number].commands == (("write_flash", "erase_flash") if number == "4.7.0"
                                         else ("write-flash", "erase-flash"))
    assert {run.answer for run in runs} == {"begun", "not begun", "not told"}
    totals = len(runs), sum(len(run.lines) for run in runs)
    assert totals == {"5.6.0": (21, 289), "5.3.0": (21, 304), "4.7.0": (18, 211)}[number]
    for row in versions[number].stopped_before:
        covered = {run.command for run in runs if run.answer == "not begun"
                   for group, text in run.lines
                   if group == "stopped_before" and re.fullmatch(row.pattern, _plain(text))}
        assert covered == set(row.on), row.example


@pytest.mark.parametrize("run", RUNS, ids=lambda r: f"{r.version}-{r.command}-{r.case}")
def test_each_line_of_the_run(versions, run):
    version = versions[run.version]
    position = "before"
    for index, (expected, raw) in enumerate(run.lines, 1):
        text = _plain(raw)
        groups = [group for group in (position, "writing", "stopped_before")
                  if run.command in commands(getattr(version, group), text)]
        if text in version.proves_nothing:
            groups.append("proves_nothing")
        assert (groups or ["none"]) == [expected], (index, text)
        if "stopped_before" in groups:
            position = "after_stop"
