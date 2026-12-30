"""Which build is chosen where no board is named and the tool cannot ask the board what it is.

A build that is one board's own is neither written nor offered for a board that nobody named. What
is said of it is held to the record of the old path (``tests/golden/flash/tools``). The choice is
asked by itself, since the tools of these firmwares have no plan function to come to it through.
"""
from __future__ import annotations

import collections
import re
from functools import cache
from pathlib import Path

import pytest

from src.core import profile_loader
from src.core.firmware import convert, registry
from src.core.firmware.backend import NoOptions, options_of
from src.core.firmware.outcome import Refused
from src.core.firmware.plan import Build, Release, _choose, kept_as
from src.core.firmware.schema import (
    AssetMatch,
    Board,
    GithubRelease,
    How,
    Pattern,
    Profile,
    ProfileId,
)
from tests.golden.flash import record

TOOLS = Path(__file__).parent / "golden" / "flash" / "tools"
#: Flashed with esptool, or no choice of a build: an SD card, under either of its names, and adb.
NOT_ASKED_HERE = {"esptool", "sd", "sd-image", "adb"}
NO_PROGRAM = re.compile("which this computer does not have|was not found on this computer")
#: What a tool said of the name of the file it was handed, once that was chosen.
SAID_OF_THE_FILE = re.compile('goes by a file\'s name, and "(.+)" does not end in')


def _cases() -> list[tuple]:
    """The cases of the three tools that came to the choice of a build of a release as listed,
    each with what the old path did."""
    found = []
    for tool in ("dfu", "bsl", "nordic"):
        folder = TOOLS / tool
        stored = record.read(folder)[1]
        for case in map(record._single, record._asked_in(folder)["cases"]):
            asked, computer, old = case.request, case.computer, stored[case.key]
            if (asked.file or asked.backup_first or computer.network != "asked"
                    or computer.served != "as listed"
                    or record._profile(case.profile).get("backend", "esptool") in NOT_ASKED_HERE
                    or old.refused and NO_PROGRAM.search(old.refused["message"])):
                continue
            found.append((folder, case, old))
    return found


@cache
def _profile(name: str) -> Profile:
    file = record.profile_file(name)
    return convert.profile_of(convert.read(file), file=file, origin="bundled",
                              options_of=options_of())


def _release(folder: Path, case) -> Release:
    raw = record._profile(case.profile)
    if no_file := profile_loader.why_no_file(raw):
        return Release(not_asked=no_file.reason)
    if "resolver" not in raw:
        return Release()
    listed = record._release_of(case.profile, record.listing_of(folder, case.listing))
    return Release(tuple(
        Build(found["name"], found["chip"], url=found["url"], member=found.get("zip_member", ""))
        for found in listed._resolved()))


def _wrote(build: Build, old) -> bool:
    """Whether the file that the old path handed its tool is of *build*. Some tools were handed
    what the app took out of the build or made of it, under a name of the app's own."""
    file, = old.files
    names = {build.name, kept_as(build.url, build.member) if build.member else "",
             "firmware.dfu", "pkg.zip"}
    archive = build.name.removesuffix(".zip")
    return file.name in names | {f"{archive}_{archive}.hex"} and file.source in ("", build.url)


def _now(message: str, offered: int) -> tuple[str, tuple[str, ...]]:
    """The old path's *message* as the plan says it, and each way in which that is another."""
    ways = []
    for way, old, new in (
            ("the sentence", " is not a build in ", " is not in "),
            ("no chip", r"\b(builds?) for [A-Z0-9]+\.", r"\1."),
            ("the count", r"\bhas \d+ builds\b", f"has {offered} builds")):
        said, message = message, re.sub(old, new, message)
        if said != message:
            ways.append(way)
    return message, tuple(ways)


