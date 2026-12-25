"""What the app hands its flash tools is what the record holds.

``tests/golden/flash`` holds the record, a folder for each group of firmware, and
``tests/golden/flash/record.py`` runs its cases and writes it. No test here writes it.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from src.core import flash_core, tool_process
from tests.golden.flash import cases as rules
from tests.golden.flash import record
from tests.golden.flash.cases import Board, Computer, Request, Variant

ROOT = Path(__file__).parent / "golden" / "flash"
FOLDERS = record.folders(ROOT)
MARAUDER = ROOT / "marauder"

each_folder = pytest.mark.parametrize(
    "folder", FOLDERS, ids=[folder.relative_to(ROOT).as_posix() for folder in FOLDERS])


def _first(found: list[str], what: str) -> str:
    return "\n".join([f"{len(found)} {what}", *found[:12]])


@each_folder
@pytest.mark.parametrize("variant", rules.VARIANTS,
                         ids=lambda variant: f"esptool {variant.major}"
                                             + (" packaged" if variant.packaged else ""))
def test_each_case_hands_over_what_the_record_holds(folder: Path, variant: Variant) -> None:
    stored = record.read(folder)[1]
    cases = [case for case in record.cases_of(folder) if case.key in stored]
    listings = record.listings_of(folder, cases)
    found = []
    for case in cases:
        found += record.differences(case.key, rules.as_variant(stored[case.key], variant),
                                    record.run(case, variant, listings[case.listing]))
    assert not found, _first(found, "differences")


@each_folder
def test_the_record_holds_the_cases_of_its_folder(folder: Path) -> None:
    stored, asked = set(record.read(folder)[1]), {case.key for case in record.cases_of(folder)}
    assert not stored - asked, _first(sorted(stored - asked), "cases that cases.json gives no more")
    assert not asked - stored, _first(sorted(asked - stored), "cases the record does not hold")


@each_folder
def test_the_app_finds_the_builds_the_record_holds(folder: Path) -> None:
    now = {profile: sorted(builds) for profile, builds in record.builds_now(folder).items()}
    assert now == record.read(folder)[0]


@each_folder
def test_the_record_is_as_the_command_writes_it(folder: Path) -> None:
    """A record that was edited by hand, or that a merge put together, is not."""
    assert record.text_in(folder) == record.text_of(*record.read(folder))


def test_every_chip_of_the_app_is_a_chip_of_the_cases() -> None:
    assert rules.CHIPS == tuple(flash_core.CHIP_IDS)


# Of one computer, nothing gets into a record.

#: What the app adds to the environment of a tool.
ADDED = {"NO_COLOR", "PYTHONIOENCODING", "PYTHONUNBUFFERED"}


def _strings(said) -> list[str]:
    if isinstance(said, dict):
        return [text for pair in said.items() for one in pair for text in _strings(one)]
    if isinstance(said, list):
        return [text for one in said for text in _strings(one)]
    return [said] if isinstance(said, str) else []


def _of_this_computer(said: dict) -> list[str]:
    """What the record *said* holds of the computer it was made on."""
    def plain(path) -> str:
        return str(path).replace("\\", "/").casefold().rstrip("/")

    folders = {plain(path) for path in (Path.home(), tempfile.gettempdir(), ROOT.parents[2])}
    persons = re.compile(rf"(^|/)(users|home)/|/{re.escape(getpass.getuser().casefold())}(/|$)")
    found = []
    for text in _strings(said):
        path = plain(text)
        # An address and the name of a case have slashes and are no paths.
        if any(folder in path for folder in folders) or (
                "://" not in path and text not in said["cases"] and persons.search(path)):
            found.append(text)
    for handed in said["cases"].values():
        for start in handed.get("starts", ()):
            found += sorted(set(start.get("environment", {})) - ADDED)
    return found


@each_folder
def test_the_record_holds_nothing_of_one_computer(folder: Path) -> None:
    found = _of_this_computer(json.loads(record.text_in(folder)))
    assert not found, _first(found, "texts of one computer")


@pytest.mark.parametrize("text", [
    r"D:\the-home\a.bin", "D:/the-home/a.bin", r"D:\the-temp\a.bin", "D:/the-temp/a.bin",
    r"D:\the-tree\src", "D:/the-tree/src", rf"D:\files\{getpass.getuser()}\a.bin",
    f"/mnt/{getpass.getuser()}/a.bin", r"C:\Users\someone\a.bin", "/home/someone/a.bin",
], ids=[f"{what} {slash}" for what in ("the home", "the temp folder", "the tree", "this person",
                                       "a person") for slash in ("backslashes", "slashes")])
def test_a_path_of_this_computer_is_seen(monkeypatch, text: str) -> None:
    # Off the folders of a person, whose name would give each of them away as well.
    monkeypatch.setattr(Path, "home", lambda: Path("D:/the-home"))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "D:/the-temp")
    monkeypatch.setitem(globals(), "ROOT", Path("D:/the-tree/tests/golden/flash"))
    said = {"builds": {}, "cases": {"one": {"refused": {"message": f"{text} is not there."}}}}
    assert _of_this_computer(said) == [f"{text} is not there."]


def test_another_name_in_the_environment_is_seen() -> None:
    start = {"environment": {"NO_COLOR": "1", "SOME_TOKEN": "secret"}}
    assert _of_this_computer({"builds": {}, "cases": {"one": {"starts": [start]}}}) == [
        "SOME_TOKEN"]


# What a case does not provide for fails it, and is never held for a refusal of the app.


def _a_case(mode: str = "full") -> tuple[rules.Case, rules.Listing]:
    """A build for a board with a boot set of its own, on that board."""
    listing = record.listing_of(MARAUDER, "v1.21.1")
    build = next(build for build in record.builds_of("marauder", listing)
                 if build.chip == "esp32c6")
    return rules.case_of("marauder", "v1.21.1", Board(build.chip, 16),
                         Request(build=build.name, mode=mode)), listing


def _fails(words: str, mode: str = "full") -> None:
    case, listing = _a_case(mode)
    with pytest.raises(record.NotProvidedFor, match=words):
        record.run(case, rules.STORED, listing)


def test_the_case_the_checks_below_use_is_a_good_one() -> None:
    case, listing = _a_case()
    assert record.run(case, rules.STORED, listing).refused is None


@pytest.mark.parametrize("command, words", [
    (flash_core.esptool_argv("version"), "does not provide for esptool version"),
    (flash_core.esptool_argv("--port", "PORTX", "erase_flash"),
     "does not provide for esptool erase_flash"),
    ([sys.executable, "-m", "pip"], "does not provide for a start of -m by <python>"),
    ([str(ROOT / "some-tool"), "--version"], "does not provide for a start of some-tool"),
    (flash_core.esptool_argv("--port", "PORTX", "flash_id", str(ROOT)),
     "holds a path that is none of the case's files"),
], ids=["another command", "an erase", "another module", "a program", "a path"])
def test_a_start_the_case_does_not_name_fails_it(monkeypatch, command: list[str],
                                                 words: str) -> None:
    look = flash_core.read_board

    def and_start_another(port, on_line):
        flash_core._run_stream(tool_process.Command(command, tool_process.Touch.COMPUTER), on_line)
        return look(port, on_line)

    monkeypatch.setattr(flash_core, "read_board", and_start_another)
    _fails(words)


def test_a_tool_that_is_not_handed_the_whole_environment_fails_the_case(monkeypatch) -> None:
    monkeypatch.setattr(flash_core, "_tool_environment", lambda: {"NO_COLOR": "1"})
    _fails("variables of the environment were kept from a tool")


def test_a_fault_of_a_stand_in_is_no_refusal(monkeypatch) -> None:
    monkeypatch.setattr(record._Bench, "_says_what_it_is", lambda _bench: 1 / 0)
    _fails("The stand-in for run failed: ZeroDivisionError")


def test_a_program_started_past_the_runner_fails_the_case(monkeypatch) -> None:
    look = flash_core.read_board

    def and_start_another(port, on_line):
        tool_process.subprocess.Popen(["some-tool"])
        return look(port, on_line)

    monkeypatch.setattr(flash_core, "read_board", and_start_another)
    _fails("started past the runner: some-tool")


def test_an_address_the_case_does_not_serve_fails_it(monkeypatch) -> None:
    case, listing = _a_case()
    answers = record._release_of("marauder", listing).answers
    address = next(address for address in answers if address.endswith(case.request.build))
    monkeypatch.delitem(answers, address)
    _fails(f"serves nothing at {re.escape(address)}")


def test_two_starts_on_one_mark_fail_the_case(monkeypatch) -> None:
    start = flash_core._run_stream

    def twice(command, *args, **how):
        if isinstance(command.touches, tool_process.WriteMark):
            start(command, *args, **how)
        return start(command, *args, **how)

    monkeypatch.setattr(flash_core, "_run_stream", twice)
    _fails("A mark started a tool a second time")


def test_a_file_with_the_bytes_of_another_build_fails_the_case(monkeypatch) -> None:
    case, listing = _a_case("app")
    other = next(file for file in record._release_of("marauder", listing).files
                 if file.role == "app" and case.request.build not in file.names)
    start = flash_core._run_stream

    def with_another_app(command, *args, **how):
        if isinstance(command.touches, tool_process.WriteMark):
            Path(command[-1]).write_bytes(other.body)
        return start(command, *args, **how)

    monkeypatch.setattr(flash_core, "_run_stream", with_another_app)
    _fails(f"{case.request.build} was handed over with the bytes of {min(other.names)}", "app")


def test_a_case_can_name_a_profile_made_for_a_record(tmp_path: Path) -> None:
    """No profile of the app goes to dfu-util, and a record can hold what it is handed."""
    made = tmp_path / "usb-dfu.json"
    made.write_text(json.dumps({"id": "usb_dfu", "name": "USB DFU", "backend": "dfu"}),
                    encoding="utf-8")
    case = rules.case_of(made.as_posix(), "", Board("", None), Request(file="firmware.dfu"),
                         Computer(programs=("dfu-util",)))
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    assert case.key == "usb-dfu/chip not read/full/firmware.dfu/dfu-util"
    assert (handed.starts[0].program, handed.starts[0].args) == (
        ("<dfu-util>",), ("-a", "0", "-D", "<firmware>", "-R"))


def test_what_a_case_put_in_place_is_taken_away(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "mine")
    seams = [(tool_process, "run"), (flash_core, "_OPENER"), (flash_core, "esptool_version"),
             (shutil, "which"), (tempfile, "tempdir")]
    before = [getattr(owner, name) for owner, name in seams]
    environment, profile = dict(os.environ), flash_core.PROFILES["marauder"]
    case, listing = _a_case()
    record.run(case, Variant(5, True), listing)
    assert [getattr(owner, name) for owner, name in seams] == before
    assert dict(os.environ) == environment
    assert flash_core.PROFILES["marauder"] is profile
    assert not hasattr(sys, "frozen")


# Each input that no case of the first folder varies reaches the engine. A record would hold the
# same for each of its values if a stand-in ignored it.


def _unavailable(tool: str) -> str:
    return (f"Nothing was written. This firmware is flashed with {tool}, "
            "which this computer does not have.")


def _found(*programs: str) -> Computer:
    return Computer(programs=programs)


def _set(switch: str, value: str) -> Computer:
    return Computer(switches=((switch, value),))


NORDIC = ("rnode_nrf", Request(file="dfu-package.zip"))
FLIPPER = ("flipper_momentum", Request(file="flipper-package.tgz"))
REALTEK = ("rtl8720", Request(file="bundle"))
#: One of the boards of this firmware that take a UF2 file.
UF2 = ("meshtastic", Request(build="nrf52840", file="firmware.uf2"))
IMAGE_TOOL = "upload_image_tool_windows.exe"
WITH_IMAGE_TOOL = f"<{IMAGE_TOOL}> <folder of the files> PORTX --auto=1 --verbose=1"


def _uf2(drive: str) -> tuple[str, Request]:
    return UF2[0], UF2[1]._replace(uf2_drive=drive)


def _image(name: str, target: str) -> tuple[str, Request]:
    return "pwnagotchi", Request(job="drive", build=name, place=target)


#: The profile and the request, the computer, and what is then handed over, or the refusal.
INPUTS = {
    "adafruit-nrfutil found": (NORDIC, _found("adafruit-nrfutil"), [
        "<adafruit-nrfutil> dfu serial -pkg <package> -p PORTX -b 115200 -fc 0"]),
    "nrfutil found": (NORDIC, _found("nrfutil"), [
        "<nrfutil> dfu usb-serial -pkg <package> -p PORTX"]),
    "neither found": (NORDIC, Computer(), [_unavailable("adafruit-nrfutil")]),
    "no switch for qFlipper": (FLIPPER, Computer(), [
        "Nothing was written. qFlipper-cli, which writes the firmware, was not found on this "
        "computer. Get qFlipper, on the Flipper Zero card of the Dashboard, fetches it."]),
    "CC_QFLIPPER": (FLIPPER, _set("CC_QFLIPPER", "qFlipper-cli"), [
        "<qFlipper-cli> -d 1 firmware <firmware>"]),
    "CC_QFLIPPER_DIR": (FLIPPER, _set("CC_QFLIPPER_DIR", "qFlipper-cli"), [
        "<qFlipper-cli> -d 1 firmware <firmware>"]),
    "no switch for the Realtek tool": (REALTEK, Computer(), [
        _unavailable("the Realtek AmebaD ImageTool")]),
    "CYBERC_AMEBAD_TOOL": (REALTEK, _set("CYBERC_AMEBAD_TOOL", IMAGE_TOOL), [WITH_IMAGE_TOOL]),
    "RTLTOOL_HOME": (REALTEK, _set("RTLTOOL_HOME", IMAGE_TOOL), [WITH_IMAGE_TOOL]),
    "Windows": (UF2, Computer(platform="Windows"), ["firmware.uf2 on E:\\"]),
    "Linux": (UF2, Computer(platform="Linux"), ["firmware.uf2 on /media/someone/BOARD-ONE"]),
    "macOS": (UF2, Computer(platform="Darwin"), ["firmware.uf2 on /Volumes/BOARD-ONE"]),
    "two drives, the second chosen": (_uf2("the second of two"), Computer(), [
        "firmware.uf2 on F:\\"]),
    "two drives, none chosen": (_uf2("two, none chosen"), Computer(), [
        "Nothing was written. More than one board is in bootloader mode: "
        "E:\\ (Model: Stand-in, Board-ID: STAND-IN-0), "
        "F:\\ (Model: Stand-in, Board-ID: STAND-IN-1). Leave one plugged in and flash again."]),
    "the chosen drive is gone": (_uf2("one that is gone"), Computer(), [
        "Nothing was written. The selected UF2 drive is no longer an identified bootloader "
        "drive. Refresh the drive list and choose again."]),
    "no drive": (_uf2("none"), Computer(), [
        "Nothing was written. No board in bootloader mode was found. Put the board in bootloader "
        "mode, so that it shows up as a drive, and flash again."]),
    "one image to one drive": (_image("one.img", "drive one"), Computer(), [
        "one.img on drive one"]),
    "another image": (_image("two.img.xz", "drive one"), Computer(), ["two.img on drive one"]),
    "another drive": (_image("one.img", "drive two"), Computer(), ["one.img on drive two"]),
}
if os.name == "nt":
    # The app fetches qFlipper on Windows alone.
    INPUTS["CC_QFLIPPER_AUTOFETCH"] = (FLIPPER, _set("CC_QFLIPPER_AUTOFETCH", "1"), [
        "<qFlipper-cli.exe> --version", "<qFlipper-cli.exe> -d 1 firmware <firmware>"])


@pytest.mark.parametrize("asked, computer, expected", INPUTS.values(), ids=INPUTS)
def test_each_input_reaches_the_old_path(asked: tuple[str, Request], computer: Computer,
                                         expected: list[str]) -> None:
    """A file of the person's own stands in the place of a listing."""
    profile, request = asked
    case = rules.case_of(profile, "", Board("", None), request, computer)
    handed = record.run(case, rules.STORED, rules.Listing("", ()))
    assert [" ".join(start.program + start.args) for start in handed.starts] + [
        f"{file.name} on {file.place}" for file in handed.files if file.place] + (
        [handed.refused["message"]] if handed.refused else []) == expected