def test_the_choice_is_what_the_old_path_chose_or_offered():
    counts, unlike = collections.Counter(), []
    for folder, case, old in _cases():
        answer = _choose(case.request.build.strip(), "", _profile(case.profile),
                         _release(folder, case), None)
        if isinstance(answer, Build):
            said = SAID_OF_THE_FILE.search(old.refused["message"]) if old.refused else None
            if said and said[1] == answer.name:
                counts["taken, and its name refused by the tool"] += 1
            elif old.refused is None and _wrote(answer, old):
                counts["taken"] += 1
            else:
                unlike.append((case.key, old.refused or old.files, answer.name))
            continue
        offered = [build.name for build in answer.choose_from]
        if old.refused is None or list(old.refused["choose_from"] or ()) != offered:
            unlike.append((case.key, old.refused or old.files, answer.reason, offered))
            continue
        message, ways = _now(old.refused["message"], len(offered))
        if message != answer.reason:
            unlike.append((case.key, message, answer.reason))
        counts[ways or "refused in the same words"] += 1
    assert not unlike, "\n".join(map(str, unlike))
    assert counts == {
        "taken": 51, "refused in the same words": 32,
        "taken, and its name refused by the tool": 2, ("the sentence",): 8, ("no chip",): 6,
        ("the count",): 1, ("no chip", "the count"): 1}


BOTH = "First or Second"
_NOTHING = "Nothing was written. "


def _firmware(*boards: Board, backend: str = "dfu") -> Profile:
    return Profile(
        ProfileId("made_up"), "Made up", How(backend, NoOptions()),
        GithubRelease("github_release", "https://api.github.com/x", AssetMatch()), "bundled",
        boards=boards)


def _board(name: str, takes: str = "", *, chip: str = "usb", backend: str = "") -> Board:
    return Board(name, chip, takes=Pattern(takes),
                 flash=How(backend, NoOptions()) if backend else None)


TWO = _firmware(_board("First", r"first\.dfu"), _board("Second", r"second\.zip"))


def _asked(profile: Profile, *names: str, build: str = "", chip: str = "",
           board: Board | None = None, listed_as: str = "usb") -> Build | Refused:
    return _choose(build, chip, profile,
                   Release(tuple(Build(name, listed_as) for name in names)), board)


def _told(answer: Build | Refused) -> tuple:
    assert isinstance(answer, Refused), answer
    return answer.reason, answer.why, [build.name for build in answer.choose_from]


def _not_taken(name: str, boards: str) -> tuple:
    return (f"{_NOTHING}This profile's board rules do not accept {name} for {boards}. Choose a "
            "build accepted by this profile.", "no build", [])


@pytest.mark.parametrize("build", ["", "other.dfu", "missing"])
def test_the_one_build_that_no_board_takes_is_refused_by_name(build):
    assert _told(_asked(TWO, "other.dfu", build=build)) == _not_taken("other.dfu", BOTH)


@pytest.mark.parametrize("build", ["", "other.dfu", "missing"])
def test_a_release_with_nothing_for_any_board_offers_nothing(build):
    assert _told(_asked(TWO, "other.dfu", "last.dfu", build=build)) == (
        f"{_NOTHING}This profile's board rules do not accept any build in this release. Nothing "
        "is offered for flashing.", "no build", [])


@pytest.mark.parametrize("names", [("first.dfu",), ("other.dfu", "first.dfu")],
                         ids=["alone", "beside one that no board takes"])
def test_the_one_build_that_is_one_boards_has_to_be_named(names):
    assert _told(_asked(TWO, *names)) == (
        f"{_NOTHING}This firmware's one build here is for First. Name it to flash it.",
        "choose a build", ["first.dfu"])
    assert _asked(TWO, *names, build="first.dfu").name == "first.dfu"


def test_each_board_that_takes_the_one_build_is_told():
    three = _firmware(*TWO.boards, _board("Third", r"first\.dfu"))
    assert " is for First or Third. " in _asked(three, "first.dfu").reason


def test_only_builds_that_a_board_takes_are_counted_and_offered():
    names = ("first.dfu", "other.dfu", "second.zip")
    offered = ["first.dfu", "second.zip"]
    assert _told(_asked(TWO, *names)) == (
        "Nothing was written yet. This firmware has 2 builds. Choose the one for your board and "
        "press Flash again.", "choose a build", offered)
    assert _told(_asked(TWO, *names, build="usb")) == (
        f"{_NOTHING}usb fits more than one build of this firmware. Choose one.",
        "choose a build", offered)
    assert _told(_asked(TWO, *names, build="missing")) == (
        f"{_NOTHING}missing is not in the latest release of this firmware. Choose one of its "
        "builds and press Flash again.", "choose a build", offered)
    assert _told(_asked(TWO, *names, build="other.dfu")) == _not_taken("other.dfu", BOTH)