# The command.


def test_a_difference_is_a_path_and_both_values() -> None:
    case, listing = _a_case()
    was = record.run(case, rules.STORED, listing)
    args = list(was.starts[1].args)
    at = args.index("0x0")
    args[at] = "0x2000"
    now = was._replace(starts=(was.starts[0], was.starts[1]._replace(args=tuple(args))))
    assert record.differences("one", was, now) == [
        f"one: starts[1].args[{at}] '0x0' is now '0x2000'"]


@pytest.fixture
def small(tmp_path: Path) -> Path:
    """A folder with one listing of one build and no single case."""
    listing = {"tag": "v1", "repo": "someone/some-firmware",
               "files": [{"name": "esp32_marauder_v1_1_0_20261206_mini.bin"}]}
    (tmp_path / "cases.json").write_text(json.dumps(
        {"listings": {"v1": listing}, "profiles": {"marauder": "v1"}}), encoding="utf-8")
    return tmp_path


def test_a_folder_with_no_record_fails(small: Path) -> None:
    with pytest.raises(record.NoRecord, match="has cases and no record.json"):
        record.cases_of(small)


def test_counting_writes_nothing(small: Path, capsys) -> None:
    assert record.main(["--count", str(small)]) == 0
    assert [path.name for path in small.iterdir()] == ["cases.json"]
    said = capsys.readouterr().out
    assert "'esp32s3', no case" in said
    assert re.search(r"^\d+ cases in all$", said, re.MULTILINE)


@pytest.mark.parametrize("cases, words", [
    ([{"profile": "marauder", "request": {"job": "erase"}}] * 2,
     "more than one case is called marauder/chip not read/erase"),
    ([{"profile": "marauder", "computer": {"network": "slow"}}], "network can not be 'slow'"),
], ids=["one case twice", "a value the app does not have"])
def test_cases_that_cannot_be_meant_are_not_recorded(small: Path, cases: list[dict],
                                                     words: str) -> None:
    (small / "cases.json").write_text(json.dumps({"cases": cases}), encoding="utf-8")
    with pytest.raises(ValueError, match=words):
        record.main([str(small)])
    assert not (small / "record.json").exists()


def test_a_dimension_with_one_value_ends_the_command_with_1(small: Path, monkeypatch,
                                                            capsys) -> None:
    monkeypatch.setitem(rules.DIMENSIONS, "platform", ("Windows",))
    assert record.main([str(small)]) == 1
    assert "One value only is declared for platform" in capsys.readouterr().out
    assert not (small / "record.json").exists()