def test_a_name_that_fits_only_builds_no_board_takes_is_told_with_the_others():
    assert _told(_asked(TWO, "first.dfu", "other-x.dfu", "last-x.dfu", build="x")) == (
        f"{_NOTHING}This profile's board rules do not accept any build that x fits. Choose a "
        "build accepted by this profile.", "choose a build", ["first.dfu"])


@pytest.mark.parametrize("name", ["my-first.dfu", "first.dfu2"])
def test_a_board_takes_a_file_by_its_whole_name(name):
    assert _told(_asked(TWO, name)) == _not_taken(name, BOTH)


def test_a_board_that_is_flashed_another_way_takes_no_build_of_this_way():
    mixed = _firmware(_board("Serial"), _board("Bridge", backend="uf2"))
    assert _told(_asked(mixed, "one.dfu")) == (
        f"{_NOTHING}This firmware's one build here is for Serial. Name it to flash it.",
        "choose a build", ["one.dfu"])
    assert _told(_asked(_firmware(*mixed.boards[1:]), "one.dfu")) == _not_taken(
        "one.dfu", "Bridge")


@pytest.mark.parametrize("boards", [
    (), (_board("Only"),), (_board("First"), _board("Second")),
    (_board("Other chip", "x", chip="stm32"),), (_board("No chip", "x", chip=None),)],
    ids=["no board", "one board", "boards that take any", "another chip", "no chip"])
def test_a_build_that_no_board_is_shut_out_of_is_taken(boards):
    assert _asked(_firmware(*boards), "one.dfu").name == "one.dfu"
    assert _asked(_firmware(*boards), "one.dfu", listed_as="").name == "one.dfu"


def test_a_flipper_package_is_taken_whatever_its_chip_is_called():
    flipper = registry.registry().profiles["flipper_momentum"]
    for chip in ("stm32wb55", "", "f7"):
        assert _asked(flipper, "update.tgz", listed_as=chip).name == "update.tgz"


@pytest.mark.parametrize("board, takes", [
    (_board("First", r"first\.dfu"), "first.dfu"), (_board("First"), "other.dfu"),
    (_board("First", backend="uf2"), "other.dfu")],
    ids=["its own file", "any file", "another way"])
def test_a_named_board_is_asked_no_rule_of_the_others(board, takes):
    profile = _firmware(board, _board("Second", r"second\.zip"))
    assert _asked(profile, takes, board=board, chip="usb").name == takes


def test_a_named_board_is_offered_all_that_its_chip_can_have():
    board = _board("First", backend="uf2")
    answer = _asked(_firmware(board, _board("Second", "x")), "one.dfu", "two.dfu", board=board)
    assert (answer.why, len(answer.choose_from)) == ("choose a build", 2)
    assert "has 2 builds." in answer.reason


def test_a_firmware_of_esptool_is_asked_no_rule():
    """esptool asks the board for its chip, and a build can have a way of its own."""
    shipped = registry.registry().profiles["meshtastic"]
    chip = shipped.boards[0].chip
    mixed = _firmware(_board("Port", r"one\.bin", chip=chip),
                      _board("Drive", chip=chip, backend="uf2"), backend="esptool")
    for profile in (shipped, mixed):
        for read in ("", chip):
            assert _asked(profile, "other.bin", chip=read, listed_as=chip).name == "other.bin"
            answer = _asked(profile, "other.bin", "last.bin", chip=read, listed_as=chip)
            assert [build.name for build in answer.choose_from] == ["other.bin", "last.bin"]


@pytest.mark.parametrize("name", [
    "golden/flash/tools/dfu/usb-dfu.json", "golden/flash/tools/nordic/hex.json"])
def test_a_firmware_with_no_release_is_told_in_the_old_words(name):
    assert _told(_choose("", "", _profile(name), None, None)) == (
        f"{_NOTHING}The app has no release to download this firmware from, and no file was given.",
        "no file", [])


def test_a_firmware_of_esptool_with_no_release_asks_for_the_file_a_job_can_carry():
    custom = registry.registry().profiles["custom"]
    assert _told(_choose("", "", custom, None, None)) == (
        "Choose a firmware file first.", "no file", [])
